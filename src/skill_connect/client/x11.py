"""Client-side X11 sideband session handle."""

from __future__ import annotations

import hashlib
import math
import queue
import time
from typing import TYPE_CHECKING, Any

from .. import protocol
from .._internal.runtime import normalize_code
from ..errors import (
    InstanceGone,
    ProtocolError,
    SessionGone,
    TransportError,
    WireError,
    X11Timeout,
    X11Unavailable,
    exception_for,
)
from .diagnostics import Diagnosis, Screenshot, WindowInfo

if TYPE_CHECKING:
    from .core import Client

_SIDEBAND_RESPONSE_GRACE = 2.0


def _validate_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a positive finite number")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be a positive finite number")
    return value


def _resolve_action_target(
    target: WindowInfo | int,
    expect_fingerprint: str | None,
) -> tuple[int, str]:
    if isinstance(target, WindowInfo):
        if expect_fingerprint is not None:
            raise ValueError("expect_fingerprint must be omitted when target is a WindowInfo")
        if isinstance(target.window_id, bool) or not isinstance(target.window_id, int):
            raise TypeError("WindowInfo.window_id must be an integer")
        if target.window_id <= 0:
            raise ValueError("WindowInfo.window_id must be positive")
        if not isinstance(target.fingerprint, str):
            raise TypeError("WindowInfo.fingerprint must be a string")
        if not target.fingerprint:
            raise ValueError("WindowInfo.fingerprint must not be empty")
        return target.window_id, target.fingerprint
    if isinstance(target, bool) or not isinstance(target, int):
        raise TypeError("target must be a WindowInfo or integer window_id")
    if target <= 0:
        raise ValueError("window_id must be positive")
    if expect_fingerprint is None:
        raise TypeError("expect_fingerprint is required when target is an integer window_id")
    if not isinstance(expect_fingerprint, str):
        raise TypeError("expect_fingerprint must be a string")
    if not expect_fingerprint:
        raise ValueError("expect_fingerprint must not be empty")
    return target, expect_fingerprint


