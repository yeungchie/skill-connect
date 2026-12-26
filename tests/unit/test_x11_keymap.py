from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from typing import Any

from skill_connect.agent.x11 import XlibBackend


def _backend(mapping: list[list[int]], first: int = 8) -> XlibBackend:
    backend = object.__new__(XlibBackend)
    fake_display: Any = SimpleNamespace(
        display=SimpleNamespace(
            info=SimpleNamespace(
                min_keycode=first,
                max_keycode=first + len(mapping) - 1,
            )
        ),
        mapping=mapping,
    )
    fake_display.get_keyboard_mapping = lambda start, count: fake_display.mapping
    backend._display = fake_display
    return backend


def test_keymap_returns_names_mapped_at_base_level(monkeypatch: Any) -> None:
    xlib = types.ModuleType("Xlib")
    xk = types.ModuleType("Xlib.XK")
    xk.XK_Escape = 0xFF1B
    xk.XK_1 = ord("1")
    xk.XK_exclam = ord("!")
    xk.XK_Left = 0xFF51
    xlib.XK = xk
    monkeypatch.setitem(sys.modules, "Xlib", xlib)
    monkeypatch.setitem(sys.modules, "Xlib.XK", xk)

    backend = _backend(
        [
            [0xFF1B, 0xFF1B],
            [ord("1"), ord("!")],
            [0xFF51, 0xFF51],
            [0x1234, 0],
            [0, 0],
        ]
    )
    assert backend.keymap() == ("1", "Escape", "Left")


def test_keycode_for_keysym_prefers_lowest_index_then_keycode() -> None:
    backend = _backend(
        [
            [10, 11],
            [12, 13],
            [11, 0],
        ]
    )
    assert backend._keycode_for_keysym(11) == 10
    assert backend._keycode_for_keysym(13) == 9
    assert backend._keycode_for_keysym(99) == 0
