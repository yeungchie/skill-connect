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
_MODIFIER_ALIASES = {
    "ctrl": "Control_L",
    "control": "Control_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "meta": "Meta_L",
    "super": "Super_L",
}
_MODIFIER_NAMES = frozenset(
    {
        "Shift_L",
        "Shift_R",
        "Control_L",
        "Control_R",
        "Alt_L",
        "Alt_R",
        "Meta_L",
        "Meta_R",
        "Super_L",
        "Super_R",
        "Hyper_L",
        "Hyper_R",
    }
)
_TEXT_CONTROLS = {"\n": "Return", "\t": "Tab", "\b": "BackSpace"}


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


def _validate_duration(value: Any, name: str, *, allow_zero: bool) -> float:
    requirement = "non-negative" if allow_zero else "positive"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a {requirement} finite number")
    number = float(value)
    if not math.isfinite(number) or (number < 0 if allow_zero else number <= 0):
        raise ValueError(f"{name} must be a {requirement} finite number")
    return number


def _validate_point(value: Any, name: str) -> tuple[int, int]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise TypeError(f"{name} must be an (x, y) pair")
    x, y = value
    if (
        isinstance(x, bool)
        or not isinstance(x, int)
        or isinstance(y, bool)
        or not isinstance(y, int)
    ):
        raise TypeError(f"{name} coordinates must be integers")
    if x < 0 or y < 0:
        raise ValueError(f"{name} coordinates must be non-negative")
    return x, y


