from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path
from typing import Any

import pytest

from skill_connect import Client, __version__, protocol
from skill_connect.errors import ClientClosed, ProtocolError, SessionGone, TransportError


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class _RunTransport:
    def __init__(
        self,
        *,
        reject_run: bool = False,
        encoding: str = "utf-16-le",
        reject_details: dict[str, Any] | None = None,
        bridge_version: str | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.routes: dict[str, queue.Queue[Any]] = {}
        self.reject_run = reject_run
        self.reject_details = reject_details
        self.encoding = encoding
        self.hello = queue.Queue()
        hello: dict[str, Any] = {
            "type": protocol.HELLO_ACK,
            "protocol": protocol.PROTOCOL_VERSION,
            "session_id": "s_test",
            "encoding": encoding,
        }
        if bridge_version is not None:
            hello["bridge_version"] = bridge_version
        self.hello.put(hello)

    def send(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        self.sent.append(message)
        meta = protocol.frame_meta(message)
        if meta.get("type") == protocol.RUN:
            request_id = str(meta["request_id"])
            if self.reject_details is not None:
                self.routes[request_id].put(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_ERROR,
                        "error": {
                            "code": "RUN_START_FAILED",
                            "message": "bad",
                            "details": self.reject_details,
                        },
                    }
                )
                return
            if self.reject_run:
                self.routes[request_id].put(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_ERROR,
                        "error": {
                            "code": "RUN_START_FAILED",
                            "message": "missing",
                            "details": {
                                "kind": "FileNotFoundError",
                                "errno": 2,
                                "filename": "missing",
                                "message": "missing",
                            },
                        },
                    }
                )
                return
            input_size = meta.get("input_size")
            if isinstance(input_size, int) and input_size > 0:
                self.routes[request_id].put(
                    {
                        "type": protocol.RUN_READY,
                        "request_id": request_id,
                    }
                )
            stdout = "ok".encode(self.encoding)
            self.routes[request_id].put(
                protocol.BinaryFrame(
                    {
                        "type": protocol.RUN_RESULT,
                        "request_id": request_id,
                        "returncode": 0,
                        "timed_out": False,
                        "encoding": self.encoding,
                        "stdout_size": len(stdout),
                        "stderr_size": 0,
                    },
                    stdout,
                )
            )

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self.hello.get(timeout=timeout)

    def expect(self, key: str) -> queue.Queue[Any]:
        target: queue.Queue[Any] = queue.Queue()
        self.routes[key] = target
        return target

    def release(self, key: str) -> None:
        self.routes.pop(key, None)

    def close(self) -> None:
        pass


def test_remote_run_encodes_text_input_with_handshake_server_encoding() -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)
    result = client.run(["echo"], input="中文", text=True)
    client.close()

    input_frames = [
        message
        for message in transport.sent
        if protocol.frame_meta(message).get("type") == protocol.RUN_INPUT
    ]
    assert all(isinstance(message, protocol.BinaryFrame) for message in input_frames)
    encoded = b"".join(
        message.data for message in input_frames if isinstance(message, protocol.BinaryFrame)
    )
    assert result.stdout == "ok"
    assert encoded == "中文".encode("utf-16-le")
    run_frame = next(
        message
        for message in transport.sent
        if protocol.frame_meta(message).get("type") == protocol.RUN
    )
    assert isinstance(run_frame, dict)
    assert run_frame["input_size"] == len(encoded)


def test_remote_run_warns_once_on_bridge_version_skew() -> None:
    transport = _RunTransport(bridge_version="0.0.9")
    client = Client._for_transport(transport)
    try:
        with pytest.warns(RuntimeWarning, match="version skew") as recorded:
            assert client.run(["echo"], text=True).stdout == "ok"
        message = str(recorded[0].message)
        assert f"client={__version__}" in message
        assert "bridge=0.0.9" in message
        assert "agent=unknown" in message

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert client.run(["echo"], text=True).stdout == "ok"
        assert caught == []
    finally:
        client.close()


