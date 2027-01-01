from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from skill_connect import __version__, cli
from skill_connect.cli import (
    CONFIG_NAME,
    _make_client,
    _materialize_wire,
    _preview,
    _print_value,
    _read_config,
    main,
)
from skill_connect.client.result import BusyStatus, ErrorInfo, Result, SessionInfo
from skill_connect.errors import SessionGone, TransportError
from skill_connect.values.list import SkillList
from skill_connect.values.table import SkillTable


def test_cli_config_flow(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path), "--host", "eda-01", "--user", "virtuoso-user"]) == 0
    path = tmp_path / CONFIG_NAME
    assert path.is_file()
    assert 'host = "eda-01"' in path.read_text(encoding="utf-8")

    assert main(["--config", str(path), "config", "profile", "list"]) == 0
    assert (
        main(
            [
                "--config",
                str(path),
                "config",
                "profile",
                "add",
                "other",
                "--host",
                "192.0.2.10",
                "--user",
                "virtuoso-user-2",
                "--inline",
                "8192",
                "--chunk",
                "32768",
            ]
        )
        == 0
    )
    assert main(["--config", str(path), "config", "profile", "use", "other"]) == 0
    assert main(["--config", str(path), "config", "instance", "use", "ABCD-2345"]) == 0
    assert main(["--config", str(path), "status"]) == 0

    text = path.read_text(encoding="utf-8")
    assert "[profiles.other]" in text
    assert "inline = 8192" in text
    assert "chunk = 32768" in text
    assert 'host = "192.0.2.10"' in text
    assert 'instance = "ABCD-2345"' in text


def test_cli_rejects_missing_config() -> None:
    assert main(["--config", "does-not-exist.toml", "sessions"]) == 2


def test_cli_local_profile_passes_chunk(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME
    assert (
        main(
            [
                "--config",
                str(path),
                "config",
                "profile",
                "add",
                "local",
                "--local",
                "--chunk",
                "8192",
            ]
        )
        == 0
    )

    client = _make_client(_read_config(path), "local")
    try:
        assert client.chunk == 8192
    finally:
        client.close()


def test_cli_profile_passes_ssh_options(monkeypatch: pytest.MonkeyPatch) -> None:
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    def fake_host(host: str, **kwargs: object) -> object:
        seen["host"] = host
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(
        client_module.Client,
        "host",
        staticmethod(fake_host),
    )
    config = {
        "current": {"profile": "lab"},
        "profiles": {
            "lab": {
                "host": "eda-01",
                "ssh_options": ["-o", "ServerAliveCountMax=30"],
                "server_alive_interval": 30,
            }
        },
    }

    _make_client(config, None)

    assert seen["host"] == "eda-01"
    assert seen["ssh_options"] == ["-o", "ServerAliveCountMax=30"]
    assert seen["server_alive_interval"] == 30


def test_cli_profile_passes_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    def fake_host(host: str, **kwargs: object) -> object:
        seen["host"] = host
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(client_module.Client, "host", staticmethod(fake_host))
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"host": "192.0.2.10", "user": "virtuoso-user"}},
    }

    _make_client(config, None)

    assert seen["host"] == "192.0.2.10"
    assert seen["user"] == "virtuoso-user"


def test_cli_profile_rejects_removed_ssh_alias() -> None:
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"ssh_alias": "eda-01", "host": "192.0.2.10"}},
    }

    with pytest.raises(
        cli.SkillConnectError, match="uses removed 'ssh_alias'; rename it to 'host'"
    ):
        _make_client(config, None)


def test_cli_rejects_non_list_ssh_options() -> None:
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"host": "eda-01", "ssh_options": "-o Foo=bar"}},
    }

    with pytest.raises(cli.SkillConnectError):
        _make_client(config, None)


def test_cli_rejects_negative_server_alive() -> None:
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"host": "eda-01", "server_alive_count_max": -1}},
    }

    with pytest.raises(cli.SkillConnectError):
        _make_client(config, None)


