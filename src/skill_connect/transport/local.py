"""Local same-machine transport: connect straight to an Agent socket."""

from __future__ import annotations

import contextlib
import queue
import socket
import threading
from pathlib import Path
from typing import Any

from .. import protocol
from .._internal import jsoncodec
from .._internal import runtime as _runtime
from ..errors import InstanceNotFound, SessionGone, TransportError
from ._pump import ReaderPump

# 保持原有名字，client.py 与测试不需要跟着换导入。
default_runtime_dir = _runtime.runtime_dir
normalize_code = _runtime.normalize_code
list_instances = _runtime.read_instances


def read_instance(code: str, runtime: Path | None = None) -> dict[str, Any]:
    runtime = runtime or default_runtime_dir()
    path = runtime / "instances" / f"{normalize_code(code)}.json"
    try:
        data = jsoncodec.loads(_runtime.read_text_retry(path))
    except FileNotFoundError as exc:
        raise InstanceNotFound(f"no live instance {code!r}") from exc
    except (OSError, jsoncodec.JSONDecodeError) as exc:
        raise SessionGone(f"instance registry entry is unreadable: {path}") from exc
    return data


class LocalTransport:
    def __init__(self, code: str, *, runtime: Path | None = None) -> None:
        entry = read_instance(code, runtime)
        address = str(entry.get("socket", ""))
        if not address:
            raise SessionGone(f"instance {code!r} has no socket address")
        self.code = normalize_code(code)
        try:
            if address.startswith("tcp:"):
                _, host, port = address.split(":", 2)
                self.sock = socket.create_connection((host, int(port)), timeout=10.0)
            else:
                self.sock = socket.socket(protocol.unix_family(), socket.SOCK_STREAM)
                self.sock.settimeout(10.0)
                self.sock.connect(address)
        except OSError as exc:
            raise TransportError(f"cannot connect to instance {self.code}: {exc}") from exc
        self.sock.settimeout(None)
        self._writer_stream = self.sock.makefile("wb")
        self._reader_stream = self.sock.makefile("rb")
        self._writer = protocol.FrameWriter(self._writer_stream, lock=threading.Lock())
        self._pump = ReaderPump(self._reader_stream)
        self._pump.start()

    def send(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        try:
            self._writer.write(message)
        except (OSError, ValueError) as exc:
            raise SessionGone(f"agent connection closed: {self.code}") from exc

    def recv(self, timeout: float | None = None) -> dict[str, Any] | protocol.BinaryFrame | None:
        return self._pump.recv(timeout)

    def expect(self, key: str) -> queue.Queue[Any]:
        return self._pump.expect(key)

    def release(self, key: str) -> None:
        self._pump.release(key)

    def close(self) -> None:
        self._pump.close()
        with contextlib.suppress(Exception):
            self._writer.write({"type": protocol.BYE})
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_WR)
        with contextlib.suppress(OSError):
            self.sock.close()
        self._pump.join()
        if not self._pump.thread.is_alive():
            with contextlib.suppress(Exception):
                self._reader_stream.close()
            with contextlib.suppress(Exception):
                self._writer_stream.close()
