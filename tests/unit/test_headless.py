from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from skill_connect import Client, Instance, headless
from skill_connect.errors import (
    InstanceAlreadyActive,
    SkillConnectError,
    SkillTimeout,
    TransportError,
)
from skill_connect.result import Result, SessionInfo


class _FakeLaunch:
    def __init__(
        self,
        *,
        log_path: str = "/tmp/skill-connect-headless-test/headless.log",
        alive: bool = True,
        tail: str = "",
    ) -> None:
        self.pid = 12345
        self.pgid = 12345
        self.log_path = log_path
        self.log_dir = "/tmp/skill-connect-headless-test"
        self.alive_flag = alive
        self.tail = tail
        self.terminated = 0
        self.cleaned = 0

    def alive(self, client: Client) -> bool:
        return self.alive_flag

    def terminate(self, client: Client, *, grace: float = 3.0) -> None:
        self.terminated += 1

    def read_log_tail(self, client: Client, limit: int = 8192) -> str:
        return self.tail

    def cleanup(self, client: Client) -> None:
        self.cleaned += 1


def _local_config(tmp_path: Path, *, command: str | None = None) -> str:
    command_line = f"headless_command = {json.dumps(command)}\n" if command is not None else ""
    return f"""
[current]
profile = "local"

[profiles.local]
transport = "local"
runtime = {json.dumps(str(tmp_path))}
{command_line}"""


def _write(path: Path, text: str) -> Path:
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return path


def _patch_sessions(monkeypatch: pytest.MonkeyPatch, state: dict[str, list[SessionInfo]]) -> None:
    monkeypatch.setattr(Client, "sessions", property(lambda self: tuple(state["items"])))


def test_from_config_keeps_effective_profile_and_snapshot_headless_command(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
headless_command = "dbAccess -load {script}"

[profiles.other]
transport = "local"
headless_command = "virtuoso -nograph -restore {script}"
""",
    )
    local = Client.from_config(path)
    try:
        assert local._profile_name == "local"
        assert local._headless_command == "dbAccess -load {script}"
        assert local.config["current"]["profile"] == "local"
    finally:
        local.close()

    other = Client.from_config(path, profile="other")
    try:
        assert other._profile_name == "other"
        assert other._headless_command == "virtuoso -nograph -restore {script}"
        # 显式 profile 只影响本次构造，不改写原始配置快照。
        assert other.config["current"]["profile"] == "local"
        assert other.config["profiles"]["local"]["headless_command"] == "dbAccess -load {script}"
    finally:
        other.close()


def test_from_config_rejects_headless_command_without_placeholder(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
headless_command = "dbAccess -load"
""",
    )
    with pytest.raises(SkillConnectError, match="headless_command"):
        Client.from_config(path)


