from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from skill_connect import Client, Instance
from skill_connect.client import headless
from skill_connect.client.result import Result, SessionInfo
from skill_connect.errors import (
    InstanceAlreadyActive,
    SkillConnectError,
    SkillTimeout,
    TransportError,
)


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
    monkeypatch.setattr(
        Client, "_sessions_until", lambda self, deadline=None: tuple(state["items"])
    )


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
            timeout=12.5,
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
            assert env[headless.ENV_ORIGIN] == "headless"
            assert inst.code == env[headless.ENV_CODE]
            assert inst.timeout == 12.5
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
        with pytest.raises(TypeError, match="timeout"):
            client.headless("x {script}", timeout=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="timeout"):
            client.headless("x {script}", timeout=0)
        with pytest.raises(ValueError, match="log_level"):
            client.headless("x {script}", log_level="verbose")
        with pytest.raises(ValueError, match="log_max_bytes"):
            client.headless("x {script}", log_max_bytes=0)
        with pytest.raises(TypeError, match="log_code"):
            client.headless("x {script}", log_code=1)  # type: ignore[arg-type]
        with pytest.raises(SkillConnectError, match="LocalClient runtime"):
            client.headless("x {script}", runtime=tmp_path / "other")
        with pytest.raises(ValueError, match="runtime must not be empty"):
            client.headless("x {script}", runtime="")
        with pytest.raises(ValueError, match="log_dir must not be empty"):
            client.headless("x {script}", log_dir="")
        with pytest.raises(ValueError, match="cwd must not be empty"):
            client.headless("x {script}", cwd="")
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


def test_local_launch_reports_log_dir_creation_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "headless.il"
    script.write_text("; fake\n", encoding="utf-8")

    def fail_mkdtemp(*args: Any, **kwargs: Any) -> str:
        raise OSError("no temp directory")

    monkeypatch.setattr(headless.tempfile, "mkdtemp", fail_mkdtemp)
    with pytest.raises(SkillConnectError, match="cannot start headless process"):
        headless._launch_local("x {script}", script, {}, None)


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
    client._server_runtime = "/run/user/1/skill-connect"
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
    assert calls[0][-1] == "/run/user/1/skill-connect"

    client._server_home = "/opt/skill-connect-e2e-root"
    command = headless._remote_python_argv(client)
    assert command == ["/opt/skill-connect-e2e-root/server/run-python.sh"]

    default_command = headless._remote_python_argv(Client.host("eda-01"))
    assert default_command[:2] == ["sh", "-c"]
    assert "SKILL_CONNECT_TEST_SERVER_HOME" in default_command[2]


