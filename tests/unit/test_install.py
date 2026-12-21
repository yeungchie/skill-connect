import os
import sys
from pathlib import Path

import pytest

import skill_connect.server as install_module
from skill_connect.server import (
    ASSETS,
    Interpreter,
    _entrypoint_argv,
    _entrypoint_text,
    _modes,
    status,
)


def test_resolve_explicit_interpreter() -> None:
    interpreter = install_module.resolve_interpreter(sys.executable)
    assert interpreter.argv == (sys.executable,)
    assert interpreter.label == sys.executable


def test_resolve_rejects_command_prefix() -> None:
    with pytest.raises(SystemExit, match="not a command"):
        install_module.resolve_interpreter("uv run --python=3.12")


def test_resolve_uv_python_requires_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install_module, "_find_uv", lambda: None)
    with pytest.raises(SystemExit, match="uv was not found"):
        install_module.resolve_interpreter("auto", uv_python="3.12")


def test_resolve_uv_python_conflicts_with_python() -> None:
    with pytest.raises(SystemExit, match="mutually exclusive"):
        install_module.resolve_interpreter(sys.executable, uv_python="3.12")


def test_entrypoint_writes_interpreter_and_group_read() -> None:
    interpreter = Interpreter(
        argv=("/home/u/.local/share/uv/python/cpython-3.12/bin/python3.12",),
        label="uv python 3.12",
    )
    text = _entrypoint_text(interpreter, group_read=True)
    assert "# interpreter: uv python 3.12" in text
    assert "export SKILL_CONNECT_LOG_GROUP_READ=1" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert 'exec /home/u/.local/share/uv/python/cpython-3.12/bin/python3.12 "$@"' in text


def test_entrypoint_disables_bytecode_cache_by_default() -> None:
    interpreter = Interpreter(argv=("/opt/python3.12",), label="python3.12")
    text = _entrypoint_text(interpreter, group_read=True)
    assert "# bytecode cache: disabled" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert "unset PYTHONDONTWRITEBYTECODE" not in text


def test_entrypoint_can_allow_bytecode_cache() -> None:
    interpreter = Interpreter(argv=("/opt/python3.12",), label="python3.12")
    text = _entrypoint_text(interpreter, group_read=True, bytecode_cache=True)
    assert "# bytecode cache: enabled" in text
    assert "unset PYTHONDONTWRITEBYTECODE" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" not in text


def test_entrypoint_supports_uv_command() -> None:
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
    text = _entrypoint_text(interpreter, group_read=False)
    assert "export SKILL_CONNECT_LOG_GROUP_READ=0" in text
    assert ('exec /home/u/.local/bin/uv run --no-project --python 3.12 python "$@"') in text


def test_entrypoint_argv_round_trip() -> None:
    interpreter = Interpreter(
        argv=("/opt/py 3.12/bin/python",),
        label="path with space",
    )
    text = _entrypoint_text(interpreter, group_read=True)
    assert _entrypoint_argv(text) == ["/opt/py 3.12/bin/python"]