def test_remote_run_empty_text_input_skips_bom() -> None:
    transport = _RunTransport(encoding="utf-16")
    client = Client._for_transport(transport)
    try:
        result = client.run(["echo"], input="", text=True, encoding="utf-16")
    finally:
        client.close()

    run_frame = next(
        message
        for message in transport.sent
        if protocol.frame_meta(message).get("type") == protocol.RUN
    )
    assert isinstance(run_frame, dict)
    assert run_frame["input_size"] == 0
    assert not any(
        protocol.frame_meta(message).get("type") == protocol.RUN_INPUT for message in transport.sent
    )
    assert result.stdout == "ok"


def test_remote_run_rejects_run_end_chunk_count_mismatch() -> None:
    client = Client._for_transport(_RunTransport())
    replies: queue.Queue[Any] = queue.Queue()
    replies.put(
        {
            "type": protocol.RUN_BEGIN,
            "request_id": "r_test",
            "returncode": 0,
            "timed_out": False,
            "encoding": "utf-8",
            "stdout_size": 1,
            "stderr_size": 0,
        }
    )
    replies.put(
        protocol.BinaryFrame(
            {
                "type": protocol.RUN_CHUNK,
                "request_id": "r_test",
                "stream": "stdout",
                "seq": 0,
            },
            b"x",
        )
    )
    replies.put(
        {
            "type": protocol.RUN_END,
            "request_id": "r_test",
            "chunks": 2,
        }
    )
    try:
        with pytest.raises(ProtocolError, match="chunk count"):
            client._collect_run_reply(replies, request_id="r_test", timeout=None)
    finally:
        client.close()


def test_remote_run_does_not_upload_input_after_run_is_rejected() -> None:
    transport = _RunTransport(reject_run=True)
    client = Client._for_transport(transport)
    with pytest.raises(FileNotFoundError):
        client.run(["echo"], input="x", text=True)
    client.close()

    assert not any(
        protocol.frame_meta(message).get("type") == protocol.RUN_INPUT for message in transport.sent
    )


def test_remote_run_restores_unicode_encode_error() -> None:
    details = {
        "kind": "UnicodeEncodeError",
        "encoding": "utf-8",
        "reason": "surrogates not allowed",
        "start": 0,
        "end": 1,
        "object": "\ud800",
        "object_kind": "str",
        "message": "bad",
    }
    client = Client._for_transport(_RunTransport(reject_details=details))
    try:
        with pytest.raises(UnicodeEncodeError) as excinfo:
            client.run(["echo"])
    finally:
        client.close()

    assert excinfo.value.encoding == "utf-8"
    assert excinfo.value.object == "\ud800"
    assert excinfo.value.start == 0
    assert excinfo.value.end == 1
    assert excinfo.value.reason == "surrogates not allowed"


def test_remote_run_sends_cancel_on_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "_collect_run_reply", interrupt)
            with pytest.raises(KeyboardInterrupt):
                client.run(["echo"])

        assert client._closed is False
        assert client.run(["echo"], text=True).stdout == "ok"
    finally:
        client.close()

    run_frames = [
        message
        for message in transport.sent
        if isinstance(message, dict) and message.get("type") == protocol.RUN
    ]
    cancel_frames = [
        message
        for message in transport.sent
        if isinstance(message, dict) and message.get("type") == protocol.RUN_CANCEL
    ]
    assert len(run_frames) == 2
    assert len(cancel_frames) == 1
    assert cancel_frames[0]["request_id"] == run_frames[0]["request_id"]


def test_remote_run_does_not_send_cancel_after_completed_result() -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)
    try:
        assert client.run(["echo"], text=True).stdout == "ok"
    finally:
        client.close()

    assert not any(
        isinstance(message, dict) and message.get("type") == protocol.RUN_CANCEL
        for message in transport.sent
    )


def test_next_reply_without_timeout_observes_closed_client() -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)
    replies: queue.Queue[Any] = queue.Queue()
    result: list[BaseException] = []

    def wait_reply() -> None:
        try:
            client._next_reply(replies, None)
        except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
            result.append(exc)

    def close_later() -> None:
        time.sleep(0.05)
        client.close()

    wait_thread = threading.Thread(target=wait_reply, daemon=True)
    close_thread = threading.Thread(target=close_later, daemon=True)
    wait_thread.start()
    close_thread.start()
    try:
        wait_thread.join(1.0)
        assert not wait_thread.is_alive(), "waiting for a reply did not observe Client.close()"
    finally:
        client.close()
        wait_thread.join(1.0)
        close_thread.join(1.0)

    assert len(result) == 1
    assert isinstance(result[0], SessionGone)
    assert "client is closed" in str(result[0])


