from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from skill_connect import Client, Instance
from skill_connect.client import headless
from skill_connect.client.result import SessionInfo
from skill_connect.errors import SkillConnectError


class _FakeLaunch:
    def __init__(self) -> None:
        self.pid = 12345
        self.pgid = 12345
        self.log_path = "/tmp/skill-connect-headless-test/headless.log"
        self.log_dir = "/tmp/skill-connect-headless-test"

    def alive(self, client: Client) -> bool:
        return True

    def terminate(self, client: Client, *, grace: float = 3.0) -> None:
        pass

    def read_log_tail(self, client: Client, limit: int = 8192) -> str:
        return ""

    def cleanup(self, client: Client) -> None:
        pass


def _patch_sessions(monkeypatch: pytest.MonkeyPatch, state: dict[str, list[SessionInfo]]) -> None:
    monkeypatch.setattr(
        Client, "_sessions_until", lambda self, deadline=None: tuple(state["items"])
    )


def _server_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    prefix = tmp_path / ".skill-connect"
    server = prefix / "server"
    (server / "skill").mkdir(parents=True)
    (server / "run-virtual-gui.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (server / "skill" / "headless_gui.il").write_text("; fake\n", encoding="utf-8")
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(prefix))
    return prefix


def test_local_headless_gui_uses_wrapper_and_passes_gui_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_home(tmp_path, monkeypatch)
    client = Client.local(runtime=tmp_path)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    captured: dict[str, Any] = {}

    def fake_launch(
        template: str,
        script_path: Path,
        env_vars: dict[str, str],
        cwd: str | None,
    ) -> _FakeLaunch:
        captured.update(template=template, script_path=script_path, env=env_vars, cwd=cwd)
        state["items"] = [
            SessionInfo(code=env_vars[headless.ENV_CODE], label="gui", pid=1, ciw_alive=True)
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    try:
        inst = client.headless_gui(
            "virtuoso",
            label="gui",
            screen="1600x1000x24",
            window_manager="metacity --sm-disable",
            display=99,
            exit_timeout=12.5,
        )
        try:
            template = captured["template"]
            assert "run-virtual-gui.sh" in template
            assert "--screen 1600x1000x24" in template
            assert "--window-manager 'metacity --sm-disable'" in template
            assert "--display 99" in template
            assert template.endswith("--script {script}")
            assert captured["env"][headless.ENV_GUI_COMMAND] == "virtuoso"
            assert captured["env"][headless.ENV_ORIGIN] == "headless_gui"
            assert captured["script_path"].name == "headless_gui.il"
            assert inst.code == captured["env"][headless.ENV_CODE]
            assert inst._exit_timeout == 12.5
        finally:
            inst._closed = True
    finally:
        client.close()


def test_local_headless_gui_defaults_command_from_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_home(tmp_path, monkeypatch)
    config = tmp_path / "skill-connect.toml"
    config.write_text(
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
headless_gui_command = "virtuoso"
""",
        encoding="utf-8",
    )
    client = Client.from_config(config)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    captured: dict[str, Any] = {}

    def fake_launch(
        template: str,
        script_path: Path,
        env_vars: dict[str, str],
        cwd: str | None,
    ) -> _FakeLaunch:
        captured.update(template=template, env=env_vars)
        state["items"] = [
            SessionInfo(code=env_vars[headless.ENV_CODE], label="gui", pid=1, ciw_alive=True)
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    try:
        inst = client.headless_gui()
        try:
            assert captured["env"][headless.ENV_GUI_COMMAND] == "virtuoso"
        finally:
            inst._closed = True
    finally:
        client.close()


def test_headless_gui_validates_display_and_input_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_home(tmp_path, monkeypatch)
    client = Client.local(runtime=tmp_path)
    called = False

    def fail_launch(*args: Any, **kwargs: Any) -> _FakeLaunch:
        nonlocal called
        called = True
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fail_launch)
    try:
        cases: tuple[tuple[dict[str, Any], type[BaseException]], ...] = (
            ({"screen": None}, TypeError),
            ({"screen": "1600x1000"}, ValueError),
            ({"screen": "0x100x24"}, ValueError),
            ({"screen": "1600x1000x12"}, ValueError),
            ({"screen": "1600x1000x16"}, ValueError),
            ({"window_manager": 123}, TypeError),
            ({"window_manager": ""}, ValueError),
            ({"window_manager": "   "}, ValueError),
            ({"display": True}, TypeError),
            ({"display": "99"}, TypeError),
            ({"display": -1}, ValueError),
            ({"display": 1.5}, TypeError),
            ({"exit_timeout": True}, TypeError),
            ({"exit_timeout": "30"}, TypeError),
            ({"exit_timeout": 0}, ValueError),
            ({"exit_timeout": -1}, ValueError),
            ({"exit_timeout": float("nan")}, ValueError),
            ({"exit_timeout": float("inf")}, ValueError),
        )
        for kwargs, error in cases:
            with pytest.raises(error):
                client.headless_gui("virtuoso", **kwargs)
        assert not called
    finally:
        client.close()


def test_headless_gui_missing_launcher_reports_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(prefix))
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.raises(SkillConnectError, match="run skill-connect-server install"):
            client.headless_gui("virtuoso")
    finally:
        client.close()


def test_headless_gui_requires_configured_or_explicit_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_home(tmp_path, monkeypatch)
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.raises(SkillConnectError, match="no headless GUI command"):
            client.headless_gui()
        with pytest.raises(ValueError, match="must not be empty"):
            client.headless_gui("")
        with pytest.raises(ValueError, match="must not be empty"):
            client.headless_gui("   ")
    finally:
        client.close()


def test_config_rejects_empty_headless_gui_command(tmp_path: Path) -> None:
    config = tmp_path / "skill-connect.toml"
    config.write_text(
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
headless_gui_command = ""
""",
        encoding="utf-8",
    )
    with pytest.raises(SkillConnectError, match="headless_gui_command"):
        Client.from_config(config)


def test_config_rejects_blank_headless_gui_command(tmp_path: Path) -> None:
    config = tmp_path / "skill-connect.toml"
    config.write_text(
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
headless_gui_command = "   "
""",
        encoding="utf-8",
    )
    with pytest.raises(SkillConnectError, match="headless_gui_command"):
        Client.from_config(config)


def test_remote_headless_gui_template_uses_remote_wrapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.host("eda-01")
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    captured: dict[str, Any] = {}

    def fake_launch(
        owner: Client,
        template: str,
        env_vars: dict[str, str],
        cwd: str | None,
        *,
        timeout: float,
    ) -> _FakeLaunch:
        captured.update(template=template, env=env_vars)
        state["items"] = [
            SessionInfo(code=env_vars[headless.ENV_CODE], label="gui", pid=1, ciw_alive=True)
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_remote", fake_launch)
    inst = client.headless_gui("virtuoso", display=99)
    try:
        assert "SKILL_CONNECT_TEST_SERVER_HOME" in captured["template"]
        assert "run-virtual-gui.sh" in captured["template"]
        assert "--display 99" in captured["template"]
        assert captured["template"].endswith("--script {script}")
        assert captured["env"][headless.ENV_GUI_COMMAND] == "virtuoso"
    finally:
        inst.close()
        client.close()


def test_plain_headless_environment_cannot_inherit_stale_gui_command() -> None:
    env_vars = headless._build_environment(
        "ABCD2345",
        label=None,
        runtime=None,
        log_dir=None,
        log_level=None,
        log_max_bytes=None,
        log_code=None,
    )
    assert headless.ENV_GUI_COMMAND not in env_vars
    assert headless.ENV_PREFIX == "SKILL_CONNECT_HEADLESS_"
    assert headless.ENV_GUI_COMMAND.startswith(headless.ENV_PREFIX)


def test_wait_for_session_uses_virtual_gui_wording(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Client.local()
    launch = _FakeLaunch()
    monkeypatch.setattr(launch, "alive", lambda owner: False)
    monkeypatch.setattr(Client, "_sessions_until", lambda self, deadline=None: ())
    try:
        with pytest.raises(SkillConnectError, match="virtual GUI process exited"):
            headless._wait_for_session(
                client,
                launch,
                "ABCD2345",
                time.monotonic() + 0.01,
                0.01,
                launch_kind="virtual GUI",
            )
    finally:
        client.close()
