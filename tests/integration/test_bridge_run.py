from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from skill_connect import protocol
from skill_connect.client import Client
from skill_connect.transport._pump import ReaderPump


class PipeTransport:
    def __init__(self, proc: subprocess.Popen) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self.proc = proc
        self.writer = protocol.FrameWriter(proc.stdin, lock=threading.Lock())
        self.pump = ReaderPump(proc.stdout, magic=True)
        self.pump.start()
        self.stderr: list[str] = []
        if proc.stderr is not None:
            threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.stderr.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        self.writer.write(message)

    def recv(self, timeout: float | None = None) -> dict[str, Any] | protocol.BinaryFrame | None:
        return self.pump.recv(timeout)

    def expect(self, key: str) -> Any:
        return self.pump.expect(key)

    def release(self, key: str) -> None:
        self.pump.release(key)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.write({"type": protocol.BYE})
        try:
            self.proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
        self.pump.join()


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _bridge_client(
    tmp_path: Path,
    *,
    inline: int | None = None,
    chunk: int | None = None,
) -> tuple[Client, PipeTransport]:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "skill_connect.bridge",
            "--runtime-dir",
            str(tmp_path / "runtime"),
            "--log-dir",
            str(tmp_path / "bridge-logs"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    transport = PipeTransport(proc)
    client = Client._for_transport(transport, inline=inline, chunk=chunk)
    return client, transport


def _wait_for_file(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {path}")


def test_bridge_run_preserves_large_binary_output_with_chunks(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path, inline=4096, chunk=4096)
    code = (
        "import sys; "
        "sys.stdout.buffer.write(bytes(range(256)) * 512); "
        "sys.stderr.buffer.write(b'\\x00err\\xff')"
    )
    try:
        result = client.run(_python(code))
    finally:
        client.close()

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 0
    assert result.stdout == bytes(range(256)) * 512
    assert result.stderr == b"\x00err\xff"
    assert transport.stderr == []


def test_bridge_run_preserves_text_across_chunk_boundaries(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path, inline=4096, chunk=4096)
    text = "中" * 5000
    code = f"import sys; sys.stdout.buffer.write({text!r}.encode('utf-8'))"
    try:
        result = client.run(
            _python(code),
            text=True,
            encoding="utf-8",
        )
        newlines = client.run(
            _python("import sys; sys.stdout.buffer.write(b'a\\r\\nb\\rc\\n')"),
            text=True,
            encoding="utf-8",
        )
    finally:
        client.close()

    assert result.stdout == text
    assert result.stderr == ""
    assert newlines.stdout == "a\nb\nc\n"


def test_bridge_run_strict_text_decode_error_and_recovery(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path)
    try:
        with pytest.raises(UnicodeDecodeError):
            client.run(
                _python("import sys; sys.stdout.buffer.write(b'a\\xffb')"),
                text=True,
                encoding="utf-8",
            )
        recovered = client.run(
            _python("import sys; sys.stdout.write('ok')"),
            text=True,
            encoding="utf-8",
        )
    finally:
        client.close()

    assert recovered.stdout == "ok"


@pytest.mark.skipif(not hasattr(os, "pread"), reason="POSIX pread snapshot")
def test_bridge_run_snapshot_isolated_from_background_writer(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path, inline=4096, chunk=4096)
    marker = tmp_path / "background-go"
    grandchild = (
        "import os, sys, time\n"
        f"marker = {str(marker)!r}\n"
        "while not os.path.exists(marker):\n"
        "    time.sleep(0.001)\n"
        "time.sleep(0.02)\n"
        "sys.stdout.buffer.write(b'X' * 262144)\n"
        "sys.stdout.buffer.flush()\n"
    )
    code = (
        "import os, pathlib, subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
        "sys.stdout.buffer.write(b'M' * 8_400_000)\n"
        "sys.stdout.buffer.flush()\n"
        f"pathlib.Path({str(marker)!r}).write_text('go')\n"
        "os._exit(0)\n"
    )
    try:
        result = client.run(_python(code), timeout=20)
    finally:
        client.close()

    assert result.returncode == 0
    assert result.stdout == b"M" * 8_400_000


def test_bridge_run_chunks_large_input_and_stdin(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path, inline=4096, chunk=4096)
    payload = bytes(range(256)) * 100
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    try:
        result = client.run(_python(echo), input=payload)
        blank = client.run(_python(echo), input=b"")
        empty = client.run(_python(echo), timeout=5.0)
    finally:
        client.close()

    assert result.returncode == 0
    assert result.stdout == payload
    assert result.stderr == b""
    assert blank.stdout == b""
    assert empty.stdout == b""


def test_bridge_run_shell_env_cwd_and_check(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path)
    env = dict(os.environ)
    env["SKILL_CONNECT_RUN_TEST"] = "bridge-ok"
    code = (
        "import os, sys; "
        "sys.stdout.buffer.write(os.getcwd().encode('utf-8')); "
        "sys.stdout.buffer.write(b'\\n'); "
        "sys.stdout.buffer.write("
        "os.environ.get('SKILL_CONNECT_RUN_TEST', '').encode('utf-8'))"
    )
    try:
        shell_result = client.run(
            "echo hello",
            shell=True,
            text=True,
        )
        result = client.run(
            _python(code),
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
        )
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            client.run(
                _python(
                    "import sys; sys.stdout.write('out'); sys.stderr.write('err'); sys.exit(4)"
                ),
                text=True,
                encoding="utf-8",
                check=True,
            )
    finally:
        client.close()

    assert shell_result.stdout.strip() == "hello"
    lines = result.stdout.splitlines()
    assert Path(lines[0]).resolve() == tmp_path.resolve()
    assert lines[1] == "bridge-ok"
    assert excinfo.value.returncode == 4
    assert excinfo.value.output == "out"
    assert excinfo.value.stderr == "err"


def test_bridge_run_timeout_and_start_error(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path)
    code = "import sys, time; sys.stdout.write('partial'); sys.stdout.flush(); time.sleep(5)"
    try:
        with pytest.raises(subprocess.TimeoutExpired) as timeout_error:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                timeout=1.0,
            )
        with pytest.raises(FileNotFoundError):
            client.run(["skill-connect-command-that-does-not-exist"])
        with pytest.raises(OSError):
            client.run(_python("pass"), cwd=tmp_path / "missing-dir")
    finally:
        client.close()

    assert timeout_error.value.output == "partial"


def test_bridge_run_keyboard_interrupt_cancels_remote_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _bridge_client(tmp_path)
    started = tmp_path / "interrupt-started"
    survived = tmp_path / "interrupt-survived"
    code = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('started'); "
        "time.sleep(1.0); "
        f"pathlib.Path({str(survived)!r}).write_text('survived')"
    )

    def interrupt(
        replies: Any,
        *,
        request_id: str,
        timeout: float | None,
    ) -> Any:
        del replies, request_id, timeout
        _wait_for_file(started)
        raise KeyboardInterrupt

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "_collect_run_reply", interrupt)
            with pytest.raises(KeyboardInterrupt):
                client.run(_python(code))

        # 新请求按连接顺序排在 RUN_CANCEL 之后，返回即说明取消已被 Bridge 处理。
        assert client.run(_python("pass"), timeout=5.0).returncode == 0
        time.sleep(1.2)
    finally:
        client.close()

    assert not survived.exists()


