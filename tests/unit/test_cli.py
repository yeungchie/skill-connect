import json
from pathlib import Path

import pytest

from skill_connect import cli
from skill_connect.cli import (
    CONFIG_NAME,
    _make_client,
    _materialize_wire,
    _preview,
    _print_value,
    _read_config,
    main,
)
from skill_connect.result import SessionInfo
from skill_connect.values.list import SkillList
from skill_connect.values.table import SkillTable


def test_cli_config_flow(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path), "--alias", "eda-01", "--user", "B"]) == 0
    path = tmp_path / CONFIG_NAME
    assert path.is_file()
    assert 'alias = "eda-01"' in path.read_text(encoding="utf-8")

    assert main(["--config", str(path), "server", "list"]) == 0
    assert (
        main(
            [
                "--config",
                str(path),
                "server",
                "add",
                "other",
                "--hostname",
                "192.0.2.10",
                "--user",
                "C",
                "--inline",
                "8192",
                "--chunk",
                "32768",
            ]
        )
        == 0
    )
    assert main(["--config", str(path), "server", "use", "other"]) == 0
    assert main(["--config", str(path), "instance", "use", "ABCD-2345"]) == 0
    assert main(["--config", str(path), "status"]) == 0

    text = path.read_text(encoding="utf-8")
    assert "[profiles.other]" in text
    assert "inline = 8192" in text
    assert "chunk = 32768" in text
    assert 'hostname = "192.0.2.10"' in text
    assert 'instance = "ABCD-2345"' in text


def test_cli_rejects_missing_config() -> None:
    assert main(["--config", "does-not-exist.toml", "sessions"]) == 2


def test_cli_local_profile_passes_chunk(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME
    assert (
        main(["--config", str(path), "server", "add", "local", "--local", "--chunk", "8192"]) == 0
    )

    client = _make_client(_read_config(path), "local")
    try:
        assert client.chunk == 8192
    finally:
        client.close()


def test_cli_profile_passes_ssh_options(monkeypatch: pytest.MonkeyPatch) -> None:
    from skill_connect import client as client_module

    seen: dict[str, object] = {}

    def fake_by_alias(alias: str, **kwargs: object) -> object:
        seen["alias"] = alias
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(
        client_module.Client,
        "by_alias",
        staticmethod(fake_by_alias),
    )
    config = {
        "current": {"profile": "lab"},
        "profiles": {
            "lab": {
                "alias": "eda-01",
                "ssh_options": ["-o", "ServerAliveCountMax=30"],
                "server_alive_interval": 30,
            }
        },
    }

    _make_client(config, None)

    assert seen["alias"] == "eda-01"
    assert seen["ssh_options"] == ["-o", "ServerAliveCountMax=30"]
    assert seen["server_alive_interval"] == 30


def test_cli_rejects_non_list_ssh_options() -> None:
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"alias": "eda-01", "ssh_options": "-o Foo=bar"}},
    }

    with pytest.raises(cli.SkillConnectError):
        _make_client(config, None)


def test_cli_rejects_negative_server_alive() -> None:
    config = {
        "current": {"profile": "lab"},
        "profiles": {"lab": {"alias": "eda-01", "server_alive_count_max": -1}},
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


def test_cli_materializes_live_lists_tables_and_cycles() -> None:
    class FakeInstance:
        def __init__(self) -> None:
            self.items: list[object] = []

        def _op(self, op: str, args: tuple[object, ...] = (), **_kwargs: object) -> object:
            if op == "list_len":
                return len(self.items)
            if op == "list_slice":
                start, stop, step = (int(item) for item in args)
                return self.items[start:stop:step]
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


@pytest.mark.parametrize(
    ("sessions_result", "expected_live", "expected_status"),
    [
        ([SessionInfo(code="ABCD2345")], "alive", 0),
        ([SessionInfo(code="ZZZZ9999")], "missing", 0),
        (RuntimeError("connection refused"), "unreachable", 1),
    ],
)
def test_cli_status_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sessions_result: object,
    expected_live: str,
    expected_status: int,
) -> None:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME
    assert main(["--config", str(path), "instance", "use", "ABCD2345"]) == 0

    class FakeClient:
        @property
        def sessions(self) -> tuple[SessionInfo, ...]:
            if isinstance(sessions_result, Exception):
                raise sessions_result
            return tuple(sessions_result)  # type: ignore[arg-type]

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())

    assert main(["--config", str(path), "status", "--live", "--json"]) == expected_status
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert payload["live"] == expected_live
