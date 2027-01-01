"""Read-only X11 diagnostics and screenshot result types."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..errors import ProtocolError

if TYPE_CHECKING:
    from .x11 import X11Session


def _as_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ProtocolError(f"diagnosis field {field!r} must be a boolean")
    return value


def _as_int(value: Any, field: str, *, optional: bool = False) -> int | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"diagnosis field {field!r} must be an integer")
    return value


def _as_float(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"diagnosis field {field!r} must be a number")
    return float(value)


def _as_optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProtocolError(f"diagnosis field {field!r} must be a string or null")
    return value


def _as_text_tuple(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ProtocolError(f"diagnosis field {field!r} must be a list of strings")
    return tuple(value)


def _as_rect(value: Any, field: str) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise ProtocolError(f"diagnosis field {field!r} must be four integers or null")
    return (value[0], value[1], value[2], value[3])


def _as_point(value: Any, field: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise ProtocolError(f"diagnosis field {field!r} must be two integers or null")
    return (value[0], value[1])


@dataclass(frozen=True)
class WindowInfo:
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
    active: bool
    focused: bool
    modal: bool
    fingerprint: str = ""
    protocols: tuple[str, ...] = ()

    @classmethod
    def from_wire(cls, value: Any) -> WindowInfo:
        if not isinstance(value, dict):
            raise ProtocolError("diagnosis windows must be objects")
        return cls(
            window_id=int(_as_int(value.get("window_id"), "windows.window_id")),
            frame_window_id=_as_int(
                value.get("frame_window_id"),
                "windows.frame_window_id",
                optional=True,
            ),
            title=str(value.get("title") or ""),
            wm_class=_as_text_tuple(value.get("wm_class", []), "windows.wm_class"),
            pid=_as_int(value.get("pid"), "windows.pid", optional=True),
            client_rect=_as_rect(value.get("client_rect"), "windows.client_rect"),
            frame_rect=_as_rect(value.get("frame_rect"), "windows.frame_rect"),
            window_types=_as_text_tuple(value.get("window_types", []), "windows.window_types"),
            states=_as_text_tuple(value.get("states", []), "windows.states"),
            transient_for=_as_int(
                value.get("transient_for"),
                "windows.transient_for",
                optional=True,
            ),
            resource_base=_as_int(
                value.get("resource_base"),
                "windows.resource_base",
                optional=True,
            ),
            viewable=_as_bool(value.get("viewable"), "windows.viewable"),
            active=_as_bool(value.get("active"), "windows.active"),
            focused=_as_bool(value.get("focused"), "windows.focused"),
            modal=_as_bool(value.get("modal"), "windows.modal"),
            fingerprint=str(value.get("fingerprint") or ""),
            protocols=_as_text_tuple(value.get("protocols", []), "windows.protocols"),
        )


@dataclass(frozen=True)
class Diagnosis:
    agent_alive: bool
    ciw_alive: bool
    queue_depth: int
    running_request: str | None
    x11_state: str
    x11_error: str | None
    display: str | None
    windows: tuple[WindowInfo, ...]
    active_window_id: int | None
    focused_window_id: int | None
    hint: str | None
    observed_at: float

    @classmethod
    def from_wire(cls, value: Any) -> Diagnosis:
        if not isinstance(value, dict):
            raise ProtocolError("diagnosis reply value must be an object")
        raw_windows = value.get("windows", [])
        if not isinstance(raw_windows, list):
            raise ProtocolError("diagnosis field 'windows' must be a list")
        return cls(
            agent_alive=_as_bool(value.get("agent_alive"), "agent_alive"),
            ciw_alive=_as_bool(value.get("ciw_alive"), "ciw_alive"),
            queue_depth=int(_as_int(value.get("queue_depth"), "queue_depth")),
            running_request=_as_optional_text(value.get("running_request"), "running_request"),
            x11_state=str(value.get("x11_state") or "unavailable"),
            x11_error=_as_optional_text(value.get("x11_error"), "x11_error"),
            display=_as_optional_text(value.get("display"), "display"),
            windows=tuple(WindowInfo.from_wire(item) for item in raw_windows),
            active_window_id=_as_int(
                value.get("active_window_id"),
                "active_window_id",
                optional=True,
            ),
            focused_window_id=_as_int(
                value.get("focused_window_id"),
                "focused_window_id",
                optional=True,
            ),
            hint=_as_optional_text(value.get("hint"), "hint"),
            observed_at=_as_float(value.get("observed_at"), "observed_at"),
        )


@dataclass(frozen=True)
class Screenshot:
    png: bytes
    width: int
    height: int
    captured_at: float
    scope: str
    include_cursor: bool
    window_id: int | None
    frame_window_id: int | None
    capture_rect: tuple[int, int, int, int]
    client_rect: tuple[int, int, int, int] | None
    frame_rect: tuple[int, int, int, int] | None
    cursor_position: tuple[int, int] | None
    window_fingerprint: str | None = None

    @classmethod
    def from_png_meta(cls, png: bytes, meta: Any) -> Screenshot:
        if not isinstance(meta, dict):
            raise ProtocolError("screenshot metadata must be an object")
        width = int(_as_int(meta.get("width"), "screenshot.width"))
        height = int(_as_int(meta.get("height"), "screenshot.height"))
        if width <= 0 or height <= 0:
            raise ProtocolError("screenshot dimensions must be positive")
        scope = meta.get("scope")
        if not isinstance(scope, str):
            raise ProtocolError("screenshot field 'scope' must be a string")
        capture_rect = _as_rect(meta.get("capture_rect"), "screenshot.capture_rect")
        if capture_rect is None:
            raise ProtocolError("screenshot field 'capture_rect' is required")
        return cls(
            png=bytes(png),
            width=width,
            height=height,
            captured_at=_as_float(meta.get("captured_at"), "screenshot.captured_at"),
            scope=scope,
            include_cursor=_as_bool(meta.get("include_cursor"), "screenshot.include_cursor"),
            window_id=_as_int(
                meta.get("window_id"),
                "screenshot.window_id",
                optional=True,
            ),
            frame_window_id=_as_int(
                meta.get("frame_window_id"),
                "screenshot.frame_window_id",
                optional=True,
            ),
            capture_rect=capture_rect,
            client_rect=_as_rect(meta.get("client_rect"), "screenshot.client_rect"),
            frame_rect=_as_rect(meta.get("frame_rect"), "screenshot.frame_rect"),
            cursor_position=_as_point(
                meta.get("cursor_position"),
                "screenshot.cursor_position",
            ),
            window_fingerprint=_as_optional_text(
                meta.get("window_fingerprint"),
                "screenshot.window_fingerprint",
            ),
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_bytes(self.png)

    def click(
        self,
        x11: X11Session,
        px: int,
        py: int,
        *,
        button: str = "left",
        clicks: int = 1,
        interval: float = 0.1,
        timeout: float = 5.0,
    ) -> None:
        """Click at screenshot pixel coordinates on this screenshot's target window."""

        if self.window_id is None or not self.window_fingerprint:
            raise ValueError(
                "screenshot has no target window/fingerprint; "
                "use X11Session.click() with an explicit target"
            )
        if (
            isinstance(px, bool)
            or not isinstance(px, int)
            or isinstance(py, bool)
            or not isinstance(py, int)
        ):
            raise TypeError("px and py must be integers")
        if not (0 <= px < self.width and 0 <= py < self.height):
            raise ValueError("px and py must be within screenshot bounds")
        x11.click(
            self.window_id,
            self.capture_rect[0] + px,
            self.capture_rect[1] + py,
            button=button,
            clicks=clicks,
            interval=interval,
            expect_fingerprint=self.window_fingerprint,
            timeout=timeout,
        )

    def __repr__(self) -> str:
        return (
            f"Screenshot(scope={self.scope!r}, width={self.width}, height={self.height}, "
            f"bytes={len(self.png)})"
        )


__all__ = ["Diagnosis", "Screenshot", "WindowInfo"]
