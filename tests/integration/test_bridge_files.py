from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from skill_connect import Client, Instance, protocol
from skill_connect.client.result import Result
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


def _bridge_client(
    tmp_path: Path,
    *,
    inline: int | None = None,
    chunk: int | None = None,
    env: dict[str, str] | None = None,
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
        env=env,
    )
    transport = PipeTransport(proc)
    client = Client._for_transport(transport, inline=inline, chunk=chunk)
    return client, transport


def test_bridge_open_binary_write_and_read(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    path = tmp_path / "data.bin"
    try:
        with client.open(path, "wb") as handle:
            assert handle.name == str(path)
            handle.write(b"\x00\xffhello")
        with client.open(path, "rb") as handle:
            assert handle.read() == b"\x00\xffhello"
        with client.open(path, "rb") as handle:
            assert handle.read(2) == b"\x00\xff"
            assert handle.tell() == 2
            assert handle.seek(5) == 5
            assert handle.read(2) == b"lo"
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_seek_tell_truncate_append_and_exclusive(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    path = tmp_path / "seek.bin"
    try:
        with client.open(path, "w+b") as handle:
            handle.write(b"0123456789")
            assert handle.tell() == 10
            assert handle.seek(3) == 3
            assert handle.read(2) == b"34"
            assert handle.tell() == 5
            handle.seek(2, 2)
            handle.write(b"ab")
            assert handle.tell() == 14
            assert handle.truncate(4) == 4
            assert handle.tell() == 14

        with client.open(path, "ab") as handle:
            assert handle.tell() == 4
            handle.write(b"++")
        with client.open(path, "rb") as handle:
            assert handle.read() == b"0123++"
        with client.open(path, "a+b") as handle:
            assert handle.tell() == 6
            assert handle.read() == b""
            handle.seek(0)
            assert handle.read() == b"0123++"

        with open(path, "r+b") as local_handle, pytest.raises(
            (ValueError, OSError)
        ) as expected_error:
            local_handle.seek(0, 3)
        with client.open(path, "r+b") as handle:
            with pytest.raises(type(expected_error.value)):
                handle.seek(0, 3)
            with pytest.raises(OSError):
                handle.truncate(-1)
        with client.open(path, "r+b", buffering=0) as raw:
            with pytest.raises(TypeError):
                raw.seek(0, None)
            with pytest.raises(OSError):
                raw.seek(0, 3)
            with pytest.raises(OSError):
                raw.truncate(-1)

        truncate_path = tmp_path / "truncate.bin"
        with client.open(truncate_path, "w+b") as handle:
            handle.write(b"0123456789")
            handle.seek(3)
            assert handle.truncate() == 3
            assert handle.tell() == 3
            assert truncate_path.read_bytes() == b"012"

        exclusive = tmp_path / "exclusive.bin"
        with client.open(exclusive, "xb") as handle:
            handle.write(b"x")
        with pytest.raises(FileExistsError):
            client.open(exclusive, "xb")
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_text_mode_encoding_newline_and_buffering(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    path = tmp_path / "text.txt"
    try:
        with client.open(
            path,
            "w",
            buffering=1,
            encoding="utf-8",
            newline="\n",
        ) as handle:
            assert handle.mode == "w"
            assert handle.buffer.mode == "wb"
            assert handle.encoding == "utf-8"
            handle.write("中文\n")
        assert path.read_bytes() == "中文\n".encode()

        with client.open(path, "r", encoding="utf-8") as handle:
            assert handle.readline() == "中文\n"
            assert list(handle) == []

        path.write_bytes(b"a\r\nb\rc\n")
        with client.open(path, "r", encoding="utf-8") as handle:
            assert handle.read() == "a\nb\nc\n"

        with client.open(path, "rb", buffering=0) as handle:
            assert isinstance(handle, io.RawIOBase)
            assert handle.read() == b"a\r\nb\rc\n"
            assert handle.mode == "rb"

        with client.open(path, "wb", buffering=0) as handle:
            handle.write(b"raw")
        assert path.read_bytes() == b"raw"

        with pytest.raises(ValueError):
            client.open(path, "w", buffering=0)
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_text_uses_server_default_encoding(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    path = tmp_path / "server-encoding.txt"
    client.check_connection()
    client._server_encoding = "utf-16-le"
    try:
        with client.open(path, "w", newline="\n") as handle:
            handle.write("中文")
        assert path.read_bytes() == "中文".encode("utf-16-le")
        with client.open(path, "r") as handle:
            assert handle.read() == "中文"
    finally:
        client.close()

    assert transport.stderr == []


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("br", "rb"),
        ("r+b", "rb+"),
        ("w+b", "rb+"),
        ("bw", "wb"),
        ("a+b", "ab+"),
    ],
)
def test_bridge_open_binary_mode_attribute_matches_builtin(
    tmp_path: Path,
    mode: str,
    expected: str,
) -> None:
    client, transport = _bridge_client(tmp_path)
    path = tmp_path / "mode.bin"
    path.write_bytes(b"abc")
    try:
        with client.open(path, mode) as handle:
            assert handle.mode == expected
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_errors_directory_and_closed_file(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    missing = tmp_path / "missing.bin"
    path = tmp_path / "closed.bin"
    try:
        with pytest.raises(FileNotFoundError):
            client.open(missing, "rb")
        with client.open(path, "wb") as handle:
            handle.write(b"abc")
        with pytest.raises(ValueError):
            handle.write(b"x")
        with pytest.raises(ValueError):
            handle.seek(0)
        assert handle.readable() is False
        with pytest.raises(ValueError):
            handle.writable()
        with client.open(path, "rb", buffering=0) as raw:
            assert raw.read() == b"abc"
            assert raw.closefd is True
            assert raw.isatty() is False
            with pytest.raises(io.UnsupportedOperation):
                raw.fileno()
            position = raw.tell()
            with pytest.raises(TypeError):
                raw.readinto(memoryview(b"x"))
            assert raw.tell() == position
        with pytest.raises(ValueError):
            raw.read()
        with pytest.raises(ValueError):
            raw.readable()
        with pytest.raises(ValueError):
            raw.writable()
        with pytest.raises(ValueError):
            raw.isatty()
        with pytest.raises(ValueError):
            raw.fileno()
        with pytest.raises(OSError):
            client.open(tmp_path, "rb")
        raw = client.open(path, "rb", buffering=0)
        try:
            with pytest.raises(io.UnsupportedOperation, match="File not open for writing"):
                raw.write(b"x")
            with pytest.raises(io.UnsupportedOperation, match="File not open for writing"):
                raw.truncate()
        finally:
            raw.close()
        handle = client.open(path, "rb")
        try:
            with pytest.raises(io.UnsupportedOperation, match="File not open for writing"):
                handle.truncate()
        finally:
            handle.close()
        raw = client.open(path, "wb", buffering=0)
        try:
            with pytest.raises(io.UnsupportedOperation, match="File not open for reading"):
                raw.read()
        finally:
            raw.close()
        with pytest.raises(FileNotFoundError):
            client.open("", "rb")
        with pytest.raises(ValueError, match="embedded null"):
            client.open("bad\0name", "rb")
        invalid_encoding_path = tmp_path / "invalid-encoding.bin"
        with pytest.raises(LookupError):
            client.open(invalid_encoding_path, "w", encoding="no-such-codec")
        assert not invalid_encoding_path.exists()
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_rejects_mismatched_file_frame_kinds(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path)
    client.check_connection()
    try:
        json_id = "r_bad_json"
        replies = transport.expect(json_id)
        transport.send(
            {
                "type": protocol.FILE_WRITE,
                "request_id": json_id,
                "handle": "f_missing",
            }
        )
        reply = replies.get(timeout=2.0)
        transport.release(json_id)
        assert isinstance(reply, dict)
        assert reply["type"] == protocol.ERROR
        assert reply["error"]["code"] == "PROTOCOL_ERROR"
        assert "binary frame" in reply["error"]["message"]

        binary_id = "r_bad_binary"
        replies = transport.expect(binary_id)
        transport.send(
            protocol.BinaryFrame(
                {"type": protocol.FILE_OPEN, "request_id": binary_id},
                b"",
            )
        )
        reply = replies.get(timeout=2.0)
        transport.release(binary_id)
        assert isinstance(reply, dict)
        assert reply["type"] == protocol.ERROR
        assert reply["error"]["code"] == "PROTOCOL_ERROR"
        assert "JSON frame" in reply["error"]["message"]
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_relative_path_uses_server_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    client, transport = _bridge_client(tmp_path, env=env)
    try:
        with client.open("relative.txt", "w", encoding="utf-8", newline="\n") as handle:
            handle.write("server-home")
        assert (home / "relative.txt").read_text(encoding="utf-8") == "server-home"
    finally:
        client.close()

    assert transport.stderr == []


def test_bridge_open_large_file_uses_bounded_binary_chunks(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path, chunk=4096)
    frames: list[dict[str, Any]] = []
    client.trace = frames.append
    path = tmp_path / "large.bin"
    payload = bytes(range(256)) * 200
    try:
        with client.open(path, "wb") as handle:
            handle.write(payload)
        with client.open(path, "rb") as handle:
            assert handle.read() == payload
    finally:
        client.close()

    writes = [frame for frame in frames if frame.get("type") == protocol.FILE_WRITE]
    reads = [frame for frame in frames if frame.get("type") == protocol.FILE_DATA]
    assert writes and reads
    assert all(frame["data_size"] <= 4096 for frame in writes + reads)
    assert transport.stderr == []


def test_bridge_open_unbuffered_large_read_write_and_bytes_path(tmp_path: Path) -> None:
    client, transport = _bridge_client(tmp_path, chunk=4096)
    path = tmp_path / "raw-large.bin"
    payload = bytes(range(256)) * 100
    try:
        with client.open(os.fsencode(str(path)), "wb", buffering=0) as handle:
            assert handle.name == os.fsencode(str(path))
            assert handle.write(payload) == len(payload)
        with client.open(os.fsencode(str(path)), "rb", buffering=0) as handle:
            assert handle.read() == payload
    finally:
        client.close()

    assert transport.stderr == []


def test_remote_instance_open_uses_live_get_working_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, transport = _bridge_client(tmp_path)
    instance = Instance(client, "ABCD2345")
    calls: list[str] = []

    def fake_exec(code: str, **kwargs: Any) -> Result:
        del kwargs
        calls.append(code)
        return Result(status=protocol.STATUS_OK, value=str(tmp_path))

    monkeypatch.setattr(instance, "exec", fake_exec)
    try:
        with instance.open("relative.txt", "w", encoding="utf-8", newline="\n") as handle:
            handle.write("relative")
        assert calls == ["getWorkingDir()"]
        with instance.open("relative.txt", "r", encoding="utf-8") as handle:
            assert handle.read() == "relative"
        assert calls == ["getWorkingDir()", "getWorkingDir()"]
    finally:
        client.close()

    assert transport.stderr == []


def test_local_instance_open_uses_live_get_working_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workdir = tmp_path / "ciw-cwd"
    workdir.mkdir()
    client = Client.local(runtime=tmp_path / "runtime")
    instance = Instance(client, "ABCD2345")
    calls: list[str] = []

    def fake_exec(code: str, **kwargs: Any) -> Result:
        del kwargs
        calls.append(code)
        return Result(status=protocol.STATUS_OK, value=str(workdir))

    monkeypatch.setattr(instance, "exec", fake_exec)
    try:
        with instance.open("local.txt", "w", encoding="utf-8", newline="\n") as handle:
            handle.write("local")
        assert calls == ["getWorkingDir()"]
        assert (workdir / "local.txt").read_text(encoding="utf-8") == "local"
    finally:
        client.close()


def test_instance_open_propagates_get_working_dir_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    instance = Instance(client, "ABCD2345")
    error = RuntimeError("getWorkingDir failed")

    def fake_exec(code: str, **kwargs: Any) -> Result:
        del code, kwargs
        raise error

    monkeypatch.setattr(instance, "exec", fake_exec)
    try:
        with pytest.raises(RuntimeError, match="getWorkingDir failed"):
            instance.open("missing.txt", "w")
    finally:
        client.close()
