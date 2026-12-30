"""Shared helpers for Client.open and Instance.open."""

from __future__ import annotations

import codecs
import contextlib
import errno
import io
import operator
import os
import warnings
from dataclasses import dataclass
from typing import Any, NoReturn

from .. import protocol
from ..errors import exception_for


@dataclass(frozen=True)
class ModeInfo:
    original: str
    base: str
    binary: bool
    updating: bool
    text: bool


@dataclass(frozen=True)
class PreparedOpen:
    file: str | bytes
    mode: str
    info: ModeInfo
    buffering: int
    buffer_size: int
    line_buffering: bool
    encoding: str | None
    errors: str | None
    newline: str | None


def normalize_file_arg(file: Any) -> str | bytes:
    if isinstance(file, int):
        raise TypeError("file must be a path, not a file descriptor")
    try:
        value = os.fspath(file)
    except TypeError as exc:
        raise TypeError("file must be a path-like object") from exc
    if not isinstance(value, (str, bytes)):
        raise TypeError("file must be a path-like object")
    if (isinstance(value, str) and "\0" in value) or (isinstance(value, bytes) and b"\0" in value):
        raise ValueError("embedded null byte")
    return value


def parse_mode(mode: Any) -> ModeInfo:
    if not isinstance(mode, str):
        raise TypeError("open() argument 'mode' must be str")
    if "U" in mode:
        raise ValueError("universal newline mode 'U' is not supported")
    if any(char not in "rwxab+t" for char in mode):
        raise ValueError(f"invalid mode: {mode!r}")
    bases = [char for char in mode if char in "rwxa"]
    if len(bases) > 1:
        if len(set(bases)) == 1:
            raise ValueError(f"invalid mode: {mode!r}")
        raise ValueError("must have exactly one of create/read/write/append mode")
    if mode.count("+") > 1:
        raise ValueError(f"invalid mode: {mode!r}")
    if len(bases) != 1:
        raise ValueError(
            "Must have exactly one of create/read/write/append mode and at most one plus"
        )
    binary = "b" in mode
    text_flag = "t" in mode
    if binary and text_flag:
        raise ValueError("can't have text and binary mode at once")
    if mode.count("b") > 1 or mode.count("t") > 1:
        raise ValueError(f"invalid mode: {mode!r}")
    return ModeInfo(
        original=mode,
        base=bases[0],
        binary=binary,
        updating="+" in mode,
        text=not binary,
    )


def buffer_mode(info: ModeInfo) -> str:
    """返回与内置文件对象底层 buffer 一致的二进制 ``mode`` 属性。"""

    if info.base == "w" and info.updating:
        return "rb+"
    return f"{info.base}b{'+' if info.updating else ''}"


def normalize_buffering(info: ModeInfo, buffering: Any) -> tuple[int, bool]:
    if isinstance(buffering, bool):
        buffering = int(buffering)
    if not isinstance(buffering, int):
        raise TypeError("'buffering' must be an integer")
    if buffering == 0:
        if not info.binary:
            raise ValueError("can't have unbuffered text I/O")
        return 0, False
    if buffering == 1:
        if info.binary:
            return io.DEFAULT_BUFFER_SIZE, False
        return io.DEFAULT_BUFFER_SIZE, True
    if buffering < 0:
        return io.DEFAULT_BUFFER_SIZE, False
    return buffering, False


def validate_text_options(
    info: ModeInfo,
    encoding: Any,
    errors: Any,
    newline: Any,
) -> None:
    if info.binary:
        if encoding is not None:
            raise ValueError("binary mode doesn't take an encoding argument")
        if errors is not None:
            raise ValueError("binary mode doesn't take an errors argument")
        if newline is not None:
            raise ValueError("binary mode doesn't take a newline argument")
        return
    if encoding is not None:
        if not isinstance(encoding, str):
            raise TypeError("encoding must be str or None")
        codecs.lookup(encoding)
    if errors is not None and not isinstance(errors, str):
        raise TypeError("errors must be str or None")
    if newline is not None:
        if not isinstance(newline, str):
            raise TypeError("newline must be str or None")
        if newline not in ("", "\n", "\r", "\r\n"):
            raise ValueError(f"illegal newline value: {newline!r}")