def test_remote_headless_uses_bridge_runtime_when_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.host("eda-01")
    client._server_runtime = "/srv/skill-connect/runtime"
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    captured: dict[str, str] = {}

    def fake_launch(
        owner: Client,
        template: str,
        env_vars: dict[str, str],
        cwd: str | None,
        *,
        timeout: float,
    ) -> _FakeLaunch:
        assert owner is client
        captured.update(env_vars)
        state["items"] = [
            SessionInfo(
                code=env_vars[headless.ENV_CODE],
                label="headless",
                pid=1,
                ciw_alive=True,
            )
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_remote", fake_launch)
    inst = client.headless("x {script}")
    try:
        assert captured[headless.ENV_RUNTIME] == "/srv/skill-connect/runtime"
    finally:
        inst.close()
        client.close()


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
    timeouts: list[float] = []
    inst._headless = object()
    inst._exit_timeout = 12.5
    inst.exit = lambda *, timeout=30.0: (  # type: ignore[method-assign]
        timeouts.append(timeout),
        calls.append("exit"),
    )
    inst.close = lambda: calls.append("close")  # type: ignore[method-assign]
    inst.__exit__(None, None, None)
    assert calls == ["exit", "close"]
    assert timeouts == [12.5]
    inst._closed = True
    client.close()


def test_headless_with_success_but_exit_timeout_is_marked() -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")

    def fail_exit(*, timeout: float) -> None:
        raise SkillTimeout(f"instance {inst.display} did not exit within {timeout:g}s")

    inst._headless = object()
    inst._exit_timeout = 1.5
    inst.exit = fail_exit  # type: ignore[method-assign]
    try:
        with pytest.raises(SkillTimeout, match="with-block completed without error"):
            inst.__exit__(None, None, None)
        inst._closed = False
        inst._exited = False
        with pytest.raises(SkillTimeout, match="did not exit within 1.5s") as info:
            inst.__exit__(ValueError, ValueError("boom"), None)
        assert "with-block completed" not in str(info.value)
    finally:
        inst._closed = True
        client.close()


def test_exit_timeout_collects_evidence_before_headless_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
    order: list[str] = []
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: (_ for _ in ()).throw(
            SkillTimeout("instance ABCX-2345 did not exit within 0.1s")
        ),
    )
    monkeypatch.setattr(
        Instance,
        "_collect_exit_evidence",
        lambda self: (order.append("capture"), "/tmp/skill-connect-evidence")[1],
    )
    monkeypatch.setattr(
        headless,
        "fail_headless_exit",
        lambda c, p: order.append("cleanup"),
    )
    try:
        with pytest.raises(SkillTimeout, match="diagnostics saved to .*skill-connect-evidence"):
            inst.exit(timeout=0.1)
        assert order == ["capture", "cleanup"]
        assert inst._exited and inst._closed
        assert inst not in client._headless_instances
    finally:
        client.close()


def test_exit_timeout_without_evidence_keeps_cleanup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    inst._headless = _FakeLaunch()
    client._headless_instances.add(inst)
    order: list[str] = []
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: (_ for _ in ()).throw(
            SkillTimeout("instance ABCX-2345 did not exit within 0.1s")
        ),
    )
    monkeypatch.setattr(
        Instance,
        "_collect_exit_evidence",
        lambda self: order.append("capture") or None,
    )
    monkeypatch.setattr(
        headless,
        "fail_headless_exit",
        lambda c, p: order.append("cleanup"),
    )
    try:
        with pytest.raises(SkillTimeout, match="did not exit within 0.1s") as info:
            inst.exit(timeout=0.1)
        assert "diagnostics saved" not in str(info.value)
        assert order == ["capture", "cleanup"]
    finally:
        client.close()


def test_collect_exit_evidence_saves_diagnosis_screenshot_and_log_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile

    client = Client.local()
    inst = Instance(client, "ABCD2345")
    inst._headless = _FakeLaunch(tail="log tail")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda prefix: str(evidence_dir))

    class _FakeX11:
        def __init__(self, client: Client, code: str) -> None:
            self.closed = False

        def diagnose(self, timeout: float = 5.0) -> str:
            return "diagnosis"

        def screenshot(self, *, scope: str = "window", timeout: float = 10.0) -> Any:
            if scope == "screen":
                raise RuntimeError("screen disabled")
            return type("Shot", (), {"png": b"png-bytes"})()

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("skill_connect.client.x11.X11Session", _FakeX11)
    try:
        result = inst._collect_exit_evidence()
        assert result == str(evidence_dir)
        assert (evidence_dir / "diagnosis.txt").read_text(encoding="utf-8") == "'diagnosis'"
        assert (evidence_dir / "screenshot.png").read_bytes() == b"png-bytes"
        assert (evidence_dir / "headless.log.tail").exists()
    finally:
        client.close()


def test_instance_exit_headless_success_and_failure_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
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
    assert inst not in client._headless_instances

    client2 = Client.local()
    inst2 = Instance(client2, "ABCD2345")
    inst2._headless = launch
    client2._headless_instances.add(inst2)
    monkeypatch.setattr(
        Instance,
        "_request_locked",
        lambda self, message, *, timeout: (_ for _ in ()).throw(TransportError("boom")),
    )
    with pytest.raises(TransportError, match="boom"):
        inst2.exit()
    assert failed == [launch]
    assert inst2._closed
    assert inst2 not in client2._headless_instances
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