class X11Session:
    """目标实例的 X11 旁路句柄，不是 SKILL Instance，也不占用活跃实例名额。"""

    def __init__(self, client: Client, code: str, *, label: str | None = None) -> None:
        self.client = client
        self.code = normalize_code(code)
        self.display = protocol.display_code(self.code)
        self.label = label
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise SessionGone("X11 session is closed")
        if self.client._closed:
            raise SessionGone("client is closed")

    def diagnose(self, timeout: float = 5.0) -> Diagnosis:
        """Read Agent/CIW/X11 diagnostics without taking the instance request lock."""

        value = _validate_timeout(timeout)
        reply = self._sideband_request(protocol.X11_DIAGNOSE, timeout=value)
        return Diagnosis.from_wire(reply.get("value"))

    def keys(self, timeout: float = 5.0) -> tuple[str, ...]:
        """Return key names usable by ``key()`` without modifiers on the Agent."""

        value = _validate_timeout(timeout)
        reply = self._sideband_request(protocol.X11_KEYMAP, timeout=value)
        raw = reply.get("value")
        if not isinstance(raw, list) or any(not isinstance(item, str) or not item for item in raw):
            raise ProtocolError("X11_KEYMAP returned invalid key list")
        return tuple(raw)

    def wait_modal(self, timeout: float = 8.0) -> WindowInfo | None:
        """Poll diagnose() until a modal window appears; return None on timeout."""

        total = _validate_timeout(timeout)
        deadline = time.monotonic() + total
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            diagnosis = self.diagnose(timeout=min(3.0, remaining))
            modal_windows = [window for window in diagnosis.windows if window.modal]
            if modal_windows:
                active = next(
                    (window for window in modal_windows if window.active or window.focused),
                    None,
                )
                return active or modal_windows[0]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.05, remaining))

    def screenshot(
        self,
        scope: str = "window",
        window_id: int | None = None,
        margin: int = 0,
        include_cursor: bool = True,
        timeout: float = 10.0,
    ) -> Screenshot:
        """Capture a screenshot over the X11 sideband."""

        if not isinstance(scope, str):
            raise TypeError("scope must be a string")
        if scope not in {"content", "window", "screen"}:
            raise ValueError("scope must be 'content', 'window', or 'screen'")
        if window_id is not None:
            if isinstance(window_id, bool) or not isinstance(window_id, int):
                raise TypeError("window_id must be an integer or None")
            if window_id <= 0:
                raise ValueError("window_id must be positive")
        if isinstance(margin, bool) or not isinstance(margin, int):
            raise TypeError("margin must be an integer")
        if margin < 0:
            raise ValueError("margin must be >= 0")
        if not isinstance(include_cursor, bool):
            raise TypeError("include_cursor must be a boolean")
        value = _validate_timeout(timeout)
        return self._sideband_request(
            protocol.X11_SCREENSHOT,
            timeout=value,
            extra={
                "scope": scope,
                "window_id": window_id,
                "margin": margin,
                "include_cursor": include_cursor,
            },
            binary=True,
        )

    def click(
        self,
        target: WindowInfo | int,
        x: int,
        y: int,
        *,
        button: str = "left",
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Inject one left/middle/right click at root coordinates.

        ``target`` may be a ``WindowInfo`` snapshot (uses its window ID and
        fingerprint) or an integer window ID requiring ``expect_fingerprint``.
        """

        window_id, fingerprint = _resolve_action_target(target, expect_fingerprint)
        if (
            isinstance(x, bool)
            or not isinstance(x, int)
            or isinstance(y, bool)
            or not isinstance(y, int)
        ):
            raise TypeError("x and y must be integers")
        if x < 0 or y < 0:
            raise ValueError("x and y must be non-negative")
        if not isinstance(button, str):
            raise TypeError("button must be a string")
        if button not in {"left", "middle", "right"}:
            raise ValueError("button must be 'left', 'middle', or 'right'")
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_CLICK,
            timeout=value,
            extra={
                "window_id": window_id,
                "x": x,
                "y": y,
                "button": button,
                "expect_fingerprint": fingerprint,
            },
        )

    def key(
        self,
        target: WindowInfo | int,
        key: str,
        *,
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Inject one X11 keysym press/release to the focused target window.

        ``target`` may be a ``WindowInfo`` snapshot (uses its window ID and
        fingerprint) or an integer window ID requiring ``expect_fingerprint``.
        """

        window_id, fingerprint = _resolve_action_target(target, expect_fingerprint)
        if not isinstance(key, str):
            raise TypeError("key must be a string")
        if not key:
            raise ValueError("key must not be empty")
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_KEY,
            timeout=value,
            extra={
                "window_id": window_id,
                "key": key,
                "expect_fingerprint": fingerprint,
            },
        )

    def close_window(
        self,
        target: WindowInfo | int,
        *,
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Send WM_DELETE_WINDOW to ask the target window to close gracefully.

        ``target`` may be a ``WindowInfo`` snapshot (uses its window ID and
        fingerprint) or an integer window ID requiring ``expect_fingerprint``.
        """

        window_id, fingerprint = _resolve_action_target(target, expect_fingerprint)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_CLOSE_WINDOW,
            timeout=value,
            extra={
                "window_id": window_id,
                "expect_fingerprint": fingerprint,
            },
        )

    def _sideband_request(
        self,
        kind: str,
        *,
        timeout: float,
        extra: dict[str, Any] | None = None,
        binary: bool = False,
    ) -> Any:
        """Send a sideband request without acquiring an ``Instance`` lock."""

        self._ensure_open()
        request_id = protocol.new_request_id()
        message: dict[str, Any] = {
            "type": kind,
            "request_id": request_id,
            "instance": self.display,
            "timeout": float(timeout),
        }
        if extra:
            message.update(extra)
        transport = self.client._transport_for(self.code)
        replies = transport.expect(request_id)
        deadline = time.monotonic() + float(timeout) + _SIDEBAND_RESPONSE_GRACE
        assembler: _ScreenshotAssembler | None = None
        try:
            self.client._trace(message)
            self._send(transport, message)
            while True:
                if self._closed or self.client._closed:
                    raise SessionGone("X11 session is closed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise X11Timeout(f"{kind} timed out after {float(timeout):g}s")
                try:
                    reply = replies.get(timeout=min(0.1, remaining))
                except queue.Empty:
                    continue
                if reply is None:
                    if self._closed or self.client._closed:
                        raise SessionGone("X11 session is closed")
                    self._drop_transport(transport)
                    if self.client.is_local:
                        raise InstanceGone(f"instance {self.display} is gone (connection closed)")
                    raise SessionGone("connection closed while waiting for a reply")
                if isinstance(reply, BaseException):
                    if self._closed or self.client._closed:
                        raise SessionGone("X11 session is closed") from reply
                    self._drop_transport(transport)
                    if isinstance(reply, WireError):
                        raise reply
                    raise TransportError(str(reply)) from reply
                if isinstance(reply, protocol.BinaryFrame):
                    if not binary or assembler is None:
                        raise ProtocolError(f"unexpected binary reply for {kind}")
                    assembler.add(reply.meta, reply.data)
                    continue
                reply_kind = reply.get("type")
                if reply_kind == protocol.ERROR:
                    error = reply.get("error") or {}
                    code = str(error.get("code", "SKILL_ERROR"))
                    text = str(error.get("message", "request failed"))
                    if code == "PROTOCOL_ERROR" and text.startswith(
                        f"unsupported message type: {kind}"
                    ):
                        raise X11Unavailable(
                            f"server does not support {kind}; update skill-connect on the "
                            "server and restart Virtuoso/agent before retrying",
                            code="X11_UNAVAILABLE",
                            details={**dict(error.get("details") or {}), "kind": kind},
                            request_id=request_id,
                        )
                    raise exception_for(
                        code,
                        text,
                        details=dict(error.get("details") or {}),
                        request_id=request_id,
                        retryable=bool(error.get("retryable", False)),
                    )
                if binary:
                    if reply_kind == protocol.RES_BINARY_BEGIN:
                        if assembler is not None:
                            raise ProtocolError(f"duplicate {protocol.RES_BINARY_BEGIN}")
                        assembler = _ScreenshotAssembler(reply, request_id)
                        continue
                    if reply_kind == protocol.RES_BINARY_END:
                        if assembler is None:
                            raise ProtocolError(
                                f"{protocol.RES_BINARY_END} without {protocol.RES_BINARY_BEGIN}"
                            )
                        return assembler.finish(reply)
                    raise ProtocolError(f"unexpected reply for {kind}: {reply_kind!r}")
                if reply_kind == protocol.RES_DATA:
                    return reply
                raise ProtocolError(f"unexpected reply for {kind}: {reply_kind!r}")
        finally:
            transport.release(request_id)

    def _send(self, transport: Any, message: dict[str, Any]) -> None:
        try:
            transport.send(message)
        except (TransportError, WireError) as exc:
            if self._closed or self.client._closed:
                raise SessionGone("X11 session is closed") from exc
            self._drop_transport(transport)
            raise

    def _drop_transport(self, transport: Any) -> None:
        if self.client.is_local:
            self.client._close_instance_transport(self.code, transport)
        else:
            self.client._on_transport_failure()

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> X11Session:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"X11Session(code={self.display!r})"


class _ScreenshotAssembler:
    def __init__(self, begin: dict[str, Any], request_id: str) -> None:
        total = begin.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise ProtocolError("screenshot BEGIN has invalid total")
        meta = begin.get("meta")
        if not isinstance(meta, dict):
            raise ProtocolError("screenshot BEGIN has invalid metadata")
        self.request_id = request_id
        self.total = total
        self.meta = meta
        self.parts: list[bytes] = []
        self.received = 0
        self.next_seq = 0

    def add(self, meta: dict[str, Any], data: bytes) -> None:
        if meta.get("type") != protocol.RES_BINARY_CHUNK:
            raise ProtocolError(f"unexpected binary screenshot frame: {meta.get('type')!r}")
        if str(meta.get("request_id") or "") != self.request_id:
            raise ProtocolError("screenshot chunk request_id mismatch")
        seq = meta.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise ProtocolError("screenshot chunk has invalid seq")
        if seq != self.next_seq:
            raise ProtocolError(
                f"screenshot chunk out of order: expected {self.next_seq}, got {seq}"
            )
        if not isinstance(data, bytes):
            raise ProtocolError("screenshot chunk data must be bytes")
        if self.received + len(data) > self.total:
            raise ProtocolError("screenshot chunks exceed declared total")
        self.parts.append(data)
        self.received += len(data)
        self.next_seq += 1

    def finish(self, end: dict[str, Any]) -> Screenshot:
        if str(end.get("request_id") or "") != self.request_id:
            raise ProtocolError("screenshot END request_id mismatch")
        if end.get("status", protocol.STATUS_OK) != protocol.STATUS_OK:
            raise ProtocolError(f"screenshot END status is {end.get('status')!r}")
        size = end.get("bytes")
        if isinstance(size, bool) or not isinstance(size, int):
            raise ProtocolError("screenshot END has invalid byte count")
        if size != self.total or self.received != self.total:
            raise ProtocolError(
                f"screenshot byte count mismatch: declared {self.total}, received {self.received}"
            )
        digest = end.get("sha256")
        if not isinstance(digest, str):
            raise ProtocolError("screenshot END has invalid sha256")
        png = b"".join(self.parts)
        actual = hashlib.sha256(png).hexdigest()
        if digest.lower() != actual:
            raise ProtocolError(f"screenshot sha256 mismatch: expected {digest}, got {actual}")
        return Screenshot.from_png_meta(png, self.meta)