def test_toml_template_uses_actual_user_paths(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    runtime = tmp_path / "run" / "skill-connect"
    text = install_module._toml_template(prefix, runtime)
    log_dir = prefix / "logs"
    assert f'log_dir = "{log_dir}"' in text
    assert f'runtime_dir = "{runtime}"' in text


def test_modes_are_group_readable_by_default() -> None:
    assert _modes(True) == (0o750, 0o640, 0o750)


def test_modes_are_private_when_group_read_is_disabled() -> None:
    assert _modes(False) == (0o700, 0o600, 0o700)


def test_ssh_hardening_hint_is_opt_in() -> None:
    parser = install_module.build_parser()
    assert parser.parse_args(["install"]).print_ssh_hardening is False
    assert parser.parse_args(["install", "--print-ssh-hardening"]).print_ssh_hardening is True


def test_bytecode_cache_is_opt_in() -> None:
    parser = install_module.build_parser()
    assert parser.parse_args(["install"]).bytecode_cache is False
    assert parser.parse_args(["install", "--allow-bytecode-cache"]).bytecode_cache is True


def test_install_output_shows_entrypoint_and_load_line(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        install_module,
        "install",
        lambda **kwargs: {
            "prefix": "/home/B/.skill-connect",
            "server_dir": "/home/B/.skill-connect/server",
            "version": "0.1.0",
            "protocol": 1,
            "entrypoint": "/home/B/.skill-connect/server/run-python.sh",
            "interpreter": ["/opt/python3.12"],
            "toml": "/home/B/.skill-connect/server/config.toml",
            "toml_created": False,
            "links": {
                "bash": "/checkout/assets/bash",
                "skill": "/checkout/assets/skill",
            },
            "load": 'SKILL: load("/home/B/.skill-connect/server/skill/load.il")',
        },
    )
    assert install_module.main(["install"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "installed skill-connect 0.1.0 at /home/B/.skill-connect/server"
    assert lines[1] == (
        "entrypoint: /home/B/.skill-connect/server/run-python.sh -> /opt/python3.12"
    )
    assert lines[2] == "bash: /checkout/assets/bash"
    assert lines[3] == "skill: /checkout/assets/skill"
    assert lines[4] == 'SKILL: load("/home/B/.skill-connect/server/skill/load.il")'


def test_path_command_prints_load_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert install_module.main(["path"]) == 0
    line = capsys.readouterr().out.strip()
    assert line == install_module.load_line(Path("~/.skill-connect"))
    assert "server" in line
    assert "skill" in line


def test_path_command_honors_prefix(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert install_module.main(["path", "--prefix", str(tmp_path)]) == 0
    line = capsys.readouterr().out.strip()
    assert line == install_module.load_line(tmp_path)


def test_status_reports_missing_entrypoint(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="run install first"):
        status(tmp_path / ".skill-connect")


def test_status_reads_entrypoint_config_and_links(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    server = prefix / "server"
    server.mkdir(parents=True)
    (server / "run-python.sh").write_text(
        "#!/bin/sh\n"
        "# interpreter: test\n"
        "set -eu\n"
        "export SKILL_CONNECT_LOG_GROUP_READ=1\n"
        'exec /opt/python3.12 "$@"\n',
        encoding="utf-8",
    )
    (server / "config.toml").write_text(
        '[server]\nlog_level = "debug"\n',
        encoding="utf-8",
    )
    (server / "bash").mkdir()
    info = status(prefix)
    assert info["interpreter"] == "/opt/python3.12"
    # 旧版入口没有禁用语句，状态应如实报告为“允许缓存”。
    assert info["bytecode_cache"] is True
    assert info["config"] == {"log_level": "debug"}
    assert info["links"]["bash"].endswith("(not a symlink)")
    assert info["links"]["skill"] == "missing"
    assert info["load"] == install_module.load_line(prefix)


def test_status_reports_disabled_bytecode_cache(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    server = prefix / "server"
    server.mkdir(parents=True)
    (server / "run-python.sh").write_text(
        "#!/bin/sh\n"
        "# interpreter: test\n"
        "set -eu\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        'exec /opt/python3.12 "$@"\n',
        encoding="utf-8",
    )
    assert status(prefix)["bytecode_cache"] is False


@pytest.mark.skipif(os.name == "nt", reason="server-side symlinks are Linux-only")
def test_install_creates_entrypoint_links_and_config(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    result = install_module.install(
        prefix=prefix,
        python=sys.executable,
        group_read=True,
    )
    server = prefix / "server"
    entrypoint = server / "run-python.sh"
    assert entrypoint.is_file()
    text = entrypoint.read_text(encoding="utf-8")
    assert "exec " in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert (server / "config.toml").is_file()
    toml_text = (server / "config.toml").read_text(encoding="utf-8")
    assert str(prefix / "logs") in toml_text
    assert "runtime_dir =" in toml_text
    for name in ("bash", "skill"):
        link = server / name
        assert link.is_symlink()
        assert Path(os.readlink(link)) == (ASSETS / name).resolve()
    assert result["toml_created"] is True
    assert result["load"] == install_module.load_line(prefix)
    assert entrypoint.stat().st_mode & 0o777 == 0o750


@pytest.mark.skipif(os.name == "nt", reason="server-side symlinks are Linux-only")
def test_install_keeps_existing_config(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    server = prefix / "server"
    server.mkdir(parents=True)
    toml_path = server / "config.toml"
    toml_path.write_text('[server]\nlog_level = "warning"\n', encoding="utf-8")
    result = install_module.install(
        prefix=prefix,
        python=sys.executable,
        group_read=False,
    )
    assert result["toml_created"] is False
    assert toml_path.read_text(encoding="utf-8") == '[server]\nlog_level = "warning"\n'
