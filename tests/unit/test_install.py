import json
import os
import sys
from pathlib import Path

import pytest

import skill_connect.server.install as install_module
from skill_connect.server.install import (
    Interpreter,
    _modes,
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


def test_modes_are_group_readable_by_default() -> None:
    assert _modes(True) == (0o750, 0o640, 0o750)


def test_modes_are_private_when_group_read_is_disabled() -> None:
    assert _modes(False) == (0o700, 0o600, 0o700)


def test_ssh_hardening_hint_is_opt_in() -> None:
    parser = install_module.build_parser()
    assert parser.parse_args(["install"]).print_ssh_hardening is False
    assert parser.parse_args(["install", "--print-ssh-hardening"]).print_ssh_hardening is True


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (
            "symlink",
            "installed skill-connect 0.1.0 at /tmp/sc/runtime/current -> versions/0.1.0",
        ),
        (
            "copy",
            "installed skill-connect 0.1.0 at /tmp/sc/runtime/current (copy of versions/0.1.0)",
        ),
    ],
)
def test_install_output_shows_current_target(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected: str,
) -> None:
    monkeypatch.setattr(
        install_module,
        "install",
        lambda **kwargs: {
            "prefix": "/tmp/sc",
            "version": "0.1.0",
            "current": mode,
            "current_path": "/tmp/sc/runtime/current",
            "current_target": "versions/0.1.0",
        },
    )
    assert install_module.main(["install"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == expected
    assert lines[1] == 'SKILL: load("/tmp/sc/runtime/current/skill/load.il")'


@pytest.mark.parametrize("group_read", [True, False])
def test_install_records_group_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    group_read: bool,
) -> None:
    monkeypatch.setattr(
        install_module,
        "resolve_interpreter",
        lambda *args, **kwargs: Interpreter(argv=(sys.executable,), label="test"),
    )
    prefix = tmp_path / ".skill-connect"
    result = install_module.install(
        prefix=prefix,
        group_read=group_read,
    )

    assert result["manifest"]["group_read"] is group_read
    assert result["current_target"] == f"versions/{install_module.VERSION}"
    assert result["current_path"].endswith("current")
    manifest = json.loads(
        (prefix / "runtime" / "versions" / install_module.VERSION / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["group_read"] is group_read
    assert manifest["log"]["group_read"] is group_read
    assert "server_log.py" in manifest["files"]
    version_dir = prefix / "runtime" / "versions" / install_module.VERSION
    wrapper = (version_dir / "run-agent.sh").read_text(encoding="utf-8")
    assert f"SKILL_CONNECT_LOG_GROUP_READ={'1' if group_read else '0'}" in wrapper


def test_switch_current_points_into_versions(tmp_path: Path) -> None:
    runtime = tmp_path / ".skill-connect" / "runtime"
    version_dir = runtime / "versions" / "0.1.0"
    version_dir.mkdir(parents=True)
    (version_dir / "VERSION").write_text("0.1.0\n", encoding="utf-8")

    mode = _switch_current(runtime, version_dir)

    current = runtime / "current"
    assert (current / "VERSION").read_text(encoding="utf-8") == "0.1.0\n"
    if mode == "symlink":
        assert Path(os.readlink(current)) == Path("versions") / "0.1.0"