def prepare_open(
    file: Any,
    mode: Any = "r",
    buffering: Any = -1,
    encoding: Any = None,
    errors: Any = None,
    newline: Any = None,
) -> PreparedOpen:
    path = normalize_file_arg(file)
    info = parse_mode(mode)
    buffer_size, line_buffering = normalize_buffering(info, buffering)
    validate_text_options(info, encoding, errors, newline)
    return PreparedOpen(
        file=path,
        mode=info.original,
        info=info,
        buffering=buffering,
        buffer_size=buffer_size,
        line_buffering=line_buffering,
        encoding=encoding,
        errors=errors,
        newline=newline,
    )


def resolve_path(path: str | bytes, base: str | bytes | None = None) -> str | bytes:
    if isinstance(path, bytes):
        if b"\0" in path:
            raise ValueError("embedded null byte")
        if not path:
            return path
    else:
        if "\0" in path:
            raise ValueError("embedded null byte")
        if not path:
            return path
    if os.path.isabs(path):
        return path
    if base is None:
        base = os.path.expanduser("~")
    if isinstance(path, bytes):
        base_bytes = os.fsencode(base) if isinstance(base, str) else base
        return os.path.join(base_bytes, path)
    base_text = os.fsdecode(base) if isinstance(base, bytes) else base
    return os.path.join(base_text, path)


def open_local(prepared: PreparedOpen, base: str | bytes | None = None) -> Any:
    path = resolve_path(prepared.file, base)
    return open(
        path,
        prepared.mode,
        prepared.buffering,
        prepared.encoding,
        prepared.errors,
        prepared.newline,
    )


def mode_flags(info: ModeInfo) -> int:
    flags = getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    if info.base == "r":
        flags |= os.O_RDWR if info.updating else os.O_RDONLY
    elif info.base == "w":
        flags |= (os.O_RDWR if info.updating else os.O_WRONLY) | os.O_CREAT | os.O_TRUNC
    elif info.base == "x":
        flags |= (os.O_RDWR if info.updating else os.O_WRONLY) | os.O_CREAT | os.O_EXCL
    elif info.base == "a":
        flags |= (os.O_RDWR if info.updating else os.O_WRONLY) | os.O_CREAT | os.O_APPEND
    return flags


def os_error_details(exc: BaseException) -> dict[str, Any]:
    raw_errno = getattr(exc, "errno", None)
    filename = getattr(exc, "filename", None)
    if isinstance(filename, bytes):
        filename = os.fsdecode(filename)
    raw_strerror = getattr(exc, "strerror", None)
    return {
        "kind": type(exc).__name__,
        "errno": raw_errno,
        "filename": filename if isinstance(filename, str) else None,
        "strerror": str(raw_strerror) if raw_strerror is not None else None,
        "message": str(exc),
    }


def os_error_from_details(message: str, details: dict[str, Any]) -> OSError:
    raw_errno = details.get("errno")
    error_number = (
        raw_errno if isinstance(raw_errno, int) and not isinstance(raw_errno, bool) else None
    )
    raw_filename = details.get("filename")
    filename = raw_filename if isinstance(raw_filename, str) else None
    raw_strerror = details.get("strerror")
    strerror = str(raw_strerror) if raw_strerror is not None else message
    if error_number is not None:
        if filename is not None:
            return OSError(error_number, strerror, filename)
        return OSError(error_number, strerror)
    return OSError(message)


def raise_wire_error(error: Any, request_id: str | None = None) -> NoReturn:
    raw = error if isinstance(error, dict) else {}
    code = str(raw.get("code", "PROTOCOL_ERROR"))
    message = str(raw.get("message", "file operation failed"))
    raw_details = raw.get("details")
    details = dict(raw_details) if isinstance(raw_details, dict) else {}
    if code == "OS_ERROR":
        raise os_error_from_details(message, details)
    raise exception_for(
        code,
        message,
        details=details,
        request_id=request_id,
        retryable=bool(raw.get("retryable", False)),
    )


