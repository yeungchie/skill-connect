from __future__ import annotations

from skill_connect.agent.x11 import X11Config


def test_x11_config_defaults() -> None:
    config = X11Config.from_mapping({})
    assert config.screenshot_enabled is True
    assert config.screen_scope_enabled is True
    assert config.actions_enabled is True
    assert config.max_pixels == 16_777_216
    assert config.max_bytes == 33_554_432


def test_x11_config_reads_server_values() -> None:
    config = X11Config.from_mapping(
        {
            "x11_screenshot": False,
            "x11_screen_scope": False,
            "x11_actions": False,
            "x11_max_pixels": 4000,
            "x11_max_bytes": 5000,
        }
    )
    assert config.screenshot_enabled is False
    assert config.screen_scope_enabled is False
    assert config.actions_enabled is False
    assert config.max_pixels == 4000
    assert config.max_bytes == 5000


def test_x11_config_invalid_values_fall_back_to_defaults() -> None:
    config = X11Config.from_mapping(
        {
            "x11_screenshot": "no",
            "x11_screen_scope": 0,
            "x11_actions": "no",
            "x11_max_pixels": -1,
            "x11_max_bytes": True,
        }
    )
    assert config.screenshot_enabled is True
    assert config.screen_scope_enabled is True
    assert config.actions_enabled is True
    assert config.max_pixels == 16_777_216
    assert config.max_bytes == 33_554_432