def _normalize_modifiers(modifiers: Any) -> tuple[str, ...]:
    if isinstance(modifiers, str):
        items: list[Any] = [modifiers]
    elif isinstance(modifiers, (list, tuple)):
        items = list(modifiers)
    else:
        raise TypeError("modifiers must be a string or sequence of strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise TypeError("modifier names must be strings")
        if not item:
            raise ValueError("modifier names must not be empty")
        canonical = _MODIFIER_ALIASES.get(item.casefold(), item)
        if canonical not in _MODIFIER_NAMES:
            raise ValueError(f"{item!r} is not a supported modifier keysym")
        key = canonical.casefold()
        if key not in seen:
            seen.add(key)
            result.append(canonical)
    return tuple(result)


def _window_filter(
    predicate: Any,
    title: Any,
    wm_class: Any,
) -> Any:
    if predicate is not None and not callable(predicate):
        raise TypeError("predicate must be callable")
    if title is not None:
        if not isinstance(title, str):
            raise TypeError("title must be a string")
        if not title:
            raise ValueError("title must not be empty")
    if wm_class is not None:
        if not isinstance(wm_class, str):
            raise TypeError("wm_class must be a string")
        if not wm_class:
            raise ValueError("wm_class must not be empty")
    if predicate is None and title is None and wm_class is None:
        raise ValueError("wait_window needs title, wm_class, or predicate")

    def matches(window: WindowInfo) -> bool:
        if title is not None and title not in (window.title or ""):
            return False
        if wm_class is not None and wm_class not in window.wm_class:
            return False
        if predicate is not None:
            return bool(predicate(window))
        return True

    return matches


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
        """Poll diagnose() until a viewable modal window appears; None on timeout."""

        total = _validate_timeout(timeout)
        deadline = time.monotonic() + total
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            diagnosis = self.diagnose(timeout=min(3.0, remaining))
            modal_windows = [
                window for window in diagnosis.windows if window.modal and window.viewable
            ]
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

    def wait_until(
        self,
        predicate: Any,
        *,
        timeout: float = 8.0,
        interval: float = 0.05,
    ) -> Diagnosis | None:
        """Poll diagnose() until predicate(diagnosis) is truthy; None on timeout."""

        if not callable(predicate):
            raise TypeError("predicate must be callable")
        total = _validate_timeout(timeout)
        step = _validate_duration(interval, "interval", allow_zero=False)
        deadline = time.monotonic() + total
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            diagnosis = self.diagnose(timeout=min(3.0, remaining))
            if predicate(diagnosis):
                return diagnosis
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(step, remaining))

    def wait_window(
        self,
        predicate: Any = None,
        *,
        title: str | None = None,
        wm_class: str | None = None,
        timeout: float = 8.0,
        interval: float = 0.05,
    ) -> WindowInfo | None:
        """Poll diagnose() until a matching viewable owned window appears; None on timeout."""

        matches = _window_filter(predicate, title, wm_class)
        total = _validate_timeout(timeout)
        step = _validate_duration(interval, "interval", allow_zero=False)
        deadline = time.monotonic() + total
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            diagnosis = self.diagnose(timeout=min(3.0, remaining))
            found = [window for window in diagnosis.windows if window.viewable and matches(window)]
            if found:
                active = next((window for window in found if window.active or window.focused), None)
                return active or found[0]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(step, remaining))

    def wait_window_closed(
        self,
        target: WindowInfo | int | None = None,
        *,
        title: str | None = None,
        wm_class: str | None = None,
        predicate: Any = None,
        timeout: float = 8.0,
        interval: float = 0.05,
    ) -> bool:
        """Poll diagnose() until the target/matching window is gone; False on timeout.

        A window is considered gone when diagnosis succeeds and no matching window is
        viewable. Diagnostic failures (``x11_state != "ok"``) are not treated as closed.
        """

        target_id: int | None = None
        if target is not None:
            if title is not None or wm_class is not None or predicate is not None:
                raise ValueError("pass either target or filter criteria, not both")
            if isinstance(target, WindowInfo):
                target_id = target.window_id
            elif isinstance(target, int) and not isinstance(target, bool):
                target_id = target
            else:
                raise TypeError("target must be a WindowInfo or integer window_id")
            if target_id <= 0:
                raise ValueError("window_id must be positive")
            matches = None
        else:
            matches = _window_filter(predicate, title, wm_class)
        total = _validate_timeout(timeout)
        step = _validate_duration(interval, "interval", allow_zero=False)
        deadline = time.monotonic() + total
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            diagnosis = self.diagnose(timeout=min(3.0, remaining))
            if diagnosis.x11_state == "ok":
                if target_id is not None:
                    alive = any(
                        window.viewable
                        and (window.window_id == target_id or window.frame_window_id == target_id)
                        for window in diagnosis.windows
                    )
                    if not alive:
                        return True
                else:
                    assert matches is not None
                    if not any(window.viewable and matches(window) for window in diagnosis.windows):
                        return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(step, remaining))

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
        clicks: int = 1,
        interval: float = 0.1,
        modifiers: Any = (),
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Inject one or more left/middle/right clicks at root coordinates.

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
        if isinstance(clicks, bool) or not isinstance(clicks, int):
            raise TypeError("clicks must be a positive integer")
        if clicks < 1:
            raise ValueError("clicks must be a positive integer")
        gap = _validate_duration(interval, "interval", allow_zero=True)
        modifier_names = _normalize_modifiers(modifiers)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_CLICK,
            timeout=value,
            extra={
                "window_id": window_id,
                "x": x,
                "y": y,
                "button": button,
                "clicks": clicks,
                "interval": gap,
                "modifiers": list(modifier_names),
                "expect_fingerprint": fingerprint,
            },
        )

    def key(
        self,
        target: WindowInfo | int,
        key: str,
        *,
        modifiers: Any = (),
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Inject one X11 keysym press/release (with optional modifiers) to a window.

        ``target`` may be a ``WindowInfo`` snapshot (uses its window ID and
        fingerprint) or an integer window ID requiring ``expect_fingerprint``.
        """

        window_id, fingerprint = _resolve_action_target(target, expect_fingerprint)
        if not isinstance(key, str):
            raise TypeError("key must be a string")
        if not key:
            raise ValueError("key must not be empty")
        modifier_names = _normalize_modifiers(modifiers)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_KEY,
            timeout=value,
            extra={
                "window_id": window_id,
                "key": key,
                "modifiers": list(modifier_names),
                "expect_fingerprint": fingerprint,
            },
        )

    def key_active(
        self,
        key: str,
        *,
        modifiers: Any = (),
        timeout: float = 5.0,
    ) -> None:
        """Inject one keysym to the currently focused window owned by this CIW."""

        if not isinstance(key, str):
            raise TypeError("key must be a string")
        if not key:
            raise ValueError("key must not be empty")
        modifier_names = _normalize_modifiers(modifiers)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_KEY,
            timeout=value,
            extra={
                "key": key,
                "modifiers": list(modifier_names),
            },
        )

    def type_text(
        self,
        text: str,
        *,
        interval: float = 0.01,
        timeout: float = 10.0,
    ) -> None:
        """Type printable ASCII text into the currently focused window of this CIW."""

        if not isinstance(text, str):
            raise TypeError("text must be a string")
        for char in text:
            if char in _TEXT_CONTROLS:
                continue
            if " " <= char <= "~":
                continue
            raise ValueError(
                f"unsupported character {char!r}; "
                "only printable ASCII and \\n/\\t/\\b are supported"
            )
        gap = _validate_duration(interval, "interval", allow_zero=True)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_TYPE_TEXT,
            timeout=value,
            extra={"text": text, "interval": gap},
        )

    def scroll(
        self,
        target: WindowInfo | int,
        x: int,
        y: int,
        *,
        direction: str = "down",
        amount: int = 3,
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Send mouse-wheel button events at root coordinates within the target window."""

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
        if not isinstance(direction, str):
            raise TypeError("direction must be a string")
        if direction not in {"up", "down", "left", "right"}:
            raise ValueError("direction must be 'up', 'down', 'left', or 'right'")
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise TypeError("amount must be a positive integer")
        if amount < 1:
            raise ValueError("amount must be a positive integer")
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_SCROLL,
            timeout=value,
            extra={
                "window_id": window_id,
                "x": x,
                "y": y,
                "direction": direction,
                "amount": amount,
                "expect_fingerprint": fingerprint,
            },
        )

    def drag(
        self,
        target: WindowInfo | int,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        button: str = "left",
        steps: int = 12,
        duration: float = 0.25,
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Press, move in steps, and release the mouse from start to end."""

        window_id, fingerprint = _resolve_action_target(target, expect_fingerprint)
        start_x, start_y = _validate_point(start, "start")
        end_x, end_y = _validate_point(end, "end")
        if not isinstance(button, str):
            raise TypeError("button must be a string")
        if button not in {"left", "middle", "right"}:
            raise ValueError("button must be 'left', 'middle', or 'right'")
        if isinstance(steps, bool) or not isinstance(steps, int):
            raise TypeError("steps must be a positive integer")
        if steps < 1:
            raise ValueError("steps must be a positive integer")
        move_duration = _validate_duration(duration, "duration", allow_zero=True)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_DRAG,
            timeout=value,
            extra={
                "window_id": window_id,
                "start": [start_x, start_y],
                "end": [end_x, end_y],
                "button": button,
                "steps": steps,
                "duration": move_duration,
                "expect_fingerprint": fingerprint,
            },
        )

    def hover(
        self,
        target: WindowInfo | int,
        x: int,
        y: int,
        *,
        duration: float = 0.2,
        expect_fingerprint: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Move the pointer to root coordinates and leave it there for duration."""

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
        settle = _validate_duration(duration, "duration", allow_zero=True)
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_HOVER,
            timeout=value,
            extra={
                "window_id": window_id,
                "x": x,
                "y": y,
                "duration": settle,
                "expect_fingerprint": fingerprint,
            },
        )

    def activate_window(
        self,
        target: WindowInfo | int,
        *,
        timeout: float = 5.0,
    ) -> None:
        """Ask an EWMH window manager to activate the target window."""

        if isinstance(target, WindowInfo):
            window_id = target.window_id
        elif isinstance(target, int) and not isinstance(target, bool):
            window_id = target
        else:
            raise TypeError("target must be a WindowInfo or integer window_id")
        if isinstance(window_id, bool) or not isinstance(window_id, int):
            raise TypeError("window_id must be an integer")
        if window_id <= 0:
            raise ValueError("window_id must be positive")
        value = _validate_timeout(timeout)
        self._sideband_request(
            protocol.X11_ACTIVATE_WINDOW,
            timeout=value,
            extra={"window_id": window_id},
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