class RemoteRawIO(io.RawIOBase):
    def __init__(
        self,
        client: Any,
        handle: str,
        *,
        name: str | bytes,
        mode: str,
        readable: bool,
        writable: bool,
        position: int,
        chunk: int,
    ) -> None:
        super().__init__()
        self._client: Any = client
        self._handle = handle
        self._name = name
        self._mode = mode
        self._readable = readable
        self._writable = writable
        self._position = position
        self._chunk = max(protocol.MIN_CHUNK_SIZE, min(chunk, protocol.MAX_CHUNK_SIZE))

    @property
    def name(self) -> str | bytes:
        return self._name

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def closefd(self) -> bool:
        return True

    def readable(self) -> bool:
        self._check_open()
        return self._readable

    def writable(self) -> bool:
        self._check_open()
        return self._writable

    def seekable(self) -> bool:
        if self.closed:
            raise ValueError("I/O operation on closed file.")
        return True

    def isatty(self) -> bool:
        self._check_open()
        return False

    def fileno(self) -> int:
        self._check_open()
        raise io.UnsupportedOperation("fileno")

    def _check_open(self) -> None:
        if self.closed or self._client is None:
            raise ValueError("I/O operation on closed file.")

    def readinto(self, b: Any) -> int:
        self._check_open()
        if not self._readable:
            raise io.UnsupportedOperation("File not open for reading")
        view = memoryview(b).cast("B")
        if view.readonly:
            raise TypeError(
                f"readinto() argument must be read-write bytes-like object, not {type(b).__name__}"
            )
        total = 0
        while total < len(view):
            piece, position = self._client._file_read(
                self._handle,
                min(self._chunk, len(view) - total),
            )
            self._position = position
            if not piece:
                break
            view[total : total + len(piece)] = piece
            total += len(piece)
        return total

    def write(self, b: Any) -> int:
        self._check_open()
        if not self._writable:
            raise io.UnsupportedOperation("File not open for writing")
        view = memoryview(b).cast("B")
        total = 0
        while total < len(view):
            piece = view[total : total + self._chunk].tobytes()
            written, position = self._client._file_write(self._handle, piece)
            self._position = position
            if written != len(piece):
                raise OSError(errno.EIO, "short write")
            total += written
        return total

    def seek(self, offset: Any, whence: int = io.SEEK_SET) -> int:
        self._check_open()
        try:
            offset_value = operator.index(offset)
        except TypeError as exc:
            raise TypeError("an integer is required") from exc
        try:
            whence_value = operator.index(whence)
        except TypeError as exc:
            raise TypeError("an integer is required") from exc
        self._position = self._client._file_seek(self._handle, offset_value, whence_value)
        return self._position

    def tell(self) -> int:
        self._check_open()
        return self._position

    def truncate(self, size: Any = None) -> int:
        self._check_open()
        if not self._writable:
            raise io.UnsupportedOperation("File not open for writing")
        if size is not None:
            try:
                size = operator.index(size)
            except TypeError as exc:
                raise TypeError("an integer is required") from exc
        new_size, position = self._client._file_truncate(self._handle, size)
        self._position = position
        return new_size

    def flush(self) -> None:
        if self.closed:
            raise ValueError("I/O operation on closed file.")

    def close(self) -> None:
        if self.closed:
            return
        client = self._client
        super().close()
        self._client = None
        if client is not None and not client._closed:
            with contextlib.suppress(Exception):
                client._file_close(self._handle)


def open_remote(client: Any, prepared: PreparedOpen, base: str | bytes | None = None) -> Any:
    if prepared.info.binary and prepared.buffering == 1:
        warnings.warn(
            "line buffering (buffering=1) isn't supported in binary mode, "
            "the default buffer size will be used",
            RuntimeWarning,
            stacklevel=4,
        )
    handle, position, resolved = client._file_open(prepared, base)
    info = prepared.info
    readable = info.base == "r" or info.updating
    writable = info.base in "wxa" or info.updating
    raw = RemoteRawIO(
        client,
        handle,
        name=resolved,
        mode=buffer_mode(info),
        readable=readable,
        writable=writable,
        position=position,
        chunk=client.chunk,
    )
    if prepared.buffer_size == 0:
        return raw
    buffered = None
    try:
        if readable and writable:
            buffered = io.BufferedRandom(raw, prepared.buffer_size)
        elif readable:
            buffered = io.BufferedReader(raw, prepared.buffer_size)
        else:
            buffered = io.BufferedWriter(raw, prepared.buffer_size)
        if info.binary:
            return buffered
        wrapper = io.TextIOWrapper(
            buffered,
            # 远程文本流仍在客户端编解码，但默认编码必须与目标服务端一致，
            # 与 Client.run 未指定 encoding 时采用服务端握手编码的语义保持一致。
            encoding=prepared.encoding or getattr(client, "_server_encoding", None),
            errors=prepared.errors,
            newline=prepared.newline,
            line_buffering=prepared.line_buffering,
        )
        object.__setattr__(wrapper, "mode", prepared.mode)
        return wrapper
    except BaseException:
        close_target = buffered if buffered is not None else raw
        with contextlib.suppress(Exception):
            close_target.close()
        raise
