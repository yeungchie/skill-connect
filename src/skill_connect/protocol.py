"""Wire protocol primitives shared by client, Bridge and Agent.

The transport is a stream of frames:

    4-byte big-endian body length | 1-byte frame kind | payload

JSON frames carry a UTF-8 JSON object; binary frames carry a JSON metadata
object followed by raw bytes.

Bridge writes ``MAGIC`` once before its first frame so an SSH banner or MOTD
cannot be mistaken for a frame header.
"""

from __future__ import annotations

import json
import secrets
import socket
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import IO, Any

try:  # package import
    from .errors import FrameTooLarge, WireError
except ImportError:  # pragma: no cover - installed script mode
    from importlib import import_module

    _errors = import_module("errors")
    FrameTooLarge = _errors.FrameTooLarge
    WireError = _errors.WireError

PROTOCOL_VERSION = 1
FRAME_JSON = 1
FRAME_BINARY = 2
DEFAULT_MAX_FRAME = 4 * 1024 * 1024
DEFAULT_INLINE_BUDGET = 256 * 1024
MIN_INLINE_BUDGET = 4 * 1024
# 给 RES_DATA/ARG_* 信封和 JSON 转义留出最终帧余量。
MAX_INLINE_BUDGET = DEFAULT_MAX_FRAME - 64 * 1024
DEFAULT_CHUNK_SIZE = 64 * 1024
MIN_CHUNK_SIZE = 4 * 1024
# 单块保持有界，给元数据和帧头留出余量，避免单帧超过 4 MiB 上限。
MAX_CHUNK_SIZE = 512 * 1024
MAX_MAGIC_SCAN = 64 * 1024
MAGIC = b"SKILL-CONNECT/1\n"

HELLO = "HELLO"
HELLO_ACK = "HELLO_ACK"
LIST = "LIST"
LIST_RESULT = "LIST_RESULT"
DETACH = "DETACH"
EXEC = "EXEC"
OP = "OP"
EXIT = "EXIT"
X11_DIAGNOSE = "X11_DIAGNOSE"
X11_SCREENSHOT = "X11_SCREENSHOT"
X11_KEYMAP = "X11_KEYMAP"
X11_CLICK = "X11_CLICK"
X11_KEY = "X11_KEY"
X11_CLOSE_WINDOW = "X11_CLOSE_WINDOW"
RUN = "RUN"
RUN_READY = "RUN_READY"
RUN_INPUT = "RUN_INPUT"
RUN_CANCEL = "RUN_CANCEL"
RUN_RESULT = "RUN_RESULT"
RUN_BEGIN = "RUN_BEGIN"
RUN_CHUNK = "RUN_CHUNK"
RUN_END = "RUN_END"
FILE_OPEN = "FILE_OPEN"
FILE_READ = "FILE_READ"
FILE_WRITE = "FILE_WRITE"
FILE_SEEK = "FILE_SEEK"
FILE_TRUNCATE = "FILE_TRUNCATE"
FILE_CLOSE = "FILE_CLOSE"
FILE_DATA = "FILE_DATA"
FILE_OK = "FILE_OK"
ARG_BEGIN = "ARG_BEGIN"
ARG_CHUNK = "ARG_CHUNK"
ARG_END = "ARG_END"
ARG_ACK = "ARG_ACK"
ARG_ABORT = "ARG_ABORT"
XFER_GET = "XFER_GET"
RES_DATA = "RES_DATA"
RES_BEGIN = "RES_BEGIN"
RES_CHUNK = "RES_CHUNK"
RES_END = "RES_END"
RES_BINARY_BEGIN = "RES_BINARY_BEGIN"
RES_BINARY_CHUNK = "RES_BINARY_CHUNK"
RES_BINARY_END = "RES_BINARY_END"
BUSY = "BUSY"
QUERY = "QUERY"
ACK = "ACK"
RELEASE = "RELEASE"
RELEASE_BATCH = "RELEASE_BATCH"
ERROR = "ERROR"
BYE = "BYE"

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_BUSY = "busy"
STATUS_TIMEOUT = "timeout"
STATUS_UNCERTAIN = "uncertain"
STATUS_REJECTED = "rejected"


def unix_family() -> int:
    family = getattr(socket, "AF_UNIX", None)
    if family is None:
        raise OSError("AF_UNIX is not supported on this platform")
    return int(family)


def new_request_id() -> str:
    return "r_" + secrets.token_hex(12)


def new_session_id() -> str:
    return "s_" + secrets.token_hex(8)


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))


def clamp_inline_budget(value: Any) -> int:
    """把 inline 预算收敛到协议允许范围。"""

    return _clamp_int(value, DEFAULT_INLINE_BUDGET, MIN_INLINE_BUDGET, MAX_INLINE_BUDGET)


def clamp_chunk_size(value: Any) -> int:
    """把分块大小收敛到协议允许范围。"""

    return _clamp_int(value, DEFAULT_CHUNK_SIZE, MIN_CHUNK_SIZE, MAX_CHUNK_SIZE)


def display_code(code: str) -> str:
    """Group an eight-character code for display; leave other lengths as-is."""

    if len(code) == 8:
        return f"{code[:4]}-{code[4:]}"
    return code


