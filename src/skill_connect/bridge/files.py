"""Bridge-side file service for ``Client.open``."""

from __future__ import annotations

import contextlib
import errno
import os
import queue
import secrets
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .. import protocol
from .._internal import fileio as _file
from .._internal import run as _run
from ..errors import FrameTooLarge, WireError


@dataclass
class _OpenFile:
    fd: int
    path: str | bytes


class FileService:
    """Handle FILE_* requests without involving the Agent or CIW."""

    def __init__(self, emit: Callable[[dict[str, Any] | protocol.BinaryFrame], None]) -> None:
        self.emit = emit
        self._queue: queue.Queue[dict[str, Any] | protocol.BinaryFrame | None] = queue.Queue()
        self._handles: dict[str, _OpenFile] = {}
        self._closed = False
        self._worker = threading.Thread(target=self._run, name="file-service", daemon=True)
        self._worker.start()

    def handle(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        if not self._closed:
            self._queue.put(message)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put(None)
        self._worker.join(timeout=2.0)

    def _run(self) -> None:
        try:
            while True:
                message = self._queue.get()
                if message is None:
                    break
                self._dispatch(message)
        finally:
            self._close_handles()

    def _emit(self, frame: dict[str, Any] | protocol.BinaryFrame) -> bool:
        if self._closed:
            return False
        try:
            self.emit(frame)
            return True
        except (OSError, FrameTooLarge, WireError):
            return False

    def _error(
        self,
        request_id: str | None,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        message = message.encode("utf-8", "backslashreplace").decode("utf-8")
        error: dict[str, Any] = {
            "code": code,
            "message": message,
            "repr": message,
            "retryable": False,
        }
        if details:
            error["details"] = details
        self._emit(
            {
                "type": protocol.ERROR,
                "request_id": request_id,
                "status": protocol.STATUS_ERROR,
                "error": error,
            }
        )

    def _dispatch(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        meta = protocol.frame_meta(message)
        kind = meta.get("type")
        raw_id = meta.get("request_id")
        request_id = raw_id if isinstance(raw_id, str) and raw_id else None
        if request_id is None:
            self._error(None, "PROTOCOL_ERROR", f"{kind} frame has no request_id")
            return
        try:
            if kind == protocol.FILE_OPEN:
                self._open(message, request_id)
            elif kind == protocol.FILE_READ:
                self._read(message, request_id)
            elif kind == protocol.FILE_WRITE:
                self._write(message, request_id)
            elif kind == protocol.FILE_SEEK:
                self._seek(message, request_id)
            elif kind == protocol.FILE_TRUNCATE:
                self._truncate(message, request_id)
            elif kind == protocol.FILE_CLOSE:
                self._close_file(message, request_id)
            else:
                raise ValueError(f"unsupported file frame: {kind!r}")
        except OSError as exc:
            self._error(request_id, "OS_ERROR", str(exc), details=_file.os_error_details(exc))
        except (TypeError, ValueError, KeyError) as exc:
            self._error(request_id, "PROTOCOL_ERROR", str(exc))
        except Exception as exc:  # noqa: BLE001 - worker must always answer
            self._error(request_id, "FILE_ERROR", str(exc))

    @staticmethod
    def _require_json(
        message: dict[str, Any] | protocol.BinaryFrame,
        kind: str,
    ) -> dict[str, Any]:
        if not isinstance(message, dict):
            raise TypeError(f"{kind} must be a JSON frame")
        return message

    @staticmethod
    def _require_int(value: Any, name: str, *, minimum: int | None = None) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an integer")
        if minimum is not None and value < minimum:
            raise ValueError(f"{name} must be >= {minimum}")
        return value

    def _lookup(self, meta: dict[str, Any]) -> tuple[str, _OpenFile]:
        handle = meta.get("handle")
        if not isinstance(handle, str) or not handle:
            raise TypeError("invalid file handle")
        entry = self._handles.get(handle)
        if entry is None:
            raise OSError(errno.EBADF, os.strerror(errno.EBADF), handle)
        return handle, entry

    def _open(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        meta = self._require_json(message, protocol.FILE_OPEN)
        path = _run.unwire_value(meta.get("path"))
        mode = meta.get("mode")
        info = _file.parse_mode(mode)
        raw_base = meta.get("base")
        base = None if raw_base is None else _run.unwire_value(raw_base)
        resolved = _file.resolve_path(path, base)
        fd = os.open(resolved, _file.mode_flags(info), 0o666)
        try:
            with contextlib.suppress(OSError):
                os.set_inheritable(fd, False)
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), resolved)
            if info.base == "a":
                # O_APPEND 只约束写入位置；Python 的追加模式打开后初始位置在文件末尾。
                os.lseek(fd, 0, os.SEEK_END)
            position = os.lseek(fd, 0, os.SEEK_CUR)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        handle = "f_" + secrets.token_hex(12)
        self._handles[handle] = _OpenFile(fd=fd, path=resolved)
        if not self._emit(
            {
                "type": protocol.FILE_OK,
                "request_id": request_id,
                "handle": handle,
                "path": _run.wire_value(resolved),
                "position": position,
            }
        ):
            self._handles.pop(handle, None)
            with contextlib.suppress(OSError):
                os.close(fd)

    def _read(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        meta = self._require_json(message, protocol.FILE_READ)
        _handle, entry = self._lookup(meta)
        size = self._require_int(meta.get("size"), "size", minimum=0)
        if size > protocol.MAX_CHUNK_SIZE:
            raise ValueError(f"size must be <= {protocol.MAX_CHUNK_SIZE}")
        data = os.read(entry.fd, size) if size else b""
        position = os.lseek(entry.fd, 0, os.SEEK_CUR)
        self._emit(
            protocol.BinaryFrame(
                {
                    "type": protocol.FILE_DATA,
                    "request_id": request_id,
                    "position": position,
                },
                data,
            )
        )

    def _write(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        if not isinstance(message, protocol.BinaryFrame):
            raise TypeError("FILE_WRITE must be a binary frame")
        meta = message.meta
        _handle, entry = self._lookup(meta)
        data = message.data
        view = memoryview(data)
        written = 0
        while written < len(view):
            count = os.write(entry.fd, view[written:])
            if count <= 0:
                raise OSError(errno.EIO, os.strerror(errno.EIO), entry.path)
            written += count
        position = os.lseek(entry.fd, 0, os.SEEK_CUR)
        self._emit(
            {
                "type": protocol.FILE_OK,
                "request_id": request_id,
                "written": written,
                "position": position,
            }
        )

    def _seek(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        meta = self._require_json(message, protocol.FILE_SEEK)
        _handle, entry = self._lookup(meta)
        offset = self._require_int(meta.get("offset"), "offset")
        whence = self._require_int(meta.get("whence"), "whence")
        position = os.lseek(entry.fd, offset, whence)
        self._emit(
            {
                "type": protocol.FILE_OK,
                "request_id": request_id,
                "position": position,
            }
        )

    def _truncate(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        meta = self._require_json(message, protocol.FILE_TRUNCATE)
        _handle, entry = self._lookup(meta)
        raw_size = meta.get("size")
        if raw_size is None:
            size = os.lseek(entry.fd, 0, os.SEEK_CUR)
        else:
            size = self._require_int(raw_size, "size")
        os.ftruncate(entry.fd, size)
        position = os.lseek(entry.fd, 0, os.SEEK_CUR)
        self._emit(
            {
                "type": protocol.FILE_OK,
                "request_id": request_id,
                "size": size,
                "position": position,
            }
        )

    def _close_file(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        request_id: str,
    ) -> None:
        meta = self._require_json(message, protocol.FILE_CLOSE)
        handle, entry = self._lookup(meta)
        self._handles.pop(handle, None)
        os.close(entry.fd)
        self._emit({"type": protocol.FILE_OK, "request_id": request_id})

    def _close_handles(self) -> None:
        handles = list(self._handles.values())
        self._handles.clear()
        for entry in handles:
            with contextlib.suppress(OSError):
                os.close(entry.fd)
