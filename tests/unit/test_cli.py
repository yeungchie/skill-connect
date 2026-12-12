import json
from pathlib import Path

import pytest

from skill_connect import cli
from skill_connect.cli import CONFIG_NAME, _make_client, _preview, _print_value, _read_config, main
from skill_connect.result import SessionInfo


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


def test_cli_sessions_json_omits_private_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["init", str(tmp_path), "--local"]) == 0
    path = tmp_path / CONFIG_NAME

    class FakeClient:
        def sessions(self) -> list[SessionInfo]:
            return [SessionInfo(code="ABCD2345", label="lab", _client=object())]

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "_make_client", lambda config, profile: FakeClient())
    assert main(["--config", str(path), "sessions", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert payload[0]["code"] == "ABCD2345"
    assert "_client" not in payload[0]
