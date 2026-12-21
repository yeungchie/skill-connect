from __future__ import annotations

from collections.abc import Callable

import pytest

from skill_connect import cli, server
from skill_connect.agent import core as agent_core
from skill_connect.bridge import core as bridge_core
from skill_connect.i18n import TEXTS, detect_language


def _cli_help(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> str:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 0
    return capsys.readouterr().out


def test_i18n_tables_have_matching_nonempty_keys() -> None:
    assert TEXTS["en"].keys() == TEXTS["zh"].keys()
    assert all(TEXTS["en"].values())
    assert all(TEXTS["zh"].values())


def test_help_language_from_lang_chinese(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    assert detect_language() == "zh"
    out = _cli_help(capsys, ["-h"])
    assert "用法:" in out
    assert "连接 SKILL 实例并执行命令。" in out
    assert "选项" in out
    assert "Usage:" not in out


def test_help_language_from_lang_english(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert detect_language() == "en"
    out = _cli_help(capsys, ["-h"])
    assert "Usage:" in out
    assert "Connect to SKILL instances and run commands." in out
    assert "Options" in out
    assert "用法:" not in out


def test_help_language_ignores_other_locale_variables(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    monkeypatch.setenv("LC_MESSAGES", "zh_CN.UTF-8")
    monkeypatch.setenv("LANGUAGE", "zh_CN")
    monkeypatch.setenv("SKILL_CONNECT_LANG", "zh")
    out = _cli_help(capsys, ["-h"])
    assert "Usage:" in out
    assert "用法:" not in out


@pytest.mark.parametrize("value", ["", "C"])
def test_help_language_defaults_to_english(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    monkeypatch.setenv("LANG", value)
    out = _cli_help(capsys, ["-h"])
    assert "Usage:" in out
    assert "用法:" not in out


def test_forced_language_flags(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    out = _cli_help(capsys, ["--zh", "-h"])
    assert "用法:" in out
    assert "强制显示中文帮助。" in out

    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    out = _cli_help(capsys, ["--en", "-h"])
    assert "Usage:" in out
    assert "Force English help." in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--zh", "exec", "-h"],
        ["exec", "--zh", "-h"],
        ["--zh", "config", "profile", "add", "-h"],
    ],
)
def test_language_flag_localizes_subcommand_help_from_any_position(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    out = _cli_help(capsys, argv)
    assert "用法:" in out
    assert "选项" in out
    assert "Usage:" not in out


def test_forced_language_flags_are_mutually_exclusive(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--zh", "--en", "-h"])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc:
        cli.main(["--zh", "exec", "--en", "1 + 1"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "用法:" in captured.err
    assert "错误:" in captured.err


def test_english_help_remains_default_for_subcommands(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    out = _cli_help(capsys, ["exec", "-h"])
    assert "Usage: skill-connect exec" in out
    assert "Options:" in out
    assert "用法:" not in out


@pytest.mark.parametrize(
    ("main_func", "usage_prefix"),
    [
        (server.main, "Usage: python -m skill_connect.server"),
        (agent_core.main, "Usage:"),
        (bridge_core.main, "Usage:"),
    ],
)
def test_other_clis_adapt_help_language(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    main_func: Callable[[list[str] | None], int],
    usage_prefix: str,
) -> None:
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    with pytest.raises(SystemExit) as exc:
        main_func(["-h"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert usage_prefix.replace("Usage:", "用法:") in out
    assert "选项" in out