def test_headless_resolves_explicit_command_over_profile_and_passes_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        _local_config(
            tmp_path,
            command="profile-command -load {script}",
        ),
    )
    client = Client.from_config(path)
    captured: dict[str, Any] = {}
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())

    def fake_launch(
        template: str,
        script_path: Path,
        env_vars: dict[str, str],
        cwd: str | None,
    ) -> _FakeLaunch:
        captured.update(template=template, script_path=script_path, env=env_vars, cwd=cwd)
        state["items"] = [
            SessionInfo(code=env_vars[headless.ENV_CODE], label="headless", pid=1, ciw_alive=True)
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    try:
        inst = client.headless(
            "explicit -load {script}",
            label="my-label",
            log_dir="logs",
            log_level="DEBUG",
            log_max_bytes=4096,
            log_code=False,
            startup_timeout=5.0,
        )
        try:
            assert captured["template"] == "explicit -load {script}"
            assert captured["script_path"].name == "headless.il"
            env = captured["env"]
            assert len(env[headless.ENV_CODE]) == 8
            assert env[headless.ENV_LABEL] == "my-label"
            assert env[headless.ENV_RUNTIME] == str(tmp_path.resolve())
            assert env[headless.ENV_LOG_DIR] == "logs"
            assert env[headless.ENV_LOG_LEVEL] == "debug"
            assert env[headless.ENV_LOG_MAX_BYTES] == "4096"
            assert env[headless.ENV_LOG_CODE] == "0"
            assert inst.code == env[headless.ENV_CODE]
            assert isinstance(inst._headless, _FakeLaunch)
            assert inst._headless is not None
        finally:
            inst._closed = True
    finally:
        client.close()


def test_headless_uses_profile_command_when_command_omitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        _local_config(tmp_path, command="profile-command -load {script}"),
    )
    client = Client.from_config(path)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    captured: list[str] = []

    def fake_launch(
        template: str,
        script_path: Path,
        env_vars: dict[str, str],
        cwd: str | None,
    ) -> _FakeLaunch:
        captured.append(template)
        state["items"] = [
            SessionInfo(code=env_vars[headless.ENV_CODE], label="headless", pid=1, ciw_alive=True)
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    try:
        inst = client.headless()
        try:
            assert captured == ["profile-command -load {script}"]
        finally:
            inst._closed = True
    finally:
        client.close()


def test_headless_rejects_missing_or_invalid_options(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.raises(SkillConnectError, match="no headless command"):
            client.headless()
        with pytest.raises(ValueError, match=r"\{script\}"):
            client.headless("dbAccess -load")
        with pytest.raises(TypeError, match="startup_timeout"):
            client.headless("x {script}", startup_timeout=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="startup_timeout"):
            client.headless("x {script}", startup_timeout=0)
        with pytest.raises(ValueError, match="log_level"):
            client.headless("x {script}", log_level="verbose")
        with pytest.raises(ValueError, match="log_max_bytes"):
            client.headless("x {script}", log_max_bytes=0)
        with pytest.raises(TypeError, match="log_code"):
            client.headless("x {script}", log_code=1)  # type: ignore[arg-type]
        with pytest.raises(SkillConnectError, match="LocalClient runtime"):
            client.headless("x {script}", runtime=tmp_path / "other")
        with pytest.raises(ValueError, match="code"):
            client.headless("x {script}", code="AB")
    finally:
        client.close()


def test_headless_rejects_existing_code_before_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    state: dict[str, list[SessionInfo]] = {
        "items": [SessionInfo(code="ABCD2345", label="existing", pid=1)]
    }
    _patch_sessions(monkeypatch, state)
    called = False

    def fake_launch(*args: Any, **kwargs: Any) -> _FakeLaunch:
        nonlocal called
        called = True
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    try:
        with pytest.raises(SkillConnectError, match="already in use"):
            client.headless("x {script}", code="ABCD-2345")
        assert not called
    finally:
        client.close()


def test_headless_early_exit_reports_log_tail_and_terminates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    launch = _FakeLaunch(alive=False, tail="command not found")
    monkeypatch.setattr(headless, "_launch_local", lambda *args: launch)
    try:
        with pytest.raises(SkillConnectError) as excinfo:
            client.headless("missing-tool {script}", startup_timeout=2.0)
        text = str(excinfo.value)
        assert "exited before" in text
        assert "command not found" in text
        assert launch.log_path in text
        assert launch.terminated >= 1
        assert launch.cleaned == 0
    finally:
        client.close()


def test_headless_startup_timeout_terminates_and_keeps_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    launch = _FakeLaunch(alive=True, tail="still starting")
    monkeypatch.setattr(headless, "_launch_local", lambda *args: launch)
    try:
        with pytest.raises(SkillTimeout) as excinfo:
            client.headless("slow-tool {script}", startup_timeout=0.03)
        text = str(excinfo.value)
        assert "did not become ready" in text
        assert "still starting" in text
        assert launch.terminated >= 1
        assert launch.cleaned == 0
    finally:
        client.close()


def test_remote_launcher_argv_and_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.host("eda-01")
    calls: list[list[str]] = []

    def fake_run(
        client: Client,
        script: str,
        *args: str,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        argv = [client.destination or "", script, *args]
        calls.append(argv)
        payload = {
            "pid": 45,
            "pgid": 45,
            "start_ticks": 99,
            "log_path": "/tmp/skill-connect-headless-a/headless.log",
            "log_dir": "/tmp/skill-connect-headless-a",
        }
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload) + "\n", "")

    monkeypatch.setattr(headless, "_run_remote_python", fake_run)
    launch = headless._launch_remote(
        client,
        "dbAccess -load {script}",
        {"SKILL_CONNECT_HEADLESS_CODE": "ABCD2345"},
        "/work",
        timeout=5.0,
    )
    assert launch.pid == 45
    assert launch.pgid == 45
    assert launch.start_ticks == 99
    assert calls and calls[0][0] == "eda-01"
    assert "dbAccess -load {script}" in calls[0]

    client._server_home = "/opt/skill-connect-e2e-root"
    command = headless._remote_python_argv(client)
    assert command == ["/opt/skill-connect-e2e-root/server/run-python.sh"]

    default_command = headless._remote_python_argv(Client.host("eda-01"))
    assert default_command[:2] == ["sh", "-c"]
    assert "SKILL_CONNECT_TEST_SERVER_HOME" in default_command[2]


def test_remote_headless_rejects_active_instance_before_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.host("eda-01")
    active = Instance(client, "XDEF2345")
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    called = False

    def fake_launch(*args: Any, **kwargs: Any) -> _FakeLaunch:
        nonlocal called
        called = True
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_remote", fake_launch)
    try:
        with pytest.raises(InstanceAlreadyActive):
            client.headless("dbAccess -load {script}")
        assert not called
    finally:
        active._closed = True
        client.close()


def test_local_launch_redirects_output_and_injects_env(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("local headless launcher uses /bin/sh")
    script = tmp_path / "headless.il"
    script.write_text("; fake\n", encoding="utf-8")
    command = (
        'printf "%s\\n" "$SKILL_CONNECT_HEADLESS_CODE"; '
        'printf "err-line\\n" >&2; exit 7; # {script}'
    )
    launch = headless._launch_local(
        command,
        script,
        {"SKILL_CONNECT_HEADLESS_CODE": "ABCD2345"},
        str(tmp_path),
    )
    try:
        launch.proc.wait(timeout=5.0)
        assert launch.proc.returncode == 7
        text = launch.read_log_tail(Client.local(runtime=tmp_path))
        assert "ABCD2345" in text
        assert "err-line" in text
        assert launch.alive(Client.local(runtime=tmp_path)) is False
    finally:
        launch.terminate(Client.local(runtime=tmp_path))
        launch.cleanup(Client.local(runtime=tmp_path))
        assert not launch.log_dir.exists()


def test_headless_instance_with_calls_exit() -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    calls: list[str] = []
    inst._headless = object()
    inst.exit = lambda: calls.append("exit")  # type: ignore[method-assign]
    inst.close = lambda: calls.append("close")  # type: ignore[method-assign]
    inst.__exit__(None, None, None)
    assert calls == ["exit", "close"]
    inst._closed = True
    client.close()


def test_instance_exit_headless_success_and_failure_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    finished: list[Any] = []
    failed: list[Any] = []
    monkeypatch.setattr(headless, "finish_headless_exit", lambda c, p: finished.append(p))
    monkeypatch.setattr(headless, "fail_headless_exit", lambda c, p: failed.append(p))
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: Result(status="ok", value=0),
    )
    inst.exit()
    assert finished == [launch]
    assert failed == []
    assert inst._exited and inst._closed

    client2 = Client.local()
    inst2 = Instance(client2, "ABCD2345")
    inst2._headless = launch
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: (_ for _ in ()).throw(TransportError("boom")),
    )
    with pytest.raises(TransportError, match="boom"):
        inst2.exit()
    assert failed == [launch]
    assert inst2._closed
    client2.close()


def test_client_close_cascades_headless_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: Result(status="ok", value=0),
    )
    finished: list[Any] = []
    monkeypatch.setattr(headless, "finish_headless_exit", lambda c, p: finished.append(p))
    client.close()
    assert finished == [launch]
    assert inst._exited and inst._closed
    assert client._closed
