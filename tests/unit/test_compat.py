import argparse
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from skill_connect._internal import compat as _compat
from skill_connect._internal import run as _run
from skill_connect._internal import toml as _toml


def _parse_flag(arguments: Any) -> Any:
    parser = argparse.ArgumentParser()
    parser.add_argument("--flag", action=_compat._BooleanOptionalAction, default=None)
    return parser.parse_args(arguments).flag


def test_boolean_optional_action_fallback() -> None:
    assert _parse_flag([]) is None
    assert _parse_flag(["--flag"]) is True
    assert _parse_flag(["--no-flag"]) is False


def test_default_encoding_prefers_getencoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_run, "sys", SimpleNamespace(flags=SimpleNamespace(utf8_mode=False)))
    monkeypatch.setattr(
        _run,
        "locale",
        SimpleNamespace(
            getencoding=lambda: "getencoding",
            getpreferredencoding=lambda _: "preferred",
        ),
    )
    assert _run.default_encoding() == "getencoding"


def test_default_encoding_falls_back_without_getencoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_run, "sys", SimpleNamespace(flags=SimpleNamespace(utf8_mode=False)))
    monkeypatch.setattr(
        _run,
        "locale",
        SimpleNamespace(getpreferredencoding=lambda _: "preferred"),
    )
    assert _run.default_encoding() == "preferred"


def test_toml_backend_parses_table() -> None:
    assert _toml.loads("[server]\nlog_level = 'info'\n") == {"server": {"log_level": "info"}}


def test_write_text_lf_writes_lf(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _compat.write_text_lf(path, "a\nb\n")
    assert path.read_bytes() == b"a\nb\n"


@pytest.mark.skipif(sys.version_info >= (3, 11), reason="Python 3.11+ uses stdlib tomllib")
def test_missing_tomli_error_is_actionable() -> None:
    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src")
    completed = subprocess.run(
        [sys.executable, "-S", "-c", "import skill_connect._internal.toml"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode != 0
    assert "requires 'tomli'" in completed.stderr
    assert f"{sys.executable} -m pip install tomli" in completed.stderr


@pytest.mark.parametrize("module", ["skill_connect.agent", "skill_connect.bridge"])
@pytest.mark.skipif(sys.version_info >= (3, 11), reason="Python 3.11+ uses stdlib tomllib")
def test_missing_tomli_entrypoint_prints_single_line(module: str) -> None:
    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src")
    completed = subprocess.run(
        [sys.executable, "-S", "-m", module, "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 2
    assert "Traceback" not in completed.stderr
    assert len(completed.stderr.strip().splitlines()) == 1
    assert "requires 'tomli'" in completed.stderr
    assert f"{sys.executable} -m pip install tomli" in completed.stderr