def test_bridge_run_keyboard_interrupt_during_input_upload_cleans_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _bridge_client(tmp_path)
    started = tmp_path / "upload-started"
    code = f"import pathlib; pathlib.Path({str(started)!r}).write_text('started')"

    def interrupt_upload(
        transport_obj: Any,
        request_id: str,
        data: bytes,
    ) -> None:
        client._send_run_frame(
            transport_obj,
            protocol.BinaryFrame(
                {"type": protocol.RUN_INPUT, "request_id": request_id, "seq": 0},
                data[:4],
            ),
        )
        raise KeyboardInterrupt

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "_send_run_input", interrupt_upload)
            with pytest.raises(KeyboardInterrupt):
                client.run(_python(code), input=b"x" * 100)

        assert client.run(_python("pass"), timeout=5.0).returncode == 0
        time.sleep(0.2)
    finally:
        client.close()

    assert not started.exists()


def test_bridge_run_timeout_keeps_timeout_when_partial_text_undecodable(
    tmp_path: Path,
) -> None:
    client, _ = _bridge_client(tmp_path)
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
                timeout=1.0,
            )
    finally:
        client.close()

    assert excinfo.value.output is None
    assert excinfo.value.stderr == ""


def test_bridge_run_preserves_surrogate_argument(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path)
    try:
        result = client.run(_python("pass") + ["bad\udcffname"])
    finally:
        client.close()

    assert result.returncode == 0


def test_bridge_run_concurrent_requests_are_independent(tmp_path: Path) -> None:
    client, _ = _bridge_client(tmp_path)
    results: dict[int, str] = {}
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            completed = client.run(
                _python(
                    "import sys, time; "
                    "time.sleep(0.1); "
                    f"print('{index}:' + sys.stdin.buffer.read().decode('utf-8'))"
                ),
                input=f"value-{index}",
                text=True,
                encoding="utf-8",
            )
            results[index] = completed.stdout.strip()
        except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker, args=(index,)) for index in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5.0)
        assert all(not thread.is_alive() for thread in threads)
    finally:
        client.close()

    assert errors == []
    assert results == {index: f"{index}:value-{index}" for index in range(4)}


def test_bridge_run_close_kills_active_child_process(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    started = tmp_path / "started.txt"
    survived = tmp_path / "survived.txt"
    code = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('started'); "
        "time.sleep(1.0); "
        f"pathlib.Path({str(survived)!r}).write_text('survived')"
    )
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            client.run(_python(code))
        except BaseException as exc:  # noqa: BLE001 - 关闭连接时预期异常
            errors.append(exc)

    try:
        thread = threading.Thread(target=worker)
        thread.start()
        _wait_for_file(started)
        client.close()
        thread.join(5.0)
        assert not thread.is_alive()
        time.sleep(1.2)
    finally:
        with contextlib.suppress(Exception):
            client.close()
        with contextlib.suppress(Exception):
            transport.close()

    assert errors
    assert not survived.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal cleanup")
def test_bridge_sigterm_kills_active_child_process(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    started = tmp_path / "sig-started.txt"
    survived = tmp_path / "sig-survived.txt"
    code = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('started'); "
        "time.sleep(1.0); "
        f"pathlib.Path({str(survived)!r}).write_text('survived')"
    )
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            client.run(_python(code))
        except BaseException as exc:  # noqa: BLE001 - Bridge 退出时预期中断
            errors.append(exc)

    try:
        thread = threading.Thread(target=worker)
        thread.start()
        _wait_for_file(started)
        transport.proc.send_signal(signal.SIGTERM)
        transport.proc.wait(timeout=5.0)
        thread.join(5.0)
        assert not thread.is_alive()
        time.sleep(1.2)
    finally:
        with contextlib.suppress(Exception):
            client.close()
        with contextlib.suppress(Exception):
            transport.close()

    assert errors
    assert not survived.exists()
