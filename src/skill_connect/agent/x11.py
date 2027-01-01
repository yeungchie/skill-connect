"""Agent-side X11 sideband service.

This module owns the bounded worker queues that serve read-only diagnostics
and screenshots without touching the CIW request queue.  The Xlib dependency
is optional and connected lazily inside each worker thread.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import queue
import struct
import threading
import time
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .. import protocol
from .._internal import jsoncodec
from ..errors import (
    ScreenshotTooLarge,
    X11ActionFailed,
    X11CaptureFailed,
    X11Disabled,
    X11Error,
    X11FingerprintMismatch,
    X11InvalidPoint,
    X11NotActive,
    X11OwnershipMismatch,
    X11TargetGone,
    X11Unavailable,
)

X11_QUEUE_SIZE = 8
_RESOURCE_BASE_MASK = ~0x1FFFFF
_ACTION_KINDS = frozenset(
    {
        protocol.X11_CLICK,
        protocol.X11_KEY,
        protocol.X11_CLOSE_WINDOW,
        protocol.X11_TYPE_TEXT,
        protocol.X11_SCROLL,
        protocol.X11_DRAG,
        protocol.X11_HOVER,
        protocol.X11_ACTIVATE_WINDOW,
    }
)
_MOUSE_BUTTON_DETAILS = {"left": 1, "middle": 2, "right": 3}
_MOUSE_BUTTONS = frozenset(_MOUSE_BUTTON_DETAILS)
_WHEEL_DIRECTIONS = {"up": 4, "down": 5, "left": 6, "right": 7}
_TEXT_CONTROLS = {"\n": "Return", "\t": "Tab", "\b": "BackSpace"}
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


class _ActionProtocolError(ValueError):
    pass


def _parse_int(message: Mapping[str, Any], name: str, *, default: Any, minimum: int) -> int:
    value = message.get(name, default)
    if value is None or value is _MISSING:
        raise _ActionProtocolError(f"{name} is required")
    if isinstance(value, bool) or not isinstance(value, int):
        raise _ActionProtocolError(f"{name} must be an integer")
    if value < minimum:
        raise _ActionProtocolError(f"{name} must be >= {minimum}")
    return value


def _parse_number(
    message: Mapping[str, Any],
    name: str,
    *,
    default: Any,
    allow_zero: bool,
) -> float:
    value = message.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _ActionProtocolError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or (number < 0 if allow_zero else number <= 0):
        raise _ActionProtocolError(
            f"{name} must be {'non-negative' if allow_zero else 'positive'} and finite"
        )
    return number


def _parse_point(message: Mapping[str, Any], name: str) -> tuple[int, int]:
    raw = message.get(name)
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise _ActionProtocolError(f"{name} must be an [x, y] pair")
    x, y = raw
    if (
        isinstance(x, bool)
        or not isinstance(x, int)
        or isinstance(y, bool)
        or not isinstance(y, int)
    ):
        raise _ActionProtocolError(f"{name} coordinates must be integers")
    if x < 0 or y < 0:
        raise _ActionProtocolError(f"{name} coordinates must be non-negative")
    return x, y


def _parse_modifiers(message: Mapping[str, Any]) -> tuple[str, ...]:
    raw = message.get("modifiers")
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise _ActionProtocolError("modifiers must be a list of keysym names")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item:
            raise _ActionProtocolError("modifiers must contain non-empty keysym names")
        canonical = _MODIFIER_ALIASES.get(item.casefold(), item)
        if canonical not in _MODIFIER_NAMES:
            raise _ActionProtocolError(f"{item!r} is not a supported modifier keysym")
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return tuple(result)


_MISSING = object()


def _parse_action_fields(kind: str, message: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {"kind": kind}
    if kind in {protocol.X11_CLOSE_WINDOW, protocol.X11_ACTIVATE_WINDOW}:
        return fields
    if kind == protocol.X11_CLICK:
        fields["x"] = _parse_int(message, "x", default=_MISSING, minimum=0)
        fields["y"] = _parse_int(message, "y", default=_MISSING, minimum=0)
        button = message.get("button", "left")
        if not isinstance(button, str) or button not in _MOUSE_BUTTONS:
            raise _ActionProtocolError("button must be 'left', 'middle', or 'right'")
        fields["button"] = button
        fields["clicks"] = _parse_int(message, "clicks", default=1, minimum=1)
        fields["interval"] = _parse_number(message, "interval", default=0.1, allow_zero=True)
        fields["modifiers"] = _parse_modifiers(message)
        return fields
    if kind == protocol.X11_KEY:
        key = message.get("key")
        if not isinstance(key, str) or not key:
            raise _ActionProtocolError("key must be a non-empty string")
        fields["key"] = key
        fields["modifiers"] = _parse_modifiers(message)
        return fields
    if kind == protocol.X11_TYPE_TEXT:
        text = message.get("text")
        if not isinstance(text, str):
            raise _ActionProtocolError("text must be a string")
        for char in text:
            if char in _TEXT_CONTROLS or " " <= char <= "~":
                continue
            raise _ActionProtocolError(
                f"unsupported character {char!r}; "
                "only printable ASCII and \\n/\\t/\\b are supported"
            )
        fields["text"] = text
        fields["interval"] = _parse_number(message, "interval", default=0.01, allow_zero=True)
        return fields
    if kind == protocol.X11_SCROLL:
        fields["x"] = _parse_int(message, "x", default=_MISSING, minimum=0)
        fields["y"] = _parse_int(message, "y", default=_MISSING, minimum=0)
        direction = message.get("direction", "down")
        if not isinstance(direction, str) or direction not in _WHEEL_DIRECTIONS:
            raise _ActionProtocolError("direction must be 'up', 'down', 'left', or 'right'")
        fields["direction"] = direction
        fields["amount"] = _parse_int(message, "amount", default=3, minimum=1)
        return fields
    if kind == protocol.X11_DRAG:
        fields["start"] = _parse_point(message, "start")
        fields["end"] = _parse_point(message, "end")
        button = message.get("button", "left")
        if not isinstance(button, str) or button not in _MOUSE_BUTTONS:
            raise _ActionProtocolError("button must be 'left', 'middle', or 'right'")
        fields["button"] = button
        fields["steps"] = _parse_int(message, "steps", default=12, minimum=1)
        fields["duration"] = _parse_number(message, "duration", default=0.25, allow_zero=True)
        return fields
    if kind == protocol.X11_HOVER:
        fields["x"] = _parse_int(message, "x", default=_MISSING, minimum=0)
        fields["y"] = _parse_int(message, "y", default=_MISSING, minimum=0)
        fields["duration"] = _parse_number(message, "duration", default=0.2, allow_zero=True)
        return fields
    raise _ActionProtocolError(f"unsupported X11 action: {kind}")


def _check_point_in_window(
    snapshot: X11Snapshot,
    window: RawWindow,
    x: int,
    y: int,
) -> None:
    rect = window.frame_rect or window.client_rect
    if rect is None:
        raise X11TargetGone("target window has no rectangle")
    rx, ry, rw, rh = rect
    if not (rx <= x < rx + rw and ry <= y < ry + rh):
        raise X11InvalidPoint(f"point ({x}, {y}) is outside window {window.window_id} bounds")
    if not (0 <= x < snapshot.screen_width and 0 <= y < snapshot.screen_height):
        raise X11InvalidPoint(f"point ({x}, {y}) is outside the screen")


def _planned_action_seconds(kind: str, fields: Mapping[str, Any]) -> float:
    if kind == protocol.X11_CLICK:
        return max(0, fields["clicks"] - 1) * fields["interval"]
    if kind == protocol.X11_TYPE_TEXT:
        return max(0, len(fields["text"]) - 1) * fields["interval"]
    if kind in {protocol.X11_DRAG, protocol.X11_HOVER}:
        return float(fields["duration"])
    return 0.0


@dataclass(frozen=True)
class X11Config:
    screenshot_enabled: bool = True
    screen_scope_enabled: bool = True
    actions_enabled: bool = False
    max_pixels: int = 16_777_216
    max_bytes: int = 33_554_432

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> X11Config:
        values = mapping or {}

        def read_bool(name: str, default: bool) -> bool:
            value = values.get(name)
            return value if isinstance(value, bool) else default

        def read_positive_int(name: str, default: int) -> int:
            value = values.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return default
            return value

        default = cls()
        return cls(
            screenshot_enabled=read_bool("x11_screenshot", default.screenshot_enabled),
            screen_scope_enabled=read_bool("x11_screen_scope", default.screen_scope_enabled),
            actions_enabled=read_bool("x11_actions", default.actions_enabled),
            max_pixels=read_positive_int("x11_max_pixels", default.max_pixels),
            max_bytes=read_positive_int("x11_max_bytes", default.max_bytes),
        )


@dataclass(frozen=True)
class RawWindow:
    """Top-level client window facts read from the X server."""

    window_id: int
    frame_window_id: int | None
    title: str
    wm_class: tuple[str, ...]
    pid: int | None
    client_rect: tuple[int, int, int, int] | None
    frame_rect: tuple[int, int, int, int] | None
    window_types: tuple[str, ...]
    states: tuple[str, ...]
    transient_for: int | None
    resource_base: int | None
    viewable: bool
    protocols: tuple[str, ...] = ()


@dataclass(frozen=True)
class X11Snapshot:
    screen_width: int
    screen_height: int
    windows: tuple[RawWindow, ...]
    active_window_id: int | None = None
    focused_window_id: int | None = None


@dataclass(frozen=True)
class X11Image:
    width: int
    height: int
    rgb: bytes


@dataclass(frozen=True)
class CursorImage:
    x: int
    y: int
    xhot: int
    yhot: int
    width: int
    height: int
    argb: bytes


def resource_base(window_id: int) -> int:
    """Return the X client resource prefix for a window id."""

    return int(window_id) & _RESOURCE_BASE_MASK


def _is_helper_window(window: RawWindow) -> bool:
    if not window.viewable or window.client_rect is None:
        return True
    _, _, width, height = window.client_rect
    return width <= 0 or height <= 0 or (width == 1 and height == 1)


def owned_windows(
    snapshot: X11Snapshot,
    ciw_pid: int,
) -> list[RawWindow]:
    """Filter top-level windows belonging to the CIW process."""

    bases: set[int] = set()
    for window in snapshot.windows:
        if window.pid == ciw_pid:
            base = window.resource_base
            if base is None:
                base = resource_base(window.window_id)
            bases.add(base)
    result: list[RawWindow] = []
    for window in snapshot.windows:
        if _is_helper_window(window):
            continue
        if window.pid is not None:
            owned = window.pid == ciw_pid
        else:
            base = window.resource_base
            if base is None:
                base = resource_base(window.window_id)
            owned = base in bases
        if owned:
            result.append(window)
    return result


def window_fingerprint(window: RawWindow) -> str:
    payload = {
        "window_id": window.window_id,
        "frame_window_id": window.frame_window_id,
        "title": window.title,
        "wm_class": list(window.wm_class),
        "pid": window.pid,
        "client_rect": list(window.client_rect) if window.client_rect is not None else None,
        "frame_rect": list(window.frame_rect) if window.frame_rect is not None else None,
        "window_types": list(window.window_types),
        "states": list(window.states),
        "transient_for": window.transient_for,
        "resource_base": window.resource_base,
        "viewable": window.viewable,
        "protocols": list(window.protocols),
    }
    encoded = jsoncodec.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _window_mapping(
    window: RawWindow,
    *,
    active_window_id: int | None,
    focused_window_id: int | None,
) -> dict[str, Any]:
    modal = "MODAL" in window.states
    return {
        "window_id": window.window_id,
        "frame_window_id": window.frame_window_id,
        "title": window.title,
        "wm_class": list(window.wm_class),
        "pid": window.pid,
        "client_rect": list(window.client_rect) if window.client_rect is not None else None,
        "frame_rect": list(window.frame_rect) if window.frame_rect is not None else None,
        "window_types": list(window.window_types),
        "states": list(window.states),
        "transient_for": window.transient_for,
        "resource_base": window.resource_base,
        "viewable": window.viewable,
        "active": active_window_id in {window.window_id, window.frame_window_id},
        "focused": focused_window_id in {window.window_id, window.frame_window_id},
        "modal": modal,
        "fingerprint": window_fingerprint(window),
        "protocols": list(window.protocols),
    }


def _clip_rect(
    x: int,
    y: int,
    width: int,
    height: int,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int, int, int] | None:
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(screen_width, x + width)
    y1 = min(screen_height, y + height)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def _expand_rect(
    rect: tuple[int, int, int, int],
    margin: int,
) -> tuple[int, int, int, int]:
    x, y, width, height = rect
    return (x - margin, y - margin, width + 2 * margin, height + 2 * margin)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def encode_png(rgb: bytes, width: int, height: int) -> bytes:
    if len(rgb) != width * height * 3:
        raise ValueError("RGB buffer does not match image dimensions")
    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgb[y * stride : (y + 1) * stride])
    compressed = zlib.compress(bytes(raw), 6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def composite_cursor(
    rgb: bytearray,
    width: int,
    height: int,
    capture_rect: tuple[int, int, int, int],
    cursor: CursorImage,
) -> tuple[int, int, int, int] | None:
    """Alpha-composite a premultiplied ARGB cursor into RGB.

    ``CursorImage.argb`` stores four bytes per pixel in A, R, G, B order with
    the color channels premultiplied by alpha.
    """

    capture_x, capture_y, _, _ = capture_rect
    if not (
        capture_x <= cursor.x < capture_x + width and capture_y <= cursor.y < capture_y + height
    ):
        return None
    if cursor.width <= 0 or cursor.height <= 0:
        return None
    if len(cursor.argb) != cursor.width * cursor.height * 4:
        return None
    origin_x = cursor.x - cursor.xhot
    origin_y = cursor.y - cursor.yhot
    for py in range(cursor.height):
        dest_y = origin_y + py
        if dest_y < capture_y or dest_y >= capture_y + height:
            continue
        for px in range(cursor.width):
            dest_x = origin_x + px
            if dest_x < capture_x or dest_x >= capture_x + width:
                continue
            source = (py * cursor.width + px) * 4
            alpha = cursor.argb[source]
            if alpha == 0:
                continue
            red = cursor.argb[source + 1]
            green = cursor.argb[source + 2]
            blue = cursor.argb[source + 3]
            target = ((dest_y - capture_y) * width + (dest_x - capture_x)) * 3
            inverse = 255 - alpha
            rgb[target] = min(255, red + (rgb[target] * inverse + 127) // 255)
            rgb[target + 1] = min(255, green + (rgb[target + 1] * inverse + 127) // 255)
            rgb[target + 2] = min(255, blue + (rgb[target + 2] * inverse + 127) // 255)
    return (cursor.x, cursor.y)


@dataclass(frozen=True)
class ScreenshotResult:
    png: bytes
    meta: dict[str, Any]


def capture_screenshot(
    backend: Any,
    *,
    ciw_pid: int,
    scope: str,
    window_id: int | None,
    margin: int,
    include_cursor: bool,
    max_pixels: int,
    max_bytes: int,
) -> ScreenshotResult:
    snapshot = backend.snapshot()
    screen_rect = (0, 0, snapshot.screen_width, snapshot.screen_height)
    own = owned_windows(snapshot, ciw_pid)
    selected: RawWindow | None = None
    client_rect: tuple[int, int, int, int] | None = None
    frame_rect: tuple[int, int, int, int] | None = None
    selected_window_id: int | None = None
    selected_frame_id: int | None = None
    selected_fingerprint: str | None = None

    if scope == "screen":
        if not snapshot.screen_width or not snapshot.screen_height:
            raise X11CaptureFailed("X11 screen has invalid dimensions")
        capture = screen_rect
    else:
        if window_id is not None:
            found = None
            for window in snapshot.windows:
                if window.window_id == window_id or window.frame_window_id == window_id:
                    found = window
                    break
            if found is None or not found.viewable:
                raise X11TargetGone(f"window {window_id} is not a viewable target")
            if found.window_id not in {window.window_id for window in own}:
                raise X11OwnershipMismatch(f"window {window_id} does not belong to this CIW")
            selected = found
        else:
            if not own:
                raise X11TargetGone("no viewable window belongs to this CIW")
            active = {
                snapshot.active_window_id,
                snapshot.focused_window_id,
            }
            selected = next(
                (
                    window
                    for window in own
                    if window.window_id in active or window.frame_window_id in active
                ),
                None,
            )
            if selected is None:
                selected = max(
                    own,
                    key=lambda window: (
                        "NORMAL" in window.window_types,
                        (window.client_rect[2] * window.client_rect[3])
                        if window.client_rect is not None
                        else 0,
                    ),
                )
        assert selected is not None
        client_rect = selected.client_rect
        frame_rect = selected.frame_rect or selected.client_rect
        selected_window_id = selected.window_id
        selected_frame_id = selected.frame_window_id
        selected_fingerprint = window_fingerprint(selected)
        if scope == "content":
            if client_rect is None:
                raise X11TargetGone("target window has no client rectangle")
            base = client_rect
        else:
            if frame_rect is None:
                raise X11TargetGone("target window has no frame rectangle")
            base = frame_rect
        expanded = _expand_rect(base, margin)
        clipped = _clip_rect(*expanded, snapshot.screen_width, snapshot.screen_height)
        if clipped is None:
            raise X11CaptureFailed("capture rectangle is outside the screen")
        capture = clipped

    capture_x, capture_y, width, height = capture
    if width * height > max_pixels:
        raise ScreenshotTooLarge(
            f"screenshot area {width}x{height} exceeds limit {max_pixels} pixels"
        )
    image = backend.get_image(capture_x, capture_y, width, height)
    if image.width != width or image.height != height or len(image.rgb) != width * height * 3:
        raise X11CaptureFailed("X11 backend returned an unexpected image size")
    rgb = bytearray(image.rgb)
    captured_at = time.time()
    cursor_position: tuple[int, int] | None = None
    if include_cursor:
        try:
            cursor = backend.cursor()
        except Exception:  # noqa: BLE001 - missing XFIXES must not fail capture
            cursor = None
        if cursor is not None:
            cursor_position = composite_cursor(rgb, width, height, capture, cursor)
    png = encode_png(bytes(rgb), width, height)
    if len(png) > max_bytes:
        raise ScreenshotTooLarge(f"encoded screenshot exceeds limit {max_bytes} bytes")
    meta = {
        "width": width,
        "height": height,
        "captured_at": captured_at,
        "scope": scope,
        "include_cursor": bool(include_cursor),
        "window_id": selected_window_id,
        "frame_window_id": selected_frame_id,
        "capture_rect": list(capture),
        "client_rect": list(client_rect) if client_rect is not None else None,
        "frame_rect": list(frame_rect) if frame_rect is not None else None,
        "cursor_position": list(cursor_position) if cursor_position is not None else None,
        "window_fingerprint": selected_fingerprint,
    }
    return ScreenshotResult(png=png, meta=meta)


@dataclass(frozen=True)
class _Task:
    session: Any
    request_id: str
    kind: str
    message: dict[str, Any]
    deadline: float


def _error_frame(
    request_id: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
) -> dict[str, Any]:
    return {
        "type": protocol.ERROR,
        "request_id": request_id,
        "status": protocol.STATUS_ERROR,
        "error": {
            "code": code,
            "message": message,
            "repr": message,
            "retryable": retryable,
        },
        "executed": False,
    }


class X11Service:
    def __init__(
        self,
        ciw_pid: int,
        *,
        config: X11Config | None = None,
        backend_factory: Callable[[], Any] | None = None,
        is_ciw_alive: Callable[[], bool] | None = None,
        queue_facts: Callable[[], tuple[int, str | None]] | None = None,
    ) -> None:
        self.ciw_pid = int(ciw_pid)
        self.config = config or X11Config()
        self._backend_factory = backend_factory or XlibBackend
        self._is_ciw_alive = is_ciw_alive or (lambda: True)
        self._queue_facts = queue_facts or (lambda: (0, None))
        self._stopping = threading.Event()
        self._diagnose_queue: queue.Queue[_Task | None] = queue.Queue(maxsize=X11_QUEUE_SIZE)
        self._screenshot_queue: queue.Queue[_Task | None] = queue.Queue(maxsize=X11_QUEUE_SIZE)
        self._action_queue: queue.Queue[_Task | None] = queue.Queue(maxsize=X11_QUEUE_SIZE)
        self._diagnose_backend: Any | None = None
        self._screenshot_backend: Any | None = None
        self._action_backend: Any | None = None
        self._threads = [
            threading.Thread(
                target=self._worker_loop,
                args=("diagnose", self._diagnose_queue),
                name="x11-diagnose",
                daemon=True,
            ),
            threading.Thread(
                target=self._worker_loop,
                args=("screenshot", self._screenshot_queue),
                name="x11-screenshot",
                daemon=True,
            ),
            threading.Thread(
                target=self._worker_loop,
                args=("action", self._action_queue),
                name="x11-action",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()

    def submit(
        self,
        session: Any,
        message: dict[str, Any],
        *,
        request_id: str,
        timeout: float,
    ) -> None:
        kind = str(message.get("type") or "")
        if kind == protocol.X11_DIAGNOSE:
            target = self._diagnose_queue
        elif kind == protocol.X11_SCREENSHOT:
            target = self._screenshot_queue
        elif kind == protocol.X11_KEYMAP or kind in _ACTION_KINDS:
            target = self._action_queue
        else:
            session.send(
                _error_frame(request_id, "PROTOCOL_ERROR", f"unsupported X11 kind: {kind}"),
                timeout=1.0,
                close_on_timeout=False,
            )
            return
        task = _Task(
            session=session,
            request_id=request_id,
            kind=kind,
            message=dict(message),
            deadline=time.monotonic() + float(timeout),
        )
        try:
            target.put_nowait(task)
        except queue.Full:
            session.send(
                _error_frame(
                    request_id,
                    "X11_BUSY",
                    f"{kind} queue is full",
                    retryable=True,
                ),
                timeout=1.0,
                close_on_timeout=False,
            )

    def close(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        for target in (self._diagnose_queue, self._screenshot_queue, self._action_queue):
            with contextlib.suppress(queue.Full):
                target.put_nowait(None)
        for thread in self._threads:
            thread.join(timeout=1.0)
        for attr in ("_diagnose_backend", "_screenshot_backend", "_action_backend"):
            backend = getattr(self, attr)
            setattr(self, attr, None)
            if backend is not None:
                with contextlib.suppress(Exception):
                    backend.close()

    def _worker_loop(self, kind: str, tasks: queue.Queue[_Task | None]) -> None:
        while not self._stopping.is_set():
            try:
                task = tasks.get(timeout=0.2)
            except queue.Empty:
                continue
            if task is None:
                break
            if task.session.closed.is_set():
                continue
            try:
                if task.kind == protocol.X11_DIAGNOSE:
                    self._run_diagnose(task)
                elif task.kind == protocol.X11_KEYMAP:
                    self._run_keymap(task)
                elif task.kind == protocol.X11_SCREENSHOT:
                    self._run_screenshot(task)
                else:
                    self._run_action(task)
            except Exception:  # pragma: no cover - worker must survive task failures
                if not task.session.closed.is_set():
                    code = (
                        "X11_ACTION_FAILED"
                        if task.kind in _ACTION_KINDS
                        else (
                            "X11_UNAVAILABLE"
                            if task.kind == protocol.X11_KEYMAP
                            else "X11_CAPTURE_FAILED"
                        )
                    )
                    with contextlib.suppress(Exception):
                        task.session.send(
                            _error_frame(
                                task.request_id,
                                code,
                                "internal X11 worker failure",
                            )
                        )

    def _display_name(self) -> str | None:
        value = os.environ.get("DISPLAY")
        return value or None

    def _ensure_backend(self, attr: str) -> Any:
        backend = getattr(self, attr)
        if backend is not None:
            return backend
        if self._display_name() is None:
            raise X11Unavailable("DISPLAY is not set")
        backend = self._backend_factory()
        setattr(self, attr, backend)
        return backend

    def _reset_backend(self, attr: str) -> None:
        backend = getattr(self, attr)
        setattr(self, attr, None)
        if backend is not None:
            with contextlib.suppress(Exception):
                backend.close()

    def _run_diagnose(self, task: _Task) -> None:
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id, "X11_TIMEOUT", "X11 diagnosis timed out", retryable=True
                ),
            )
            return
        queue_depth, running_request = self._queue_facts()
        ciw_alive = bool(self._is_ciw_alive())
        display = self._display_name()
        x11_state = "ok"
        x11_error: str | None = None
        windows: list[dict[str, Any]] = []
        active_id: int | None = None
        focused_id: int | None = None
        snapshot: X11Snapshot | None = None
        try:
            backend = self._ensure_backend("_diagnose_backend")
            snapshot = backend.snapshot()
        except X11Unavailable as exc:
            x11_state = "unavailable"
            x11_error = str(exc)
        except X11Error as exc:
            x11_state = "error"
            x11_error = str(exc)
            self._reset_backend("_diagnose_backend")
        except Exception as exc:  # noqa: BLE001 - diagnosis reports X11 failures
            x11_state = "error"
            x11_error = f"{type(exc).__name__}: {exc}"
            self._reset_backend("_diagnose_backend")
        if snapshot is not None:
            active_id = snapshot.active_window_id
            focused_id = snapshot.focused_window_id
            windows = [
                _window_mapping(
                    window,
                    active_window_id=active_id,
                    focused_window_id=focused_id,
                )
                for window in owned_windows(snapshot, self.ciw_pid)
            ]
        hint: str | None = None
        if any(window["modal"] and (window["active"] or window["focused"]) for window in windows):
            hint = "suspected_modal_dialog"
        elif running_request is not None:
            hint = "operation_in_progress"
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "X11 diagnosis timed out",
                    retryable=True,
                ),
            )
            return
        frame = {
            "type": protocol.RES_DATA,
            "request_id": task.request_id,
            "status": protocol.STATUS_OK,
            "value": {
                "agent_alive": True,
                "ciw_alive": ciw_alive,
                "queue_depth": queue_depth,
                "running_request": running_request,
                "x11_state": x11_state,
                "x11_error": x11_error,
                "display": display,
                "windows": windows,
                "active_window_id": active_id,
                "focused_window_id": focused_id,
                "hint": hint,
                "observed_at": time.time(),
            },
        }
        self._send(task, frame)

    def _run_keymap(self, task: _Task) -> None:
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "X11 keymap query timed out",
                    retryable=True,
                ),
            )
            return
        try:
            backend = self._ensure_backend("_action_backend")
            keys = backend.keymap()
        except X11Error as exc:
            if not isinstance(exc, (X11Unavailable, X11Disabled)):
                self._reset_backend("_action_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    exc.code,
                    str(exc),
                    retryable=bool(exc.retryable),
                ),
            )
            return
        except Exception as exc:  # noqa: BLE001 - report keymap query failure to client
            self._reset_backend("_action_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_UNAVAILABLE",
                    f"{type(exc).__name__}: {exc}",
                ),
            )
            return
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "X11 keymap query timed out",
                    retryable=True,
                ),
            )
            return
        self._send(
            task,
            {
                "type": protocol.RES_DATA,
                "request_id": task.request_id,
                "status": protocol.STATUS_OK,
                "value": list(keys),
            },
        )

    def _run_screenshot(self, task: _Task) -> None:
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "screenshot timed out",
                    retryable=True,
                ),
            )
            return
        if not self.config.screenshot_enabled:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_DISABLED",
                    "screenshots are disabled by server configuration",
                ),
            )
            return
        scope = task.message.get("scope", "window")
        if scope not in {"content", "window", "screen"}:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "PROTOCOL_ERROR",
                    f"invalid screenshot scope: {scope!r}",
                ),
            )
            return
        if scope == "screen" and not self.config.screen_scope_enabled:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_DISABLED",
                    "screen scope is disabled by server configuration",
                ),
            )
            return
        window_id = task.message.get("window_id")
        if window_id is not None and (
            isinstance(window_id, bool) or not isinstance(window_id, int) or window_id <= 0
        ):
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "PROTOCOL_ERROR",
                    "window_id must be a positive integer or null",
                ),
            )
            return
        margin = task.message.get("margin", 0)
        if isinstance(margin, bool) or not isinstance(margin, int) or margin < 0:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "PROTOCOL_ERROR",
                    "margin must be a non-negative integer",
                ),
            )
            return
        include_cursor = task.message.get("include_cursor", True)
        if not isinstance(include_cursor, bool):
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "PROTOCOL_ERROR",
                    "include_cursor must be a boolean",
                ),
            )
            return
        try:
            backend = self._ensure_backend("_screenshot_backend")
            result = capture_screenshot(
                backend,
                ciw_pid=self.ciw_pid,
                scope=scope,
                window_id=window_id,
                margin=margin,
                include_cursor=include_cursor,
                max_pixels=self.config.max_pixels,
                max_bytes=self.config.max_bytes,
            )
        except X11Error as exc:
            if not isinstance(
                exc,
                (
                    X11Unavailable,
                    X11Disabled,
                    X11TargetGone,
                    X11OwnershipMismatch,
                    ScreenshotTooLarge,
                ),
            ):
                self._reset_backend("_screenshot_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    exc.code,
                    str(exc),
                    retryable=bool(exc.retryable),
                ),
            )
            return
        except Exception as exc:  # noqa: BLE001 - report capture failure to client
            self._reset_backend("_screenshot_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_CAPTURE_FAILED",
                    f"{type(exc).__name__}: {exc}",
                ),
            )
            return
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "screenshot timed out",
                    retryable=True,
                ),
            )
            return
        if not self._send(
            task,
            {
                "type": protocol.RES_BINARY_BEGIN,
                "request_id": task.request_id,
                "total": len(result.png),
                "meta": result.meta,
            },
        ):
            return
        chunk_size = protocol.clamp_chunk_size(task.session.chunk)
        for seq, start in enumerate(range(0, len(result.png), chunk_size)):
            if task.session.closed.is_set():
                return
            if time.monotonic() > task.deadline:
                self._send(
                    task,
                    _error_frame(
                        task.request_id,
                        "X11_TIMEOUT",
                        "screenshot timed out",
                        retryable=True,
                    ),
                )
                return
            chunk = result.png[start : start + chunk_size]
            if not self._send(
                task,
                protocol.BinaryFrame(
                    {
                        "type": protocol.RES_BINARY_CHUNK,
                        "request_id": task.request_id,
                        "seq": seq,
                    },
                    chunk,
                ),
            ):
                return
        self._send(
            task,
            {
                "type": protocol.RES_BINARY_END,
                "request_id": task.request_id,
                "status": protocol.STATUS_OK,
                "bytes": len(result.png),
                "sha256": hashlib.sha256(result.png).hexdigest(),
            },
        )

    def _send_protocol_error(self, task: _Task, message: str) -> None:
        self._send(
            task,
            _error_frame(task.request_id, "PROTOCOL_ERROR", message),
        )

    def _run_action(self, task: _Task) -> None:
        if time.monotonic() > task.deadline:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_TIMEOUT",
                    "X11 action timed out",
                    retryable=True,
                ),
            )
            return
        if not self.config.actions_enabled:
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_DISABLED",
                    "X11 actions are disabled by server configuration",
                ),
            )
            return

        kind = task.kind
        if kind not in _ACTION_KINDS:
            self._send_protocol_error(task, f"unsupported X11 action: {kind}")
            return
        message = task.message
        raw_window = message.get("window_id")
        raw_expect = message.get("expect_fingerprint")
        active_target = False
        need_fingerprint = True
        if kind == protocol.X11_TYPE_TEXT:
            active_target = True
            need_fingerprint = False
            if raw_window is not None or raw_expect is not None:
                self._send_protocol_error(task, "X11_TYPE_TEXT does not take a window target")
                return
        elif kind == protocol.X11_KEY and raw_window is None and raw_expect is None:
            active_target = True
            need_fingerprint = False
        elif kind == protocol.X11_ACTIVATE_WINDOW:
            need_fingerprint = False

        window_id: int | None = None
        expect: str | None = None
        if not active_target:
            if isinstance(raw_window, bool) or not isinstance(raw_window, int) or raw_window <= 0:
                self._send_protocol_error(task, "window_id must be a positive integer")
                return
            window_id = raw_window
        if need_fingerprint:
            if not isinstance(raw_expect, str) or not raw_expect:
                self._send_protocol_error(task, "expect_fingerprint must be a non-empty string")
                return
            expect = raw_expect

        try:
            fields = _parse_action_fields(kind, message)
        except _ActionProtocolError as exc:
            self._send_protocol_error(task, str(exc))
            return

        try:
            backend = self._ensure_backend("_action_backend")
            snapshot = backend.snapshot()
            owned = owned_windows(snapshot, self.ciw_pid)
            owned_ids = {item.window_id for item in owned}
            found: RawWindow | None = None
            if active_target:
                focused_id = snapshot.focused_window_id
                if focused_id is None:
                    raise X11NotActive("no focused window owned by this CIW")
                for item in owned:
                    if item.window_id == focused_id or item.frame_window_id == focused_id:
                        found = item
                        break
                if found is None or not found.viewable:
                    raise X11NotActive("focused window is not owned by this CIW")
            else:
                assert window_id is not None
                for item in snapshot.windows:
                    if item.window_id == window_id or item.frame_window_id == window_id:
                        found = item
                        break
                if found is None or not found.viewable:
                    raise X11TargetGone(f"window {window_id} is not a viewable target")
                if found.window_id not in owned_ids:
                    raise X11OwnershipMismatch(f"window {window_id} does not belong to this CIW")
                if expect is not None:
                    current_fingerprint = window_fingerprint(found)
                    if current_fingerprint != expect:
                        raise X11FingerprintMismatch(
                            f"window {window_id} fingerprint changed: "
                            f"expected {expect}, got {current_fingerprint}"
                        )

            if kind == protocol.X11_CLOSE_WINDOW:
                if "WM_DELETE_WINDOW" not in found.protocols:
                    raise X11ActionFailed(
                        f"window {found.window_id} does not support WM_DELETE_WINDOW"
                    )
            elif kind != protocol.X11_ACTIVATE_WINDOW:
                active_ids = {found.window_id, found.frame_window_id}
                is_active = snapshot.active_window_id in active_ids
                is_focused = snapshot.focused_window_id in active_ids
                if kind in {protocol.X11_KEY, protocol.X11_TYPE_TEXT}:
                    if not is_focused:
                        raise X11NotActive(f"window {found.window_id} does not have input focus")
                elif not (is_active or is_focused):
                    raise X11NotActive(
                        f"window {found.window_id} is not the active or focused window"
                    )
                if kind in {protocol.X11_CLICK, protocol.X11_SCROLL, protocol.X11_HOVER}:
                    _check_point_in_window(snapshot, found, fields["x"], fields["y"])
                elif kind == protocol.X11_DRAG:
                    start_x, start_y = fields["start"]
                    _check_point_in_window(snapshot, found, start_x, start_y)
                    end_x, end_y = fields["end"]
                    if not (
                        0 <= end_x < snapshot.screen_width and 0 <= end_y < snapshot.screen_height
                    ):
                        raise X11InvalidPoint(f"point ({end_x}, {end_y}) is outside the screen")

            remaining = task.deadline - time.monotonic()
            if remaining <= 0 or _planned_action_seconds(kind, fields) > remaining:
                self._send(
                    task,
                    _error_frame(
                        task.request_id,
                        "X11_TIMEOUT",
                        "X11 action timed out",
                        retryable=True,
                    ),
                )
                return

            target_window_id = found.window_id
            if kind == protocol.X11_CLOSE_WINDOW:
                backend.request_close(target_window_id)
            elif kind == protocol.X11_ACTIVATE_WINDOW:
                backend.activate_window(target_window_id)
            elif kind == protocol.X11_CLICK:
                backend.click(
                    fields["x"],
                    fields["y"],
                    fields["button"],
                    clicks=fields["clicks"],
                    interval=fields["interval"],
                    modifiers=fields["modifiers"],
                )
            elif kind == protocol.X11_KEY:
                backend.key(fields["key"], modifiers=fields["modifiers"])
            elif kind == protocol.X11_TYPE_TEXT:
                backend.type_text(fields["text"], interval=fields["interval"])
            elif kind == protocol.X11_SCROLL:
                backend.scroll(
                    fields["x"],
                    fields["y"],
                    fields["direction"],
                    fields["amount"],
                )
            elif kind == protocol.X11_DRAG:
                start_x, start_y = fields["start"]
                end_x, end_y = fields["end"]
                backend.drag(
                    start_x,
                    start_y,
                    end_x,
                    end_y,
                    button=fields["button"],
                    steps=fields["steps"],
                    duration=fields["duration"],
                )
            elif kind == protocol.X11_HOVER:
                backend.hover(fields["x"], fields["y"], duration=fields["duration"])
        except X11Error as exc:
            if not isinstance(
                exc,
                (
                    X11Unavailable,
                    X11Disabled,
                    X11TargetGone,
                    X11OwnershipMismatch,
                    X11FingerprintMismatch,
                    X11NotActive,
                    X11InvalidPoint,
                ),
            ):
                self._reset_backend("_action_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    exc.code,
                    str(exc),
                    retryable=bool(exc.retryable),
                ),
            )
            return
        except Exception as exc:  # noqa: BLE001 - report action failure to client
            self._reset_backend("_action_backend")
            self._send(
                task,
                _error_frame(
                    task.request_id,
                    "X11_ACTION_FAILED",
                    f"{type(exc).__name__}: {exc}",
                ),
            )
            return
        self._send(
            task,
            {
                "type": protocol.RES_DATA,
                "request_id": task.request_id,
                "status": protocol.STATUS_OK,
                "value": None,
            },
        )

    def _send(self, task: _Task, frame: dict[str, Any] | protocol.BinaryFrame) -> bool:
        if task.session.closed.is_set():
            return False
        remaining = max(0.05, task.deadline - time.monotonic())
        return bool(
            task.session.send(
                frame,
                timeout=min(2.0, remaining),
                close_on_timeout=False,
            )
        )


def _decode_x_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("latin-1", "replace")
    return str(value)


class XlibBackend:
    """Thin python-xlib adapter; imports and connects lazily."""

    def __init__(self) -> None:
        display_name = os.environ.get("DISPLAY")
        if not display_name:
            raise X11Unavailable("DISPLAY is not set")
        try:
            from Xlib import X
            from Xlib import display as xdisplay
            from Xlib.ext import xfixes  # noqa: F401 - registers extension methods
        except Exception as exc:  # noqa: BLE001 - optional dependency boundary
            raise X11Unavailable(
                "python-xlib is not installed; install skill-connect[x11] "
                "(or skill-connect[full] for all optional features) "
                "to enable X11 diagnostics"
            ) from exc
        try:
            connection = xdisplay.Display()
        except Exception as exc:  # noqa: BLE001 - Xlib raises several error types
            raise X11Unavailable(f"cannot connect to X display {display_name}: {exc}") from exc
        self._X = X
        self._display = connection
        self._screen = connection.screen()
        self._root = self._screen.root
        self._byte_order = connection.display.info.image_byte_order
        self._atom_cache: dict[str, int] = {}
        self._cursor_supported: bool | None = None
        self._xtest_module: Any | None = None

    def _atom(self, name: str) -> int:
        cached = self._atom_cache.get(name)
        if cached is None:
            cached = int(self._display.intern_atom(name))
            self._atom_cache[name] = cached
        return cached

    def _property(self, window: Any, name: str, prop_type: Any | None = None) -> Any | None:
        try:
            value = window.get_full_property(
                self._atom(name),
                self._X.AnyPropertyType if prop_type is None else prop_type,
            )
        except Exception:  # noqa: BLE001 - window may disappear mid-enumeration
            return None
        return value

    def _has_property(self, window: Any, name: str) -> bool:
        return self._property(window, name) is not None

    def _read_text_property(self, window: Any, name: str, prop_type: Any | None = None) -> str:
        prop = self._property(window, name, prop_type)
        if prop is None:
            return ""
        return _decode_x_text(getattr(prop, "value", b""))

    def _read_int_property(self, window: Any, name: str) -> int | None:
        prop = self._property(window, name)
        if prop is None:
            return None
        values = getattr(prop, "value", None)
        if isinstance(values, int):
            values = [values]
        if isinstance(values, (bytes, bytearray, str)):
            return None
        try:
            items = list(values)
        except TypeError:
            return None
        for item in items:
            if isinstance(item, int):
                return int(item)
        return None

    def _read_atom_names(self, window: Any, name: str, prefix: str) -> tuple[str, ...]:
        prop = self._property(window, name)
        if prop is None:
            return ()
        values = getattr(prop, "value", None)
        if isinstance(values, int):
            values = [values]
        if isinstance(values, (bytes, bytearray, str)):
            return ()
        try:
            items = list(values)
        except TypeError:
            return ()
        names: list[str] = []
        for item in items:
            try:
                atom_name = _decode_x_text(self._display.get_atom_name(int(item)))
            except Exception:  # noqa: BLE001 - skip unknown atom
                continue
            if atom_name.startswith(prefix):
                atom_name = atom_name[len(prefix) :]
            names.append(atom_name)
        return tuple(names)

    def _has_client_marker(self, window: Any) -> bool:
        return (
            self._has_property(window, "WM_STATE")
            or self._has_property(window, "WM_CLASS")
            or self._has_property(window, "_NET_WM_PID")
        )

    def _geometry(self, window: Any) -> tuple[int, int, int, int] | None:
        try:
            geom = window.get_geometry()
            translated = self._root.translate_coords(window, 0, 0)
            return (
                int(translated.x),
                int(translated.y),
                int(geom.width),
                int(geom.height),
            )
        except Exception:  # noqa: BLE001 - window may disappear
            return None

    def _frame_of(self, window: Any) -> Any | None:
        current = window
        root_id = self._root.id
        for _ in range(16):
            try:
                parent = current.query_tree().parent
            except Exception:  # noqa: BLE001
                return None
            if parent is None or parent.id == root_id:
                return None if current.id == window.id else current
            current = parent
        return None

    def _collect_clients(self) -> list[Any]:
        clients: list[Any] = []
        seen: set[int] = set()
        try:
            root_children = list(self._root.query_tree().children)
        except Exception:  # noqa: BLE001
            return clients
        stack = [(child, 0) for child in reversed(root_children)]
        while stack:
            window, depth = stack.pop()
            window_id = int(getattr(window, "id", 0) or 0)
            if not window_id or window_id in seen:
                continue
            seen.add(window_id)
            try:
                attrs = window.get_attributes()
            except Exception:  # noqa: BLE001
                continue
            if self._has_client_marker(window):
                clients.append(window)
                continue
            if getattr(attrs, "map_state", None) != self._X.IsViewable:
                continue
            if depth >= 4:
                continue
            try:
                children = list(window.query_tree().children)
            except Exception:  # noqa: BLE001
                continue
            for child in reversed(children):
                stack.append((child, depth + 1))
        return clients

    def _window_info(self, window: Any) -> RawWindow | None:
        window_id = int(window.id)
        try:
            attrs = window.get_attributes()
        except Exception:  # noqa: BLE001
            return None
        client_rect = self._geometry(window)
        if client_rect is None:
            return None
        frame = self._frame_of(window)
        frame_id = int(frame.id) if frame is not None else None
        frame_rect = self._geometry(frame) if frame is not None else None
        if frame_rect is None:
            frame_rect = client_rect
        title = self._read_text_property(
            window,
            "_NET_WM_NAME",
            self._atom("UTF8_STRING"),
        )
        if not title:
            try:
                title = _decode_x_text(window.get_wm_name())
            except Exception:  # noqa: BLE001
                title = ""
        try:
            raw_class = window.get_wm_class()
        except Exception:  # noqa: BLE001
            raw_class = None
        if isinstance(raw_class, (tuple, list)):
            wm_class = tuple(_decode_x_text(item) for item in raw_class)
        else:
            wm_class = ()
        return RawWindow(
            window_id=window_id,
            frame_window_id=frame_id,
            title=title,
            wm_class=wm_class,
            pid=self._read_int_property(window, "_NET_WM_PID"),
            client_rect=client_rect,
            frame_rect=frame_rect,
            window_types=self._read_atom_names(
                window,
                "_NET_WM_WINDOW_TYPE",
                "_NET_WM_WINDOW_TYPE_",
            ),
            states=self._read_atom_names(
                window,
                "_NET_WM_STATE",
                "_NET_WM_STATE_",
            ),
            transient_for=self._read_int_property(window, "WM_TRANSIENT_FOR"),
            resource_base=resource_base(window_id),
            viewable=getattr(attrs, "map_state", None) == self._X.IsViewable,
            protocols=self._read_atom_names(window, "WM_PROTOCOLS", ""),
        )

    def _resolve_focus(self, client_ids: set[int]) -> int | None:
        try:
            focus = self._display.get_input_focus().focus
        except Exception:  # noqa: BLE001
            return None
        focus_id = getattr(focus, "id", focus)
        if not isinstance(focus_id, int):
            return None
        ignored = {
            0,
            int(getattr(self._X, "PointerRoot", 1)),
            int(self._root.id),
        }
        if focus_id in ignored:
            return None
        current_id = int(focus_id)
        for _ in range(16):
            if current_id in client_ids:
                return current_id
            try:
                current = self._display.create_resource_object("window", current_id)
                parent = current.query_tree().parent
            except Exception:  # noqa: BLE001
                break
            if parent is None or int(parent.id) == int(self._root.id):
                break
            current_id = int(parent.id)
        return int(focus_id)

    def snapshot(self) -> X11Snapshot:
        try:
            screen = self._display.screen()
            clients = self._collect_clients()
            windows: list[RawWindow] = []
            for window in clients:
                info = self._window_info(window)
                if info is not None:
                    windows.append(info)
            active_id = self._read_int_property(self._root, "_NET_ACTIVE_WINDOW")
            focused_id = self._resolve_focus({window.window_id for window in windows})
            return X11Snapshot(
                screen_width=int(screen.width_in_pixels),
                screen_height=int(screen.height_in_pixels),
                windows=tuple(windows),
                active_window_id=active_id,
                focused_window_id=focused_id,
            )
        except Exception as exc:  # noqa: BLE001 - connection failures are reported upstream
            raise X11CaptureFailed(f"cannot read X11 window state: {exc}") from exc

    def get_image(self, x: int, y: int, width: int, height: int) -> X11Image:
        if width <= 0 or height <= 0 or x < 0 or y < 0:
            raise X11CaptureFailed("invalid screenshot rectangle")
        try:
            image = self._root.get_image(
                x,
                y,
                width,
                height,
                self._X.ZPixmap,
                0xFFFFFFFF,
            )
        except Exception as exc:  # noqa: BLE001
            raise X11CaptureFailed(f"XGetImage failed: {exc}") from exc
        data = image.data
        if isinstance(data, str):
            data = data.encode("latin-1")
        if not isinstance(data, bytes):
            data = bytes(data)
        pixel_count = width * height
        if pixel_count <= 0 or len(data) % pixel_count:
            raise X11CaptureFailed("unexpected X11 image buffer size")
        pixel_bytes = len(data) // pixel_count
        depth = int(getattr(image, "depth", 0) or 0)
        if depth not in (24, 32) or pixel_bytes not in (3, 4):
            raise X11CaptureFailed(f"unsupported X11 visual depth={depth} bpp={pixel_bytes * 8}")
        lsb_first = self._byte_order == getattr(self._X, "LSBFirst", 0)
        rgb = bytearray(pixel_count * 3)
        out = 0
        if pixel_bytes == 4:
            if lsb_first:
                for pos in range(0, len(data), 4):
                    rgb[out] = data[pos + 2]
                    rgb[out + 1] = data[pos + 1]
                    rgb[out + 2] = data[pos]
                    out += 3
            else:
                for pos in range(0, len(data), 4):
                    rgb[out] = data[pos + 1]
                    rgb[out + 1] = data[pos + 2]
                    rgb[out + 2] = data[pos + 3]
                    out += 3
        elif lsb_first:
            for pos in range(0, len(data), 3):
                rgb[out] = data[pos + 2]
                rgb[out + 1] = data[pos + 1]
                rgb[out + 2] = data[pos]
                out += 3
        else:
            for pos in range(0, len(data), 3):
                rgb[out] = data[pos]
                rgb[out + 1] = data[pos + 1]
                rgb[out + 2] = data[pos + 2]
                out += 3
        return X11Image(width, height, bytes(rgb))

    def cursor(self) -> CursorImage | None:
        if self._cursor_supported is False:
            return None
        if self._cursor_supported is None:
            try:
                if not self._display.has_extension("XFIXES"):
                    self._cursor_supported = False
                    return None
                self._display.xfixes_query_version()
                self._cursor_supported = True
            except Exception:  # noqa: BLE001 - cursor overlay is optional
                self._cursor_supported = False
                return None
        try:
            reply = self._display.xfixes_get_cursor_image(self._root)
            width = int(reply.width)
            height = int(reply.height)
            pixels = list(reply.cursor_image)
            if width <= 0 or height <= 0 or len(pixels) != width * height:
                return None
            argb = bytearray()
            for item in pixels:
                value = int(item) & 0xFFFFFFFF
                argb.extend(
                    (
                        (value >> 24) & 0xFF,
                        (value >> 16) & 0xFF,
                        (value >> 8) & 0xFF,
                        value & 0xFF,
                    )
                )
            return CursorImage(
                x=int(reply.x),
                y=int(reply.y),
                xhot=int(reply.xhot),
                yhot=int(reply.yhot),
                width=width,
                height=height,
                argb=bytes(argb),
            )
        except Exception:  # noqa: BLE001
            return None

    def _ensure_xtest(self) -> Any:
        if self._xtest_module is not None:
            return self._xtest_module
        try:
            from Xlib.ext import xtest

            if not self._display.query_extension("XTEST"):
                raise X11Unavailable("XTEST extension is not available on this X display")
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001
            raise X11Unavailable(f"XTEST extension is not available: {exc}") from exc
        self._xtest_module = xtest
        return xtest

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        *,
        clicks: int = 1,
        interval: float = 0.1,
        modifiers: Sequence[str] = (),
    ) -> None:
        xtest = self._ensure_xtest()
        detail = _MOUSE_BUTTON_DETAILS.get(button)
        if detail is None:
            raise X11ActionFailed(f"unsupported mouse button: {button!r}")
        pressed: list[int] = []
        button_down = False
        try:
            modifier_codes = [self._keycode_for_name(name) for name in modifiers]
            xtest.fake_input(self._display, self._X.MotionNotify, x=int(x), y=int(y))
            self._display.sync()
            for code in modifier_codes:
                xtest.fake_input(self._display, self._X.KeyPress, code)
                pressed.append(code)
                self._display.sync()
            for index in range(clicks):
                xtest.fake_input(self._display, self._X.ButtonPress, detail)
                button_down = True
                self._display.sync()
                xtest.fake_input(self._display, self._X.ButtonRelease, detail)
                button_down = False
                self._display.sync()
                if interval > 0 and index + 1 < clicks:
                    time.sleep(interval)
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest click failed: {exc}") from exc
        finally:
            if button_down:
                with contextlib.suppress(Exception):
                    xtest.fake_input(self._display, self._X.ButtonRelease, detail)
                    self._display.sync()
            self._release_keys(xtest, pressed)

    def key(self, name: str, *, modifiers: Sequence[str] = ()) -> None:
        xtest = self._ensure_xtest()
        pressed: list[int] = []
        try:
            keycode = self._keycode_for_name(name)
            modifier_codes = [self._keycode_for_name(item) for item in modifiers]
            for code in modifier_codes:
                xtest.fake_input(self._display, self._X.KeyPress, code)
                pressed.append(code)
                self._display.sync()
            xtest.fake_input(self._display, self._X.KeyPress, keycode)
            pressed.append(keycode)
            self._display.sync()
            xtest.fake_input(self._display, self._X.KeyRelease, keycode)
            self._display.sync()
            pressed.pop()
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest key failed: {exc}") from exc
        finally:
            self._release_keys(xtest, pressed)

    def type_text(self, text: str, *, interval: float = 0.01) -> None:
        xtest = self._ensure_xtest()
        pressed: list[int] = []
        shift_code: int | None = None
        try:
            for index, char in enumerate(text):
                if char in _TEXT_CONTROLS:
                    code = self._keycode_for_name(_TEXT_CONTROLS[char])
                    shifted = False
                elif " " <= char <= "~":
                    code, shifted = self._character_keycode(char)
                else:
                    raise X11ActionFailed(f"unsupported character for X11 input: {char!r}")
                if shifted:
                    if shift_code is None:
                        shift_code = self._keycode_for_name("Shift_L")
                    xtest.fake_input(self._display, self._X.KeyPress, shift_code)
                    pressed.append(shift_code)
                    self._display.sync()
                xtest.fake_input(self._display, self._X.KeyPress, code)
                pressed.append(code)
                self._display.sync()
                xtest.fake_input(self._display, self._X.KeyRelease, code)
                self._display.sync()
                pressed.pop()
                if shifted:
                    xtest.fake_input(self._display, self._X.KeyRelease, shift_code)
                    self._display.sync()
                    pressed.pop()
                if interval > 0 and index + 1 < len(text):
                    time.sleep(interval)
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest text input failed: {exc}") from exc
        finally:
            self._release_keys(xtest, pressed)

    def scroll(
        self,
        x: int,
        y: int,
        direction: str = "down",
        amount: int = 3,
    ) -> None:
        xtest = self._ensure_xtest()
        detail = _WHEEL_DIRECTIONS.get(direction)
        if detail is None:
            raise X11ActionFailed(f"unsupported scroll direction: {direction!r}")
        button_down = False
        try:
            xtest.fake_input(self._display, self._X.MotionNotify, x=int(x), y=int(y))
            self._display.sync()
            for _ in range(amount):
                xtest.fake_input(self._display, self._X.ButtonPress, detail)
                button_down = True
                self._display.sync()
                xtest.fake_input(self._display, self._X.ButtonRelease, detail)
                button_down = False
                self._display.sync()
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest scroll failed: {exc}") from exc
        finally:
            if button_down:
                with contextlib.suppress(Exception):
                    xtest.fake_input(self._display, self._X.ButtonRelease, detail)
                    self._display.sync()

    def drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str = "left",
        steps: int = 12,
        duration: float = 0.25,
    ) -> None:
        xtest = self._ensure_xtest()
        detail = _MOUSE_BUTTON_DETAILS.get(button)
        if detail is None:
            raise X11ActionFailed(f"unsupported mouse button: {button!r}")
        button_down = False
        try:
            xtest.fake_input(
                self._display,
                self._X.MotionNotify,
                x=int(start_x),
                y=int(start_y),
            )
            self._display.sync()
            xtest.fake_input(self._display, self._X.ButtonPress, detail)
            button_down = True
            self._display.sync()
            delay = duration / steps if duration > 0 else 0.0
            for step in range(1, steps + 1):
                ratio = step / steps
                x = int(round(start_x + (end_x - start_x) * ratio))
                y = int(round(start_y + (end_y - start_y) * ratio))
                xtest.fake_input(self._display, self._X.MotionNotify, x=x, y=y)
                self._display.sync()
                if delay > 0:
                    time.sleep(delay)
            xtest.fake_input(self._display, self._X.ButtonRelease, detail)
            button_down = False
            self._display.sync()
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest drag failed: {exc}") from exc
        finally:
            if button_down:
                with contextlib.suppress(Exception):
                    xtest.fake_input(self._display, self._X.ButtonRelease, detail)
                    self._display.sync()

    def hover(self, x: int, y: int, *, duration: float = 0.2) -> None:
        xtest = self._ensure_xtest()
        try:
            xtest.fake_input(self._display, self._X.MotionNotify, x=int(x), y=int(y))
            self._display.sync()
            if duration > 0:
                time.sleep(duration)
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"XTest pointer hover failed: {exc}") from exc

    def keymap(self) -> tuple[str, ...]:
        """Return keysym names mapped at the base level of the current keymap."""

        try:
            from Xlib import XK

            names_by_keysym: dict[int, str] = {}
            for attr, value in vars(XK).items():
                if attr.startswith("XK_") and isinstance(value, int):
                    names_by_keysym.setdefault(value, attr[3:])
            _first, mapping = self._keyboard_mapping()
            names: set[str] = set()
            for syms in mapping:
                if not syms:
                    continue
                keysym = int(syms[0])
                if not keysym:
                    continue
                name = names_by_keysym.get(keysym)
                if name is not None:
                    names.add(name)
        except Exception as exc:  # noqa: BLE001 - optional dependency / Xlib transport
            raise X11Unavailable(f"cannot read X11 keyboard mapping: {exc}") from exc
        return tuple(sorted(names))

    def _keyboard_mapping(self) -> tuple[int, list[Any]]:
        info = self._display.display.info
        first = int(info.min_keycode)
        count = int(info.max_keycode) - first + 1
        mapping = self._display.get_keyboard_mapping(first, count)
        return first, list(mapping)

    def _keycode_for_keysym(self, keysym: int) -> int:
        first, mapping = self._keyboard_mapping()
        best: tuple[int, int] | None = None
        for offset, syms in enumerate(mapping):
            for index, sym in enumerate(syms):
                if int(sym) != keysym:
                    continue
                candidate = (index, first + offset)
                if best is None or candidate < best:
                    best = candidate
        return 0 if best is None else best[1]

    def _keycode_for_name(self, name: str) -> int:
        from Xlib import XK

        keysym = int(XK.string_to_keysym(name))
        if not keysym:
            raise X11ActionFailed(f"unknown X11 keysym: {name!r}")
        keycode = self._keycode_for_keysym(keysym)
        if not keycode:
            raise X11ActionFailed(f"X11 keysym {name!r} is not mapped on the current keyboard")
        return keycode

    def _character_keycode(self, char: str) -> tuple[int, bool]:
        keysym = ord(char)
        first, mapping = self._keyboard_mapping()
        best: tuple[int, int] | None = None
        for offset, syms in enumerate(mapping):
            for index, sym in enumerate(syms[:2]):
                if int(sym) != keysym:
                    continue
                candidate = (index, first + offset)
                if best is None or candidate < best:
                    best = candidate
        if best is None:
            raise X11ActionFailed(f"character {char!r} is not mapped on the current keyboard")
        return best[1], best[0] == 1

    def _release_keys(self, xtest: Any, codes: Sequence[int]) -> None:
        for code in reversed(codes):
            with contextlib.suppress(Exception):
                xtest.fake_input(self._display, self._X.KeyRelease, code)
                self._display.sync()

    def activate_window(self, window_id: int) -> None:
        try:
            supported = self._read_atom_names(self._root, "_NET_SUPPORTED", "")
            if "_NET_ACTIVE_WINDOW" not in supported:
                raise X11ActionFailed(
                    "window manager does not advertise _NET_ACTIVE_WINDOW support"
                )
            from Xlib.protocol import event as xevent

            message = xevent.ClientMessage(
                window=int(window_id),
                client_type=self._atom("_NET_ACTIVE_WINDOW"),
                data=(32, [1, self._X.CurrentTime, 0, 0, 0]),
            )
            self._root.send_event(
                message,
                event_mask=(self._X.SubstructureRedirectMask | self._X.SubstructureNotifyMask),
                propagate=False,
            )
            self._display.sync()
        except X11Error:
            raise
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"X11 activate request failed: {exc}") from exc

    def request_close(self, window_id: int) -> None:
        try:
            from Xlib.protocol import event as xevent

            close_atom = self._atom("WM_DELETE_WINDOW")
            protocols_atom = self._atom("WM_PROTOCOLS")
            message = xevent.ClientMessage(
                window=int(window_id),
                client_type=protocols_atom,
                data=(32, [close_atom, self._X.CurrentTime, 0, 0, 0]),
            )
            self._display.create_resource_object("window", int(window_id)).send_event(
                message,
                event_mask=0,
                propagate=False,
            )
            self._display.sync()
        except Exception as exc:  # noqa: BLE001 - Xlib transport errors
            raise X11ActionFailed(f"X11 close request failed: {exc}") from exc

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._display.close()
