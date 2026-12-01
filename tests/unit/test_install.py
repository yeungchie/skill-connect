import os
import sys
from pathlib import Path

import pytest

import skill_connect.server.install as install_module
from skill_connect.server.install import (
    Interpreter,
    _switch_current,
    _write_wrapper,
    resolve_interpreter,
)


def test_resolve_explicit_interpreter() -> None:
    interpreter = resolve_interpreter(sys.executable)
    assert interpreter.argv == (sys.executable,)
    assert interpreter.label == sys.executable


def test_resolve_rejects_command_prefix() -> None:
    with pytest.raises(SystemExit, match="not a command"):
        resolve_interpreter("uv run --python=3.12")


def test_resolve_uv_python_requires_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install_module, "_find_uv", lambda: None)
    with pytest.raises(SystemExit, match="uv was not found"):
        resolve_interpreter("auto", uv_python="3.12")


def test_resolve_uv_python_conflicts_with_python() -> None:
    with pytest.raises(SystemExit, match="mutually exclusive"):
        resolve_interpreter(sys.executable, uv_python="3.12")


def test_wrapper_writes_interpreter_path(tmp_path: Path) -> None:
    interpreter = Interpreter(
        argv=("/home/u/.local/share/uv/python/cpython-3.12/bin/python3.12",),
        label="uv python 3.12",
    )
    path = tmp_path / "run-agent.sh"
    _write_wrapper(path, interpreter, "agent.py")
    text = path.read_text(encoding="utf-8")
    assert (
        'exec /home/u/.local/share/uv/python/cpython-3.12/bin/python3.12 "$DIR/agent.py" "$@"'
    ) in text


def test_wrapper_runs_through_uv(tmp_path: Path) -> None:
    interpreter = Interpreter(
        argv=(
            "/home/u/.local/bin/uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "python",
        ),
        label="uv run --no-project --python 3.12 python",
    )
    path = tmp_path / "run-agent.sh"
    _write_wrapper(path, interpreter, "agent.py")
    text = path.read_text(encoding="utf-8")
    assert (
        'exec /home/u/.local/bin/uv run --no-project --python 3.12 python "$DIR/agent.py" "$@"'
    ) in text


def test_switch_current_points_into_versions(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    version_dir = prefix / "versions" / "0.1.0"
    version_dir.mkdir(parents=True)
    (version_dir / "VERSION").write_text("0.1.0\n", encoding="utf-8")

    mode = _switch_current(prefix, version_dir)

    current = prefix / "current"
    assert (current / "VERSION").read_text(encoding="utf-8") == "0.1.0\n"
    if mode == "symlink":
        assert Path(os.readlink(current)) == Path("versions") / "0.1.0"