def _encode_json(value: Any) -> bytes:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    # 任意字节路径经 fsdecode 后可能含 lone surrogate，直接 UTF-8 编码会失败；
    # backslashreplace 会生成合法的 \uXXXX JSON 转义，接收端可还原原字符串。
    return text.encode("utf-8", "backslashreplace")


def json_size(value: Any) -> int:
    """Return the UTF-8 byte length of ``value`` as a JSON payload."""

    return len(_encode_json(value))


def dumps(message: dict[str, Any]) -> bytes:
    return _encode_json(message)


def loads(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireError(f"invalid JSON frame: {exc}") from exc
    if not isinstance(value, dict):
        raise WireError("frame payload must be a JSON object")
    return value


@dataclass(frozen=True, repr=False)
class BinaryFrame:
    """A frame whose payload is raw bytes with a JSON metadata header."""

    meta: dict[str, Any]
    data: bytes

    def __repr__(self) -> str:
        return f"BinaryFrame(meta={self.meta!r}, data_size={len(self.data)})"


def frame_meta(frame: dict[str, Any] | BinaryFrame) -> dict[str, Any]:
    return frame.meta if isinstance(frame, BinaryFrame) else frame


def encode_frame(
    message: dict[str, Any] | BinaryFrame,
    *,
    max_frame: int = DEFAULT_MAX_FRAME,
) -> bytes:
    if isinstance(message, BinaryFrame):
        if not isinstance(message.meta, dict):
            raise TypeError("binary frame metadata must be a dict")
        meta = dumps(message.meta)
        data = bytes(message.data)
        body = bytes([FRAME_BINARY]) + len(meta).to_bytes(4, "big") + meta + data
    else:
        if not isinstance(message, dict):
            raise TypeError("frame message must be a dict or BinaryFrame")
        body = bytes([FRAME_JSON]) + dumps(message)
    if len(body) > max_frame:
        raise FrameTooLarge(
            f"frame body is {len(body)} bytes; limit is {max_frame}",
            details={"size": len(body), "limit": max_frame},
        )
    return len(body).to_bytes(4, "big") + body


def _read_exact(stream: IO[bytes], size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise WireError(f"unexpected EOF with {remaining} bytes remaining")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def decode_frame(
    header: bytes,
    body: bytes,
    *,
    max_frame: int = DEFAULT_MAX_FRAME,
) -> dict[str, Any] | BinaryFrame:
    if len(header) != 4:
        raise WireError("frame header must be 4 bytes")
    length = int.from_bytes(header, "big")
    if length > max_frame:
        raise FrameTooLarge(
            f"frame body is {length} bytes; limit is {max_frame}",
            details={"size": length, "limit": max_frame},
        )
    if len(body) != length:
        raise WireError(f"frame body is {len(body)} bytes; header says {length}")
    if not body:
        raise WireError("frame body is empty")
    kind = body[0]
    payload = body[1:]
    if kind == FRAME_JSON:
        return loads(payload)
    if kind == FRAME_BINARY:
        if len(payload) < 4:
            raise WireError("binary frame has incomplete metadata length")
        meta_len = int.from_bytes(payload[:4], "big")
        if meta_len > len(payload) - 4:
            raise WireError("binary frame metadata exceeds payload")
        meta = loads(payload[4 : 4 + meta_len])
        return BinaryFrame(meta, payload[4 + meta_len :])
    raise WireError(f"unknown frame kind: {kind:#x}")


class FrameReader:
    """Blocking frame reader over a binary stream."""

    def __init__(self, stream: IO[bytes], *, max_frame: int = DEFAULT_MAX_FRAME) -> None:
        self.stream = stream
        self.max_frame = max_frame

    def read(self) -> dict[str, Any] | BinaryFrame | None:
        header = self.stream.read(4)
        if not header:
            return None
        if len(header) != 4:
            header += _read_exact(self.stream, 4 - len(header))
        length = int.from_bytes(header, "big")
        if length > self.max_frame:
            raise FrameTooLarge(
                f"frame body is {length} bytes; limit is {self.max_frame}",
                details={"size": length, "limit": self.max_frame},
            )
        return decode_frame(header, _read_exact(self.stream, length), max_frame=self.max_frame)

    def read_magic(self, magic: bytes = MAGIC) -> None:
        """Skip an SSH banner/preamble until ``magic`` is found."""

        seen = bytearray()
        while len(seen) <= MAX_MAGIC_SCAN:
            chunk = self.stream.read(1)
            if not chunk:
                raise WireError("connection closed before protocol magic")
            seen += chunk
            if seen.endswith(magic):
                return
        raise WireError("protocol magic not found within preamble limit")


class FrameWriter:
    """Frame writer guarded by an optional lock for multi-threaded Bridge use."""

    def __init__(
        self,
        stream: IO[bytes],
        *,
        max_frame: int = DEFAULT_MAX_FRAME,
        lock: AbstractContextManager[object] | None = None,
    ) -> None:
        self.stream = stream
        self.max_frame = max_frame
        self._lock = lock

    def write(self, message: dict[str, Any] | BinaryFrame) -> None:
        data = encode_frame(message, max_frame=self.max_frame)
        if self._lock is None:
            self.stream.write(data)
            self.stream.flush()
            return
        with self._lock:
            self.stream.write(data)
            self.stream.flush()
