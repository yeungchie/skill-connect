"""Wire protocol primitives shared by client, Bridge and Agent.

The transport is a stream of frames:

    4-byte big-endian payload length | UTF-8 JSON object

Bridge writes ``MAGIC`` once before its first frame so an SSH banner or MOTD
cannot be mistaken for a frame header.
"""

from __future__ import annotations

import json
import secrets
import socket
from contextlib import AbstractContextManager
from typing import IO, Any

try:  # package import
    from .errors import FrameTooLarge, WireError
except ImportError:  # pragma: no cover - installed script mode
    from importlib import import_module

    _errors = import_module("errors")
    FrameTooLarge = _errors.FrameTooLarge
    WireError = _errors.WireError

PROTOCOL_VERSION = 2
DEFAULT_MAX_FRAME = 4 * 1024 * 1024
DEFAULT_INLINE_BUDGET = 256 * 1024
MIN_INLINE_BUDGET = 4 * 1024
# 给 RES_DATA/ARG_* 信封和 JSON 转义留出最终帧余量。
MAX_INLINE_BUDGET = DEFAULT_MAX_FRAME - 64 * 1024
DEFAULT_CHUNK_SIZE = 64 * 1024
MIN_CHUNK_SIZE = 4 * 1024
# 512 KiB 为 JSON 最坏转义（约 6 倍）和帧头留出余量，避免单块超过 4 MiB 帧上限。
MAX_CHUNK_SIZE = 512 * 1024
MAX_MAGIC_SCAN = 64 * 1024
MAGIC = b"SKILL-CONNECT/2\n"

HELLO = "HELLO"
HELLO_ACK = "HELLO_ACK"
LIST = "LIST"
LIST_RESULT = "LIST_RESULT"
DETACH = "DETACH"
EXEC = "EXEC"
OP = "OP"
RUN = "RUN"
RUN_READY = "RUN_READY"
RUN_INPUT = "RUN_INPUT"
RUN_RESULT = "RUN_RESULT"
RUN_BEGIN = "RUN_BEGIN"
RUN_CHUNK = "RUN_CHUNK"
RUN_END = "RUN_END"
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


def dumps(message: dict[str, Any]) -> bytes:
    text = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    # 任意字节路径经 fsdecode 后可能含 lone surrogate，直接 UTF-8 编码会失败；
    # backslashreplace 会生成合法的 \uXXXX JSON 转义，接收端可还原原字符串。
    return text.encode("utf-8", "backslashreplace")


def loads(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireError(f"invalid JSON frame: {exc}") from exc
    if not isinstance(value, dict):
        raise WireError("frame payload must be a JSON object")
    return value


def encode_frame(message: dict[str, Any], *, max_frame: int = DEFAULT_MAX_FRAME) -> bytes:
    payload = dumps(message)
    if len(payload) > max_frame:
        raise FrameTooLarge(
            f"frame payload is {len(payload)} bytes; limit is {max_frame}",
            details={"size": len(payload), "limit": max_frame},
        )
    return len(payload).to_bytes(4, "big") + payload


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
    header: bytes, payload: bytes, *, max_frame: int = DEFAULT_MAX_FRAME
) -> dict[str, Any]:
    if len(header) != 4:
        raise WireError("frame header must be 4 bytes")
    length = int.from_bytes(header, "big")
    if length > max_frame:
        raise FrameTooLarge(
            f"frame payload is {length} bytes; limit is {max_frame}",
            details={"size": length, "limit": max_frame},
        )
    if len(payload) != length:
        raise WireError(f"frame payload is {len(payload)} bytes; header says {length}")
    return loads(payload)


class FrameReader:
    """Blocking frame reader over a binary stream."""

    def __init__(self, stream: IO[bytes], *, max_frame: int = DEFAULT_MAX_FRAME) -> None:
        self.stream = stream
        self.max_frame = max_frame

    def read(self) -> dict[str, Any] | None:
        header = self.stream.read(4)
        if not header:
            return None
        if len(header) != 4:
            header += _read_exact(self.stream, 4 - len(header))
        length = int.from_bytes(header, "big")
        if length > self.max_frame:
            raise FrameTooLarge(
                f"frame payload is {length} bytes; limit is {self.max_frame}",
                details={"size": length, "limit": self.max_frame},
            )
        return loads(_read_exact(self.stream, length))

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

    def write(self, message: dict[str, Any]) -> None:
        data = encode_frame(message, max_frame=self.max_frame)
        if self._lock is None:
            self.stream.write(data)
            self.stream.flush()
            return
        with self._lock:
            self.stream.write(data)
            self.stream.flush()