def test_timeout_normalization_preserves_numeric_type() -> None:
    from skill_connect._internal import run as _run

    assert _run.normalize_timeout(2) == 2
    assert type(_run.normalize_timeout(2)) is int


def test_remote_run_validates_text_options_before_connecting() -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)
    try:
        with pytest.raises(LookupError):
            client.run(["echo"], text=True, encoding="")
        with pytest.raises(LookupError):
            client.run(["echo"], text=True, encoding="skill-connect-no-such-codec")
        with pytest.raises(TypeError):
            client.run(["echo"], text=True, errors=123)  # type: ignore[arg-type]
    finally:
        client.close()

    assert transport.sent == []


def test_run_rejects_unsupported_byteslike_args_cwd_and_env(tmp_path: Path) -> None:
    transport = _RunTransport()
    local = Client.local(runtime=tmp_path)
    remote = Client._for_transport(transport)
    bad_args = [
        bytearray(b"echo"),
        memoryview(b"echo"),
        ["echo", bytearray(b"x")],
        ["echo", memoryview(b"x")],
    ]
    try:
        for args in bad_args:
            with pytest.raises(TypeError):
                local.run(args)
            with pytest.raises(TypeError):
                remote.run(args)
        with pytest.raises(TypeError):
            local.run(["echo"], cwd=bytearray(b"."))
        with pytest.raises(TypeError):
            remote.run(["echo"], cwd=bytearray(b"."))
        with pytest.raises(TypeError):
            local.run(_python("pass"), env=[("A", "B")])
        with pytest.raises(TypeError):
            remote.run(["echo"], env=[("A", "B")])
    finally:
        local.close()
        remote.close()

    assert transport.sent == []


def test_run_rejects_pathlike_args_when_shell_is_true(tmp_path: Path) -> None:
    transport = _RunTransport()
    local = Client.local(runtime=tmp_path)
    remote = Client._for_transport(transport)
    try:
        for client in (local, remote):
            with pytest.raises(TypeError, match="path-like args"):
                client.run(Path("echo"), shell=True)
    finally:
        local.close()
        remote.close()

    assert transport.sent == []


def test_remote_run_wait_ready_timeout_keeps_client_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _RunTransport()
    client = Client._for_transport(transport)

    def fail_wait(
        replies: Any,
        *,
        request_id: str,
        timeout: float | None,
    ) -> None:
        raise TransportError(f"timed out waiting for RUN_READY {request_id}")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "_wait_run_ready", fail_wait)
            with pytest.raises(TransportError, match="RUN_READY"):
                client.run(["echo"], input="x", text=True)
        assert client._closed is False
        assert client.run(["echo"], text=True).stdout == "ok"
    finally:
        client.close()


@pytest.mark.parametrize(
    ("value", "error_type"),
    [
        (True, TypeError),
        (float("nan"), ValueError),
        (float("inf"), ValueError),
    ],
)
def test_run_rejects_invalid_timeout_consistently(
    tmp_path: Path,
    value: float,
    error_type: type[Exception],
) -> None:
    local = Client.local(runtime=tmp_path)
    remote = Client._for_transport(_RunTransport())
    try:
        with pytest.raises(error_type):
            local.run(_python("pass"), timeout=value)
        with pytest.raises(error_type):
            remote.run(["echo"], timeout=value)
    finally:
        local.close()
        remote.close()


def test_local_run_returns_completed_process_and_preserves_binary_output(
    tmp_path: Path,
) -> None:
    client = Client.local(runtime=tmp_path)
    code = (
        "import sys; "
        "sys.stdout.buffer.write(b'\\x00\\xff\\x10'); "
        "sys.stderr.buffer.write(b'\\xfe\\x00')"
    )
    try:
        result = client.run(_python(code))
    finally:
        client.close()

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.args == _python(code)
    assert result.returncode == 0
    assert result.stdout == b"\x00\xff\x10"
    assert result.stderr == b"\xfe\x00"


