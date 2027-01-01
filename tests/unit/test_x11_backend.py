from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from skill_connect.agent.x11 import XlibBackend
from skill_connect.errors import X11ActionFailed


class FakeXTest:
    def __init__(
        self,
        *,
        fail: Callable[[int, int | None], bool] | None = None,
    ) -> None:
        self.fail = fail
        self.events: list[tuple[int, int | None, int | None, int | None]] = []
        self.keys_down: set[int] = set()
        self.buttons_down: set[int] = set()

    def fake_input(
        self,
        display: Any,
        event_type: int,
        detail: int | None = None,
        *,
        x: int | None = None,
        y: int | None = None,
    ) -> None:
        self.events.append((event_type, detail, x, y))
        if self.fail is not None and self.fail(event_type, detail):
            self.fail = None
            raise RuntimeError("injected XTest failure")
        if event_type == 2:
            assert detail is not None
            self.keys_down.add(detail)
        elif event_type == 3:
            assert detail is not None
            self.keys_down.discard(detail)
        elif event_type == 4:
            assert detail is not None
            self.buttons_down.add(detail)
        elif event_type == 5:
            assert detail is not None
            self.buttons_down.discard(detail)


class FakeDisplay:
    def __init__(self, mapping: list[list[int]], first: int = 8) -> None:
        self.display = SimpleNamespace(
            info=SimpleNamespace(
                min_keycode=first,
                max_keycode=first + len(mapping) - 1,
            )
        )
        self.mapping = mapping

    def get_keyboard_mapping(self, start: int, count: int) -> list[list[int]]:
        return self.mapping

    def sync(self) -> None:
        pass


def _backend(
    monkeypatch: pytest.MonkeyPatch,
    xtest: FakeXTest,
) -> XlibBackend:
    xlib = types.ModuleType("Xlib")
    xk = types.ModuleType("Xlib.XK")
    keysyms = {
        "Return": 0xFF0D,
        "Tab": 0xFF09,
        "BackSpace": 0xFF08,
        "Shift_L": 0xFFE1,
        "Control_L": 0xFFE3,
    }
    xk.string_to_keysym = lambda name: keysyms.get(name, 0)
    xlib.XK = xk
    monkeypatch.setitem(sys.modules, "Xlib", xlib)
    monkeypatch.setitem(sys.modules, "Xlib.XK", xk)

    backend = object.__new__(XlibBackend)
    backend._X = SimpleNamespace(
        KeyPress=2,
        KeyRelease=3,
        ButtonPress=4,
        ButtonRelease=5,
        MotionNotify=6,
    )
    backend._display = FakeDisplay(
        [
            [ord("a"), ord("A")],
            [ord("1"), ord("!")],
            [ord(" "), ord(" ")],
            [0xFF0D, 0xFF0D],
            [0xFFE1, 0xFFE1],
            [0xFF09, 0xFF09],
            [0xFFE3, 0xFFE3],
        ]
    )
    backend._xtest_module = xtest
    return backend


def test_type_text_uses_shift_for_uppercase_and_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    xtest = FakeXTest()
    backend = _backend(monkeypatch, xtest)
    backend.type_text("A!\n", interval=0)
    assert xtest.events == [
        (2, 12, None, None),
        (2, 8, None, None),
        (3, 8, None, None),
        (3, 12, None, None),
        (2, 12, None, None),
        (2, 9, None, None),
        (3, 9, None, None),
        (3, 12, None, None),
        (2, 11, None, None),
        (3, 11, None, None),
    ]
    assert xtest.keys_down == set()


def test_key_releases_main_and_modifier_after_release_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xtest = FakeXTest(fail=lambda event, detail: event == 3 and detail == 13)
    backend = _backend(monkeypatch, xtest)
    with pytest.raises(X11ActionFailed):
        backend.key("Tab", modifiers=("Control_L",))
    assert xtest.keys_down == set()
    assert xtest.events[-2:] == [(3, 13, None, None), (3, 14, None, None)]


def test_type_text_releases_shift_and_character_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xtest = FakeXTest(fail=lambda event, detail: event == 3 and detail == 8)
    backend = _backend(monkeypatch, xtest)
    with pytest.raises(X11ActionFailed):
        backend.type_text("A", interval=0)
    assert xtest.keys_down == set()
    assert xtest.events[-2:] == [(3, 8, None, None), (3, 12, None, None)]


def test_scroll_sends_wheel_buttons_at_pointer_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xtest = FakeXTest()
    backend = _backend(monkeypatch, xtest)
    backend.scroll(10, 20, "up", 2)
    assert xtest.events == [
        (6, None, 10, 20),
        (4, 4, None, None),
        (5, 4, None, None),
        (4, 4, None, None),
        (5, 4, None, None),
    ]
    assert xtest.buttons_down == set()


def test_drag_releases_button_when_motion_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    failing_motion = {"failed": False}

    def fail(event: int, detail: int | None) -> bool:
        # The first MotionNotify positions the pointer before button down.
        if (
            event == 6
            and not failing_motion["failed"]
            and any(item[0] == 4 for item in xtest.events)
        ):
            failing_motion["failed"] = True
            return True
        return False

    xtest = FakeXTest(fail=fail)
    backend = _backend(monkeypatch, xtest)
    with pytest.raises(X11ActionFailed):
        backend.drag(10, 20, 30, 40, button="left", steps=3, duration=0)
    assert xtest.buttons_down == set()
    assert xtest.events[-1] == (5, 1, None, None)


def test_activate_window_reports_unsupported_window_manager() -> None:
    backend = object.__new__(XlibBackend)
    backend._root = object()
    backend._read_atom_names = lambda window, name, prefix: ()  # type: ignore[method-assign]
    with pytest.raises(X11ActionFailed, match="does not advertise"):
        backend.activate_window(1)