def test_client_close_cleans_headless_instance_closed_by_caller() -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
    inst.close()
    assert inst._closed and not inst._exited

    client.close()

    assert inst._exited
    assert launch.terminated >= 1
    assert launch.cleaned == 1
    assert inst not in client._headless_instances


def test_client_owns_pending_headless_instance_after_drop() -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
    inst.close()
    ref = weakref.ref(inst)
    del inst
    gc.collect()

    assert ref() is not None
    client.close()
    assert launch.terminated >= 1
    assert launch.cleaned == 1


def test_headless_context_exit_cleans_after_manual_close() -> None:
    client = Client.local()
    inst = Instance(client, "ABCD2345")
    launch = _FakeLaunch()
    inst._headless = launch
    client._headless_instances.add(inst)
    inst.close()

    inst.__exit__(None, None, None)

    assert inst._exited
    assert launch.terminated >= 1
    assert launch.cleaned == 1
    assert inst not in client._headless_instances
    client.close()


def test_build_environment_always_overrides_all_headless_keys() -> None:
    default = headless._build_environment(
        "ABCD2345",
        label=None,
        runtime=None,
        log_dir=None,
        log_level=None,
        log_max_bytes=None,
        log_code=None,
    )
    assert default == {
        headless.ENV_CODE: "ABCD2345",
        headless.ENV_LABEL: "",
        headless.ENV_RUNTIME: "",
        headless.ENV_LOG_DIR: "",
        headless.ENV_LOG_LEVEL: "",
        headless.ENV_LOG_MAX_BYTES: "",
        headless.ENV_LOG_CODE: "",
    }
    explicit = headless._build_environment(
        "ABCD2345",
        label="lab",
        runtime="/run/user/1",
        log_dir="/tmp/logs",
        log_level="debug",
        log_max_bytes=4096,
        log_code=False,
    )
    assert explicit == {
        headless.ENV_CODE: "ABCD2345",
        headless.ENV_LABEL: "lab",
        headless.ENV_RUNTIME: "/run/user/1",
        headless.ENV_LOG_DIR: "/tmp/logs",
        headless.ENV_LOG_LEVEL: "debug",
        headless.ENV_LOG_MAX_BYTES: "4096",
        headless.ENV_LOG_CODE: "0",
        "SKILL_CONNECT_LOG_CODE": "0",
    }
    enabled = headless._build_environment(
        "ABCD2345",
        label=None,
        runtime=None,
        log_dir=None,
        log_level=None,
        log_max_bytes=None,
        log_code=True,
    )
    assert enabled[headless.ENV_CODE] == "ABCD2345"
    assert enabled[headless.ENV_LOG_CODE] == "1"
    assert enabled["SKILL_CONNECT_LOG_CODE"] == "1"


def test_local_launch_strips_inherited_headless_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name != "posix":
        pytest.skip("local headless launcher uses /bin/sh")
    script = tmp_path / "headless.il"
    script.write_text("; fake\n", encoding="utf-8")
    monkeypatch.setenv(headless.ENV_LABEL, "stale-label")
    command = 'printf "%s\\n" "${SKILL_CONNECT_HEADLESS_LABEL-unset}"; exit 0; # {script}'
    launch = headless._launch_local(
        command,
        script,
        {headless.ENV_CODE: "ABCD2345"},
        str(tmp_path),
    )
    client = Client.local(runtime=tmp_path)
    try:
        launch.proc.wait(timeout=5.0)
        assert launch.read_log_tail(client).strip() == "unset"
    finally:
        launch.terminate(client)
        launch.cleanup(client)
        client.close()