def test_local_run_text_encoding_and_errors(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    try:
        result = client.run(
            _python("import sys; sys.stdout.buffer.write('中文'.encode('utf-8'))"),
            encoding="utf-8",
        )
        assert isinstance(result.stdout, str)
        assert result.stdout == "中文"

        replaced = client.run(
            _python("import sys; sys.stdout.buffer.write(b'a\\xffb')"),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert replaced.stdout == "a\ufffdb"

        newlines = client.run(
            _python("import sys; sys.stdout.buffer.write(b'a\\r\\nb\\rc\\n')"),
            text=True,
            encoding="utf-8",
        )
        assert newlines.stdout == "a\nb\nc\n"
    finally:
        client.close()


def test_local_run_strict_text_decode_error(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.raises(UnicodeDecodeError):
            client.run(
                _python("import sys; sys.stdout.buffer.write(b'a\\xffb')"),
                text=True,
                encoding="utf-8",
            )
    finally:
        client.close()


def test_local_run_input_matches_text_and_bytes_modes(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    try:
        binary = client.run(_python(echo), input=b"\x00\xff")
        assert binary.stdout == b"\x00\xff"

        text = client.run(
            _python(echo),
            input="你好",
            text=True,
            encoding="utf-8",
        )
        assert text.stdout == "你好"

        empty = client.run(_python(echo), timeout=5.0)
        assert empty.stdout == b""

        with pytest.raises(TypeError):
            client.run(_python(echo), input=b"x", text=True)
        with pytest.raises(TypeError):
            client.run(_python(echo), input="x", text=False)
    finally:
        client.close()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig"])
def test_local_run_empty_text_input_skips_bom(tmp_path: Path, encoding: str) -> None:
    client = Client.local(runtime=tmp_path)
    code = (
        "import sys; "
        "data = sys.stdin.buffer.read(); "
        f"sys.stdout.buffer.write(str(len(data)).encode({encoding!r}))"
    )
    try:
        result = client.run(
            _python(code),
            input="",
            text=True,
            encoding=encoding,
        )
    finally:
        client.close()

    assert result.stdout == "0"


def test_local_run_check_and_nonzero_exit(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    code = "import sys; sys.stdout.write('out'); sys.stderr.write('err'); sys.exit(3)"
    try:
        result = client.run(
            _python(code),
            text=True,
            encoding="utf-8",
            shell=False,
        )
        assert result.returncode == 3
        assert result.stdout == "out"
        assert result.stderr == "err"

        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                check=True,
            )
        assert excinfo.value.returncode == 3
        assert excinfo.value.stdout == "out"
        assert excinfo.value.stderr == "err"
    finally:
        client.close()


def test_local_run_timeout_keeps_partial_output(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    code = "import sys, time; sys.stdout.write('start'); sys.stdout.flush(); time.sleep(5)"
    try:
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                timeout=0.5,
            )
        assert excinfo.value.timeout == pytest.approx(0.5)
        assert excinfo.value.output == "start"
    finally:
        client.close()


def test_local_run_timeout_keeps_timeout_when_partial_text_undecodable(
    tmp_path: Path,
) -> None:
    client = Client.local(runtime=tmp_path)
    code = (
        "import sys, time; "
        "sys.stdout.buffer.write(b'start\\xff'); "
        "sys.stdout.flush(); "
        "time.sleep(5)"
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                timeout=0.5,
            )
        assert excinfo.value.output is None
        assert excinfo.value.stderr == ""
    finally:
        client.close()


def test_local_run_shell_switch_cwd_and_env(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    env = dict(os.environ)
    env["SKILL_CONNECT_RUN_TEST"] = "ok-value"
    try:
        shell_result = client.run(
            "echo hello",
            shell=True,
            text=True,
            encoding="utf-8",
        )
        assert shell_result.returncode == 0
        assert shell_result.stdout.strip() == "hello"

        result = client.run(
            _python(
                "import os; print(os.getcwd()); print(os.environ.get('SKILL_CONNECT_RUN_TEST'))"
            ),
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
        )
        lines = result.stdout.splitlines()
        assert Path(lines[0]).resolve() == tmp_path.resolve()
        assert lines[1] == "ok-value"
    finally:
        client.close()


def test_local_run_closed_client_is_rejected(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    client.close()
    with pytest.raises(ClientClosed):
        client.run(_python("pass"))
