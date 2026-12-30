from pathlib import Path

import pytest

from skill_connect.server import config as server_config


def test_load_missing_file_returns_empty(tmp_path: Path) -> None:
    assert server_config.load(tmp_path / "missing.toml") == {}


def test_load_reads_server_section(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[server]\nlog_level = "debug"\nlog_max_bytes = 1024\n',
        encoding="utf-8",
    )
    assert server_config.load(path) == {"log_level": "debug", "log_max_bytes": 1024}


def test_load_reports_bad_toml(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[server\n", encoding="utf-8")
    assert server_config.load(path) == {}
    assert "cannot parse" in capsys.readouterr().err


def test_pick_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILL_CONNECT_LOG_LEVEL", "warning")
    assert server_config.pick("debug", "SKILL_CONNECT_LOG_LEVEL", "info") == "debug"
    assert server_config.pick(None, "SKILL_CONNECT_LOG_LEVEL", "info") is None
    monkeypatch.delenv("SKILL_CONNECT_LOG_LEVEL")
    assert server_config.pick(None, "SKILL_CONNECT_LOG_LEVEL", "info") == "info"


def test_config_path_uses_fixed_home_and_explicit_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKILL_CONNECT_HOME", str(tmp_path))
    assert server_config.home() == Path("~/.skill-connect").expanduser()
    assert server_config.config_path() == (
        Path("~/.skill-connect").expanduser() / "server" / "config.toml"
    )
    explicit = tmp_path / "custom.toml"
    monkeypatch.setenv("SKILL_CONNECT_SERVER_TOML", str(explicit))
    assert server_config.config_path() == explicit


def test_config_path_uses_test_server_home_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SKILL_CONNECT_SERVER_TOML", raising=False)
    monkeypatch.setenv("SKILL_CONNECT_HOME", str(tmp_path / "ignored"))
    marker = tmp_path / "server-home"
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(marker))
    assert server_config.home() == marker
    assert server_config.config_path() == marker / "server" / "config.toml"

    explicit = tmp_path / "explicit.toml"
    monkeypatch.setenv("SKILL_CONNECT_SERVER_TOML", str(explicit))
    assert server_config.config_path() == explicit