def test_cli_preview_and_output(tmp_path: Path) -> None:
    value = ["x" * 300000, 1]
    text = _preview(value)
    assert text.startswith("list len=2")
    assert len(text) < 600

    output = tmp_path / "result.json"
    _print_value(value, full=True, output=str(output))
    loaded = json.loads(output.read_text(encoding="utf-8"))
    assert loaded[0] == "x" * 300000
    assert loaded[1] == 1


def _prepare_exec_config(tmp_path: Path) -> Path:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME
    assert main(["--config", str(path), "config", "instance", "use", "ABCD2345"]) == 0
    return path


def test_cli_config_profile_remove_and_instance_clear(tmp_path: Path) -> None:
    path = _prepare_exec_config(tmp_path)
    assert main(["--config", str(path), "config", "profile", "add", "tmp", "--local"]) == 0
    config = _read_config(path)
    assert "tmp" in config["profiles"]

    assert main(["--config", str(path), "config", "instance", "clear"]) == 0
    assert _read_config(path)["current"]["instance"] == ""

    assert main(["--config", str(path), "config", "profile", "remove", "tmp"]) == 0
    assert "tmp" not in _read_config(path)["profiles"]


def _patch_exec_result(
    monkeypatch: pytest.MonkeyPatch,
    result: Result | None = None,
    *,
    error: BaseException | None = None,
) -> None:
    class FakeInstance:
        def exec(
            self,
            code: str,
            *,
            timeout: float | None = None,
            queue: bool = True,
        ) -> Result:
            assert code == "x"
            if error is not None:
                raise error
            assert result is not None
            return result

    class FakeClient:
        def instance(self, code: str) -> FakeInstance:
            assert code == "ABCD2345"
            return FakeInstance()

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())


def test_cli_exec_default_prints_pure_string_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    _patch_exec_result(
        monkeypatch,
        Result(status="ok", value="abc", instance="ABCD-2345", request_id="r_1"),
    )
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "x"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "abc\n"
    assert "str len" not in captured.out
    assert captured.err == ""


def test_cli_exec_default_prints_pure_non_string_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    _patch_exec_result(
        monkeypatch,
        Result(status="ok", value=[1, 2], instance="ABCD-2345", request_id="r_1"),
    )
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "x"]) == 0
    assert capsys.readouterr().out == "[1, 2]\n"


def test_cli_exec_verbose_prints_detailed_lines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    _patch_exec_result(
        monkeypatch,
        Result(
            status="ok",
            value=3,
            instance="ABCD-2345",
            request_id="r_1",
            queue_ms=1,
            exec_ms=2,
            transfer_ms=0,
            duration_ms=3,
            executed=True,
            chunked=False,
            retryable=False,
        ),
    )
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "--verbose", "x"]) == 0
    captured = capsys.readouterr()
    assert "str len" not in captured.out
    lines = captured.out.splitlines()
    assert "ok: true" in lines
    assert "status: ok" in lines
    assert "instance: ABCD-2345" in lines
    assert "request_id: r_1" in lines
    assert "queue_ms: 1" in lines
    assert "exec_ms: 2" in lines
    assert "executed: true" in lines
    assert lines[-1] == "value: 3"
    assert "value:" not in lines
    assert captured.err == ""


def test_cli_exec_json_has_stable_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    _patch_exec_result(
        monkeypatch,
        Result(
            status="ok",
            value="abc",
            instance="ABCD-2345",
            request_id="r_1",
            queue_ms=1,
            exec_ms=2,
            transfer_ms=3,
            duration_ms=6,
            executed=True,
            chunked=True,
            retryable=False,
        ),
    )
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "--json", "x"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload == {
        "ok": True,
        "status": "ok",
        "value": "abc",
        "error": None,
        "instance": "ABCD-2345",
        "request_id": "r_1",
        "queue_ms": 1,
        "exec_ms": 2,
        "transfer_ms": 3,
        "duration_ms": 6,
        "executed": True,
        "chunked": True,
        "retryable": False,
    }