def test_local_wait_ciw_gone_polls_direct_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local()
    instance = Instance(client, "ABCD2345")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.05)"])
    try:
        instance._headless = SimpleNamespace(pid=proc.pid, proc=proc)
        started = time.monotonic()
        instance._wait_ciw_gone(proc.pid, started + 2.0, 2.0)
        assert time.monotonic() - started < 1.5
        assert proc.returncode is not None
    finally:
        instance._headless = None
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        instance.close()
        client.close()


def test_client_close_waits_for_inflight_headless_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    state: dict[str, list[SessionInfo]] = {"items": []}
    _patch_sessions(monkeypatch, state)
    monkeypatch.setattr(Instance, "_load_official_functions", lambda self: ())
    launched = threading.Event()
    release = threading.Event()

    def fake_launch(
        template: str,
        script_path: Path,
        env_vars: dict[str, str],
        cwd: str | None,
    ) -> _FakeLaunch:
        launched.set()
        assert release.wait(5.0)
        state["items"] = [
            SessionInfo(
                code=env_vars[headless.ENV_CODE],
                label="headless",
                pid=1,
                ciw_alive=True,
            )
        ]
        return _FakeLaunch()

    monkeypatch.setattr(headless, "_launch_local", fake_launch)
    exits: list[Instance] = []

    def fake_exit(self: Instance, timeout: float = 30.0) -> None:
        exits.append(self)
        self._exited = True
        self.close()

    monkeypatch.setattr(Instance, "exit", fake_exit)
    result: dict[str, Any] = {}

    def start() -> None:
        try:
            result["instance"] = client.headless("x {script}", startup_timeout=5.0)
        except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
            result["error"] = exc

    start_thread = threading.Thread(target=start)
    start_thread.start()
    assert launched.wait(5.0)
    closed = threading.Event()

    def do_close() -> None:
        client.close()
        closed.set()

    close_thread = threading.Thread(target=do_close)
    close_thread.start()
    time.sleep(0.05)
    assert not closed.is_set()
    release.set()
    start_thread.join(5.0)
    close_thread.join(5.0)
    assert "error" not in result
    assert closed.is_set()
    assert exits == [result["instance"]]
    assert result["instance"]._closed


def test_sessions_until_forwards_deadline_to_remote_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.host("eda-01")
    seen: list[float | None] = []

    def fake_request_list(*, timeout: float = 10.0, deadline: float | None = None) -> list[Any]:
        seen.append(deadline)
        return [{"instance_id": "ABCD2345", "label": "lab", "pid": 1, "ciw_pid": 1}]

    monkeypatch.setattr(client, "_request_list", fake_request_list)
    try:
        sessions = client._sessions_until(123.0)
        assert seen == [123.0]
        assert [session.code for session in sessions] == ["ABCD2345"]
        assert client.sessions[0].code == "ABCD2345"
        assert seen == [123.0, None]
    finally:
        client.close()


def test_wait_for_session_passes_deadline_and_maps_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path)
    launch = _FakeLaunch()
    deadline = time.monotonic() + 0.05
    seen: list[float | None] = []

    def fake_sessions(self: Client, value: float | None = None) -> tuple[SessionInfo, ...]:
        seen.append(value)
        return ()

    monkeypatch.setattr(Client, "_sessions_until", fake_sessions)
    try:
        with pytest.raises(SkillTimeout):
            headless._wait_for_session(client, launch, "ABCD2345", deadline, 0.05)
        assert seen
        assert all(value == deadline for value in seen)

        def timed_out(self: Client, value: float | None = None) -> tuple[SessionInfo, ...]:
            time.sleep(0.02)
            raise TransportError("timed out waiting for LIST_RESULT")

        monkeypatch.setattr(Client, "_sessions_until", timed_out)
        with pytest.raises(SkillTimeout):
            headless._wait_for_session(
                client,
                _FakeLaunch(),
                "ABCD2345",
                time.monotonic() + 0.01,
                0.01,
            )
    finally:
        client.close()