@pytest.mark.parametrize("mode", [[], ["--verbose"], ["--json"]])
def test_cli_exec_result_error_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: list[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    result = Result(
        status="error",
        error=ErrorInfo(code="SKILL_ERROR", message="boom", request_id="r_2"),
        instance="ABCD-2345",
        request_id="r_2",
        executed=True,
    )
    _patch_exec_result(monkeypatch, result)
    capsys.readouterr()

    assert main(["--config", str(path), "exec", *mode, "x"]) == 1
    captured = capsys.readouterr()
    if mode == ["--json"]:
        assert captured.err == ""
        payload = json.loads(captured.out)
        assert payload["ok"] is False
        assert payload["status"] == "error"
        assert payload["value"] is None
        assert payload["error"]["code"] == "SKILL_ERROR"
        assert payload["error"]["message"] == "boom"
    elif mode == ["--verbose"]:
        assert captured.out == ""
        assert "ok: false" in captured.err
        assert "error.code: SKILL_ERROR" in captured.err
        assert "error.message: boom" in captured.err
    else:
        assert captured.out == ""
        assert captured.err == "error: boom\n"


def test_cli_exec_pre_exec_error_json_and_verbose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)

    class FailingClient:
        def instance(self, code: str | None = None, *, label: str | None = None) -> object:
            raise TransportError("connection refused")

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FailingClient())
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "--json", "x"]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["status"] == "error"
    assert payload["value"] is None
    assert payload["instance"] == "ABCD2345"
    assert payload["error"]["code"] == "TRANSPORT_ERROR"
    assert payload["error"]["message"] == "connection refused"

    assert main(["--config", str(path), "exec", "--verbose", "x"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "ok: false" in captured.err
    assert "error.code: TRANSPORT_ERROR" in captured.err
    assert "error.message: connection refused" in captured.err


def test_cli_exec_output_file_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    _patch_exec_result(
        monkeypatch,
        Result(status="ok", value="abc", instance="ABCD-2345", request_id="r_1"),
    )
    raw_output = tmp_path / "raw.txt"
    capsys.readouterr()

    assert main(["--config", str(path), "exec", "--output", str(raw_output), "x"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "wrote " in captured.err
    assert raw_output.read_text(encoding="utf-8") == "abc"

    json_output = tmp_path / "result.json"
    assert (
        main(
            [
                "--config",
                str(path),
                "exec",
                "--json",
                "--output",
                str(json_output),
                "x",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "wrote " in captured.err
    assert json.loads(json_output.read_text(encoding="utf-8"))["value"] == "abc"


@pytest.mark.parametrize("mode", [[], ["--verbose"], ["--json"]])
def test_cli_exec_materializes_live_result_before_closing_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: list[str],
) -> None:
    path = _prepare_exec_config(tmp_path)
    closed = False
    remote_reads = 0

    class FakeLiveInstance:
        def _op(self, op: str, args: tuple[object, ...] = (), **_kwargs: object) -> object:
            nonlocal remote_reads
            if closed:
                raise SessionGone("instance is closed")
            remote_reads += 1
            if op == "list_len":
                return 3
            if op == "list_get":
                return [1, 2, 3][int(args[0])]
            if op == "list_slice":
                return [1, 2, 3][slice(*args)]
            raise AssertionError(op)

        def _release(self, _ref: str, flush: bool = True) -> None:
            assert flush

    class FakeInstance:
        def exec(
            self,
            code: str,
            *,
            timeout: float | None = None,
            queue: bool = True,
        ) -> Result:
            assert code == "x"
            return Result(
                status="ok",
                value=SkillList(FakeLiveInstance(), ref_id="r_live"),
                instance="ABCD-2345",
                request_id="r_1",
            )

    class FakeClient:
        def instance(self, code: str) -> FakeInstance:
            assert code == "ABCD2345"
            return FakeInstance()

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    capsys.readouterr()

    assert main(["--config", str(path), "exec", *mode, "x"]) == 0
    captured = capsys.readouterr()
    assert closed is True
    assert remote_reads > 0
    if mode == ["--json"]:
        assert captured.err == ""
        assert json.loads(captured.out)["value"] == [1, 2, 3]
    elif mode == ["--verbose"]:
        assert captured.err == ""
        assert captured.out.splitlines()[-1] == "value: [1, 2, 3]"
    else:
        assert captured.out == "[1, 2, 3]\n"
        assert captured.err == ""


def test_cli_exec_without_config_uses_host_and_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    calls: dict[str, object] = {}

    class FakeInstance:
        def exec(
            self,
            skill_code: str,
            *,
            timeout: float | None,
            queue: bool,
        ) -> Result:
            calls["skill_code"] = skill_code
            calls["timeout"] = timeout
            calls["queue"] = queue
            return Result(status="ok", value="native", instance="ABCD-2345", request_id="r_1")

    class FakeClient:
        def instance(self, code: str | None = None, *, label: str | None = None) -> FakeInstance:
            calls["instance_code"] = code
            calls["instance_label"] = label
            return FakeInstance()

        def close(self) -> None:
            calls["closed"] = True

    fake_client = FakeClient()

    def fake_host(host: str, **kwargs: object) -> FakeClient:
        calls["host"] = host
        calls["host_kwargs"] = kwargs
        return fake_client

    monkeypatch.setattr(client_module.Client, "host", staticmethod(fake_host))
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )

    assert (
        main(
            [
                "exec",
                "--host",
                "eda-01",
                "--user",
                "virtuoso-user",
                "--code",
                "ABCD-2345",
                "1 + 2",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == "native\n"
    assert captured.err == ""
    assert calls["host"] == "eda-01"
    assert calls["host_kwargs"] == {"user": "virtuoso-user"}
    assert calls["instance_code"] == "ABCD-2345"
    assert calls["instance_label"] is None
    assert calls["skill_code"] == "1 + 2"
    assert calls["timeout"] is None
    assert calls["closed"] is True


def test_cli_exec_without_config_uses_host_and_label(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    calls: dict[str, object] = {}

    class FakeInstance:
        def exec(self, skill_code: str, *, timeout: float, queue: bool) -> Result:
            return Result(status="ok", value=7, instance="ABCD-2345", request_id="r_1")

    class FakeClient:
        def instance(self, code: str | None = None, *, label: str | None = None) -> FakeInstance:
            calls["instance_code"] = code
            calls["instance_label"] = label
            return FakeInstance()

        def close(self) -> None:
            calls["closed"] = True

    def fake_host(host: str, **kwargs: object) -> FakeClient:
        calls["host"] = host
        calls["host_kwargs"] = kwargs
        return FakeClient()

    monkeypatch.setattr(client_module.Client, "host", staticmethod(fake_host))

    assert (
        main(
            [
                "exec",
                "--host",
                "192.0.2.10",
                "--user",
                "virtuoso-user",
                "--label",
                "main#123",
                "1 + 2",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == "7\n"
    assert calls["host"] == "192.0.2.10"
    assert calls["host_kwargs"] == {"user": "virtuoso-user"}
    assert calls["instance_code"] is None
    assert calls["instance_label"] == "main#123"
    assert calls["closed"] is True


def test_cli_sessions_without_config_uses_host(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    class FakeClient:
        client_version = "0.2.0"
        bridge_version = "0.3.0"

        @property
        def sessions(self) -> tuple[SessionInfo, ...]:
            return (
                SessionInfo(
                    code="ABCD2345",
                    label="main#1",
                    workdir="/work",
                    origin="headless_gui",
                ),
            )

        def close(self) -> None:
            seen["closed"] = True

    def fake_host(host: str, **kwargs: object) -> FakeClient:
        seen["host"] = host
        seen["kwargs"] = kwargs
        return FakeClient()

    monkeypatch.setattr(client_module.Client, "host", staticmethod(fake_host))
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )

    assert main(["sessions", "--host", "eda-01", "--user", "virtuoso-user", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["code"] == "ABCD2345"
    assert payload[0]["origin"] == "headless_gui"
    assert payload[0]["client_version"] == "0.2.0"
    assert payload[0]["bridge_version"] == "0.3.0"
    assert seen["host"] == "eda-01"
    assert seen["kwargs"] == {"user": "virtuoso-user"}
    assert seen["closed"] is True


def test_cli_sessions_without_config_uses_local(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    class FakeClient:
        @property
        def sessions(self) -> tuple[SessionInfo, ...]:
            return (SessionInfo(code="ABCD2345", label="main#1", workdir="/work"),)

        def close(self) -> None:
            seen["closed"] = True

    def fake_local() -> FakeClient:
        seen["local"] = True
        return FakeClient()

    monkeypatch.setattr(client_module.Client, "local", staticmethod(fake_local))
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )

    assert main(["sessions", "--local", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["code"] == "ABCD2345"
    assert payload[0]["client_version"] == __version__
    assert payload[0]["bridge_version"] is None
    assert seen == {"local": True, "closed": True}


def test_cli_exec_without_config_uses_local_and_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    calls: dict[str, object] = {}

    class FakeInstance:
        def exec(
            self,
            skill_code: str,
            *,
            timeout: float | None,
            queue: bool,
        ) -> Result:
            calls["skill_code"] = skill_code
            calls["timeout"] = timeout
            calls["queue"] = queue
            return Result(status="ok", value="native", instance="ABCD-2345", request_id="r_1")

    class FakeClient:
        def instance(self, code: str | None = None, *, label: str | None = None) -> FakeInstance:
            calls["instance_code"] = code
            calls["instance_label"] = label
            return FakeInstance()

        def close(self) -> None:
            calls["closed"] = True

    def fake_local() -> FakeClient:
        calls["local"] = True
        return FakeClient()

    monkeypatch.setattr(client_module.Client, "local", staticmethod(fake_local))
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )

    assert main(["exec", "--local", "--code", "ABCD-2345", "1 + 2"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "native\n"
    assert captured.err == ""
    assert calls["local"] is True
    assert calls["instance_code"] == "ABCD-2345"
    assert calls["instance_label"] is None
    assert calls["skill_code"] == "1 + 2"
    assert calls["timeout"] is None
    assert calls["closed"] is True

    assert (
        main(
            [
                "exec",
                "--local",
                "--code",
                "ABCD-2345",
                "--timeout",
                "12.5",
                "1 + 2",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert calls["timeout"] == 12.5


def test_cli_local_and_host_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["sessions", "--host", "eda-01", "--local"])
    assert excinfo.value.code == 2


def test_cli_local_rejects_user(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["sessions", "--local", "--user", "virtuoso-user"]) == 2
    assert "--user cannot be used with --local" in capsys.readouterr().err


def test_cli_busy_without_config_uses_host_and_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    class FakeInstance:
        def busy(self, timeout: float = 1.0) -> BusyStatus:
            seen["timeout"] = timeout
            return BusyStatus(state="idle", queue_depth=0)

    class FakeClient:
        def instance(self, code: str | None = None, *, label: str | None = None) -> FakeInstance:
            seen["code"] = code
            seen["label"] = label
            return FakeInstance()

        def close(self) -> None:
            seen["closed"] = True

    monkeypatch.setattr(
        client_module.Client,
        "host",
        staticmethod(lambda host, **kwargs: FakeClient()),
    )

    assert (
        main(
            [
                "busy",
                "--host",
                "192.0.2.10",
                "--user",
                "virtuoso-user",
                "--code",
                "ABCD-2345",
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "idle"
    assert seen["code"] == "ABCD-2345"
    assert seen["label"] is None
    assert seen["closed"] is True


def test_cli_status_shows_local_config_without_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["init", str(tmp_path), "--host", "eda-01", "--user", "virtuoso-user"]) == 0
    path = tmp_path / CONFIG_NAME
    assert main(["--config", str(path), "config", "instance", "use", "ABCD-2345"]) == 0
    monkeypatch.setattr(
        cli,
        "_resolve_client",
        lambda args: (_ for _ in ()).throw(AssertionError("status must not connect")),
    )
    capsys.readouterr()

    assert main(["--config", str(path), "status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"config: {path}",
        "profile: default",
        "host: eda-01",
        "user: virtuoso-user",
        "instance: ABCD-2345",
    ]


def test_cli_status_json_uses_profile_override(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["init", str(tmp_path), "--host", "eda-01", "--user", "virtuoso-user"]) == 0
    path = tmp_path / CONFIG_NAME
    assert (
        main(
            [
                "--config",
                str(path),
                "config",
                "profile",
                "add",
                "other",
                "--host",
                "192.0.2.10",
                "--user",
                "virtuoso-user-2",
            ]
        )
        == 0
    )
    assert main(["--config", str(path), "config", "instance", "use", "ABCD-2345"]) == 0
    capsys.readouterr()

    assert main(["--config", str(path), "--profile", "other", "status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "config": str(path),
        "profile": "other",
        "host": "192.0.2.10",
        "user": "virtuoso-user-2",
        "instance": "ABCD-2345",
    }


def test_cli_status_reports_missing_config(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--config", "does-not-exist.toml", "status"]) == 1
    assert capsys.readouterr().out == f"{CONFIG_NAME}: not found\n"


def test_cli_user_without_explicit_target_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )
    assert main(["exec", "--user", "virtuoso-user", "--code", "ABCD2345", "x"]) == 2
    assert "--user requires --host" in capsys.readouterr().err


def test_cli_materializes_live_lists_tables_and_cycles() -> None:
    class FakeInstance:
        def __init__(self) -> None:
            self.items: list[object] = []

        def _op(self, op: str, args: tuple[object, ...] = (), **_kwargs: object) -> object:
            if op == "list_len":
                return len(self.items)
            if op == "list_slice":
                return self.items[slice(*args)]
            if op == "list_get":
                return self.items[int(args[0])]
            raise AssertionError(op)

        def _release(self, _ref: str, flush: bool = True) -> None:
            assert flush

    instance = FakeInstance()
    live = SkillList(instance, ref_id="r_1")
    instance.items = [live, 1]

    assert _materialize_wire(live) == ["<cycle>", 1]
    assert _materialize_wire(SkillTable([("a", 1)])) == {"$t": "table", "v": [["a", 1]]}


def test_cli_sessions_json_omits_private_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME

    class FakeClient:
        @property
        def sessions(self) -> tuple[SessionInfo, ...]:
            return (SessionInfo(code="ABCD2345", label="lab", _client=object()),)

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    assert main(["--config", str(path), "sessions", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert payload[0]["code"] == "ABCD2345"
    assert "_client" not in payload[0]


def _prepare_run_config(tmp_path: Path) -> Path:
    assert main(["init", str(tmp_path), "--local"]) == 0
    return tmp_path / CONFIG_NAME


def test_cli_run_executes_command_and_returns_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_run_config(tmp_path)
    calls: dict[str, object] = {}

    class FakeClient:
        def run(self, args: object, **kwargs: object) -> subprocess.CompletedProcess:
            calls["args"] = args
            calls["kwargs"] = kwargs
            return subprocess.CompletedProcess(args, 7, b"out\n", b"err\n")

        def close(self) -> None:
            calls["closed"] = True

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    capsys.readouterr()

    assert main(["--config", str(path), "run", "echo", "-n", "hi"]) == 7
    captured = capsys.readouterr()
    assert captured.out == "out\n"
    assert captured.err == "err\n"
    assert calls["args"] == ["echo", "-n", "hi"]
    assert calls["kwargs"] == {
        "timeout": None,
        "text": None,
        "encoding": None,
        "errors": None,
        "cwd": None,
        "shell": False,
    }
    assert calls["closed"] is True


def test_cli_run_without_config_uses_local(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from skill_connect.client import core as client_module

    calls: dict[str, object] = {}

    class FakeClient:
        def run(self, args: object, **kwargs: object) -> subprocess.CompletedProcess:
            calls["args"] = args
            calls["kwargs"] = kwargs
            return subprocess.CompletedProcess(args, 0, b"ok\n", b"")

        def close(self) -> None:
            calls["closed"] = True

    monkeypatch.setattr(
        client_module.Client,
        "local",
        staticmethod(lambda: FakeClient()),
    )
    monkeypatch.setattr(
        cli,
        "_config_path",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("config should not be read")),
    )

    assert main(["run", "--local", "echo", "hi"]) == 0
    assert capsys.readouterr().out == "ok\n"
    assert calls["args"] == ["echo", "hi"]
    assert calls["closed"] is True


def test_cli_run_shell_and_text_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_run_config(tmp_path)
    calls: dict[str, object] = {}

    class FakeClient:
        def run(self, args: object, **kwargs: object) -> subprocess.CompletedProcess:
            calls["args"] = args
            calls["kwargs"] = kwargs
            return subprocess.CompletedProcess(args, 0, "ok\n", "warn\n")

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    capsys.readouterr()

    assert (
        main(
            [
                "--config",
                str(path),
                "run",
                "--shell",
                "--text",
                "--timeout",
                "2.5",
                "--encoding",
                "utf-8",
                "--errors",
                "replace",
                "--cwd",
                "/tmp",
                "--",
                "echo hi",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == "ok\n"
    assert captured.err == "warn\n"
    assert calls["args"] == "echo hi"
    assert calls["kwargs"] == {
        "timeout": 2.5,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": "/tmp",
        "shell": True,
    }


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["run"], "run requires a command"),
        (["run", "--shell", "echo", "hi"], "--shell expects a single command string"),
    ],
)
def test_cli_run_validates_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    path = _prepare_run_config(tmp_path)
    monkeypatch.setattr(
        cli,
        "_make_client",
        lambda config, profile: (_ for _ in ()).throw(
            AssertionError("client should not be created")
        ),
    )
    capsys.readouterr()

    assert main(["--config", str(path), *argv]) == 2
    assert message in capsys.readouterr().err


def test_cli_run_timeout_preserves_partial_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_run_config(tmp_path)

    class FakeClient:
        def run(self, args: object, **kwargs: object) -> subprocess.CompletedProcess:
            raise subprocess.TimeoutExpired(args, 1.5, output=b"partial", stderr=b"warning\n")

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    capsys.readouterr()

    assert main(["--config", str(path), "run", "--timeout", "1.5", "sleep", "10"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "partial"
    assert captured.err == "warning\nskill-connect: command timed out after 1.5 seconds\n"


def test_cli_run_reports_start_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_run_config(tmp_path)

    class FakeClient:
        def run(self, args: object, **kwargs: object) -> subprocess.CompletedProcess:
            raise FileNotFoundError(2, "No such file or directory", "missing")

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    capsys.readouterr()

    assert main(["--config", str(path), "run", "missing"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "skill-connect:" in captured.err
    assert "missing" in captured.err


def test_cli_run_local_process_passes_output_and_exit_code(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _prepare_run_config(tmp_path)
    capsys.readouterr()

    code = (
        "import sys; "
        "sys.stdout.buffer.write(b'ok\\n'); "
        "sys.stderr.buffer.write(b'bad\\n'); "
        "sys.exit(3)"
    )
    assert main(["--config", str(path), "run", sys.executable, "-c", code]) == 3
    captured = capsys.readouterr()
    assert captured.out == "ok\n"
    assert captured.err == "bad\n"
