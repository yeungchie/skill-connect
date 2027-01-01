import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

import skill_connect
from skill_connect.server import cli as install_module
from skill_connect.server.cli import (
    ASSETS,
    _entrypoint_argv,
    _entrypoint_text,
    _modes,
    status,
)


def _unset_names(text: str) -> set:
    names = set()
    for line in text.splitlines():
        if line.startswith("unset "):
            names.update(line.split()[1:])
    return names


def test_entrypoint_writes_interpreter_and_group_read() -> None:
    executable = "/home/u/.local/share/uv/python/cpython-3.12/bin/python3.12"
    text = _entrypoint_text(executable, ["/home/u/src"], group_read=True)
    assert f"# interpreter: {executable}" in text
    assert "export SKILL_CONNECT_LOG_GROUP_READ=1" in text
    assert "export PYTHONSAFEPATH=1" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert f'exec {executable} "$@"' in text


def test_entrypoint_captures_python_path_without_inheriting_existing() -> None:
    text = _entrypoint_text("/opt/python3.12", ["/home/u/pkg one", "/opt/site"], group_read=True)
    assert "PYTHONPATH='/home/u/pkg one:/opt/site'" in text
    assert "${PYTHONPATH" not in text
    assert "export PYTHONPATH" in text
    assert "PYTHONPATH" in _unset_names(text)


def test_entrypoint_disables_bytecode_cache_by_default() -> None:
    text = _entrypoint_text("/opt/python3.12", ["/opt/site"], group_read=True)
    assert "# bytecode cache: disabled" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert "PYTHONDONTWRITEBYTECODE" in _unset_names(text)


def test_entrypoint_can_allow_bytecode_cache() -> None:
    text = _entrypoint_text(
        "/opt/python3.12",
        ["/opt/site"],
        group_read=True,
        bytecode_cache=True,
    )
    assert "# bytecode cache: enabled" in text
    assert "PYTHONDONTWRITEBYTECODE" in _unset_names(text)
    assert "export PYTHONDONTWRITEBYTECODE=1" not in text


def test_entrypoint_clears_inherited_python_environment_only() -> None:
    text = _entrypoint_text("/opt/python3.12", ["/opt/site"], group_read=True)
    unset = _unset_names(text)
    for name in (
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSAFEPATH",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "PYTHONNOUSERSITE",
        "PYTHONOPTIMIZE",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "PYTHONDEVMODE",
        "PYTHONDONTWRITEBYTECODE",
    ):
        assert name in unset
    for name in ("HOME", "PATH", "LANG", "USER", "SKILL_CONNECT_RUNTIME_DIR"):
        assert name not in unset


def test_entrypoint_supports_group_read_disabled() -> None:
    text = _entrypoint_text("/opt/python3.12", ["/opt/site"], group_read=False)
    assert "export SKILL_CONNECT_LOG_GROUP_READ=0" in text
    assert 'exec /opt/python3.12 "$@"' in text


def test_entrypoint_argv_round_trip() -> None:
    text = _entrypoint_text("/opt/py 3.12/bin/python", ["/opt/site"], group_read=True)
    assert _entrypoint_argv(text) == ["/opt/py 3.12/bin/python"]


def test_snapshot_sys_path_normalizes_and_keeps_package_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extra = tmp_path / "extra"
    duplicated = tmp_path / "extra" / ".." / "extra"
    monkeypatch.setattr(
        install_module.sys,
        "path",
        [str(extra), "", str(duplicated), "relative-dir"],
    )
    monkeypatch.chdir(tmp_path)
    captured = install_module._snapshot_sys_path()
    assert captured == [
        str(extra),
        str(tmp_path),
        str(tmp_path / "relative-dir"),
        str(Path(install_module.__file__).resolve().parents[2]),
    ]


def test_install_cli_removed_interpreter_options() -> None:
    parser = install_module.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["install", "--python", sys.executable])
    with pytest.raises(SystemExit):
        parser.parse_args(["install", "--uv-python", "3.12"])
    help_text = parser.format_help()
    assert "--python" not in help_text
    assert "--uv-python" not in help_text


def test_server_cli_rejects_prefix_option() -> None:
    parser = install_module.build_parser()
    for argv in (
        ["install", "--prefix", "/tmp/skill-connect"],
        ["status", "--prefix", "/tmp/skill-connect"],
        ["path", "--prefix", "/tmp/skill-connect"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
    assert "--prefix" not in parser.format_help()


def test_toml_template_uses_actual_user_paths(tmp_path: Path) -> None:
    prefix = tmp_path / ".skill-connect"
    runtime = tmp_path / "run" / "skill-connect"
    text = install_module._toml_template(prefix, runtime)
    log_dir = prefix / "logs"
    assert f'log_dir = "{log_dir}"' in text
    assert f'runtime_dir = "{runtime}"' in text
    assert "\nx11_actions = false\n" in text
    assert "# x11_actions = false" not in text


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
            "prefix": "/home/virtuoso-user/.skill-connect",
            "server_dir": "/home/virtuoso-user/.skill-connect/server",
            "version": "0.1.0",
            "protocol": 1,
            "entrypoint": "/home/virtuoso-user/.skill-connect/server/run-python.sh",
            "interpreter": "/opt/python3.12",
            "toml": "/home/virtuoso-user/.skill-connect/server/config.toml",
            "toml_created": False,
            "skill": "/home/virtuoso-user/.skill-connect/server/skill/load.il",
            "headless": "/home/virtuoso-user/.skill-connect/server/skill/headless.il",
            "headless_gui": "/home/virtuoso-user/.skill-connect/server/skill/headless_gui.il",
            "virtual_gui": "/home/virtuoso-user/.skill-connect/server/run-virtual-gui.sh",
            "load": 'SKILL: load("/home/virtuoso-user/.skill-connect/server/skill/load.il")',
        },
    )
    assert install_module.main(["install"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "installed skill-connect 0.1.0 at /home/virtuoso-user/.skill-connect/server"
    assert lines[1] == (
        "entrypoint: /home/virtuoso-user/.skill-connect/server/run-python.sh -> /opt/python3.12"
    )
    assert lines[2] == "skill: /home/virtuoso-user/.skill-connect/server/skill/load.il"
    assert lines[3] == "headless: /home/virtuoso-user/.skill-connect/server/skill/headless.il"
    assert lines[4] == (
        "headless-gui: /home/virtuoso-user/.skill-connect/server/skill/headless_gui.il"
    )
    assert lines[5] == "virtual-gui: /home/virtuoso-user/.skill-connect/server/run-virtual-gui.sh"
    assert lines[6] == ('SKILL: load("/home/virtuoso-user/.skill-connect/server/skill/load.il")')


def test_install_ssh_hardening_hint_uses_run_python(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        install_module,
        "install",
        lambda **kwargs: {
            "prefix": "/home/virtuoso-user/.skill-connect",
            "server_dir": "/home/virtuoso-user/.skill-connect/server",
            "version": "0.1.0",
            "protocol": 1,
            "entrypoint": "/home/virtuoso-user/.skill-connect/server/run-python.sh",
            "interpreter": "/opt/python3.12",
            "toml": "/home/virtuoso-user/.skill-connect/server/config.toml",
            "toml_created": False,
            "skill": "/home/virtuoso-user/.skill-connect/server/skill/load.il",
            "headless": "/home/virtuoso-user/.skill-connect/server/skill/headless.il",
            "headless_gui": "/home/virtuoso-user/.skill-connect/server/skill/headless_gui.il",
            "virtual_gui": "/home/virtuoso-user/.skill-connect/server/run-virtual-gui.sh",
            "load": 'SKILL: load("/home/virtuoso-user/.skill-connect/server/skill/load.il")',
        },
    )
    assert install_module.main(["install", "--print-ssh-hardening"]) == 0
    output = capsys.readouterr().out
    assert (
        'command="/home/virtuoso-user/.skill-connect/server/run-python.sh '
        '-m skill_connect.bridge",no-pty,no-port-forwarding <public-key>' in output
    )
    assert "run-bridge.sh" not in output


def test_path_command_prints_load_line(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
    assert install_module.main(["path"]) == 0
    line = capsys.readouterr().out.strip()
    assert line == install_module.load_line(prefix)
    expected = prefix.resolve() / "server" / "skill" / "load.il"
    assert install_module._skill_escape(str(expected)) in line


def test_status_reports_missing_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(install_module, "_install_prefix", lambda: tmp_path / ".skill-connect")
    with pytest.raises(SystemExit, match="run install first"):
        status()


def test_status_reads_entrypoint_config_and_skill_loader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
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
    info = status()
    assert info["interpreter"] == "/opt/python3.12"
    # 旧版入口没有禁用语句，状态应如实报告为“允许缓存”。
    assert info["bytecode_cache"] is True
    assert info["config"] == {"log_level": "debug"}
    assert info["skill"] == f"{prefix / 'server' / 'skill' / 'load.il'} (missing)"
    assert info["headless"] == f"{prefix / 'server' / 'skill' / 'headless.il'} (missing)"
    assert info["load"] == install_module.load_line(prefix)


def test_status_reports_disabled_bytecode_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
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
    assert status()["bytecode_cache"] is False


def test_status_reports_x11_and_virtual_gui_capabilities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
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
    (server / "config.toml").write_text(
        "[server]\nx11_actions = true\nx11_screenshot = false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        install_module,
        "_module_available",
        lambda name: name == "Xlib",
    )
    monkeypatch.setattr(
        install_module.shutil,
        "which",
        lambda name, path=None: {
            "Xvfb": "/usr/bin/Xvfb",
            "xvfb-run": "/usr/bin/xvfb-run",
            "metacity": "/usr/bin/metacity",
        }.get(name),
    )
    monkeypatch.setenv("DISPLAY", ":42")
    monkeypatch.delenv("XAUTHORITY", raising=False)

    info = status()

    assert info["python"] == platform.python_version()
    assert info["virtual_gui"] == f"{prefix / 'server' / 'run-virtual-gui.sh'} (missing)"
    capabilities = info["capabilities"]
    assert capabilities["x11"] == {
        "python_xlib": True,
        "display": ":42",
        "xauthority": None,
        "screenshot": False,
        "screen_scope": True,
        "actions": True,
    }
    assert capabilities["virtual_gui"] == {
        "xvfb": "/usr/bin/Xvfb",
        "xvfb_run": "/usr/bin/xvfb-run",
        "window_managers": ["metacity"],
    }


def test_status_reports_missing_gui_tools_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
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
    monkeypatch.setattr(install_module, "_module_available", lambda name: False)
    monkeypatch.setattr(install_module.shutil, "which", lambda name, path=None: None)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("XAUTHORITY", raising=False)

    capabilities = status()["capabilities"]

    assert capabilities["x11"]["python_xlib"] is False
    assert capabilities["x11"]["display"] is None
    assert capabilities["virtual_gui"] == {
        "xvfb": None,
        "xvfb_run": None,
        "window_managers": [],
    }


@pytest.mark.skipif(os.name == "nt", reason="server-side file modes are POSIX-only")
def test_install_creates_entrypoint_skill_loader_and_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
    result = install_module.install(group_read=True)
    server = prefix / "server"
    entrypoint = server / "run-python.sh"
    assert entrypoint.is_file()
    text = entrypoint.read_text(encoding="utf-8")
    assert f'exec {sys.executable} "$@"' in text
    assert "export PYTHONSAFEPATH=1" in text
    assert "export PYTHONDONTWRITEBYTECODE=1" in text
    assert "export PYTHONPATH" in text
    assert (server / "config.toml").is_file()
    toml_text = (server / "config.toml").read_text(encoding="utf-8")
    assert str(prefix / "logs") in toml_text
    assert "runtime_dir =" in toml_text
    skill_dir = server / "skill"
    assert skill_dir.is_dir()
    assert not skill_dir.is_symlink()
    load_file = skill_dir / "load.il"
    assert load_file.is_file()
    assert not load_file.is_symlink()
    loader_text = load_file.read_text(encoding="utf-8")
    assert f'load("{install_module._skill_oo_dir() / "load.il"}")' in loader_text
    assert f'load("{(ASSETS / "skill" / "load.il").resolve()}")' in loader_text
    assert result["skill"] == str(load_file)
    headless_file = skill_dir / "headless.il"
    assert headless_file.is_file()
    assert not headless_file.is_symlink()
    assert result["headless"] == str(headless_file)
    headless_text = headless_file.read_text(encoding="utf-8")
    assert 'unless(findNamespace("ycSkillConnect")' in headless_text
    assert f'load("{install_module._skill_escape(str(load_file))}")' in headless_text
    assert "SKILL_CONNECT_HEADLESS_CODE" in headless_text
    assert "ycSkillConnect::Serve()" in headless_text
    assert "drmSuppressSaveDialogBox" not in headless_text
    assert headless_file.stat().st_mode & 0o777 == 0o640
    virtual_gui_file = server / "run-virtual-gui.sh"
    assert virtual_gui_file.is_file()
    assert not virtual_gui_file.is_symlink()
    assert result["virtual_gui"] == str(virtual_gui_file)
    virtual_gui_text = virtual_gui_file.read_text(encoding="utf-8")
    assert 'exec "$here/run-python.sh" -m skill_connect.server.virtual_gui "$@"' in virtual_gui_text
    assert virtual_gui_file.stat().st_mode & 0o777 == 0o750
    headless_gui_file = skill_dir / "headless_gui.il"
    assert headless_gui_file.is_file()
    assert result["headless_gui"] == str(headless_gui_file)
    gui_text = headless_gui_file.read_text(encoding="utf-8")
    assert "ycSkillConnect::Stop()" in gui_text
    assert "ycSkillConnect::Start(" in gui_text
    assert "ycSkillConnect::Serve()" not in gui_text
    assert 'envSetVal("layout" "drmSuppressSaveDialogBox" \'boolean t)' in gui_text
    assert not (server / "bash").exists()
    assert result["toml_created"] is True
    assert result["load"] == install_module.load_line(prefix)
    assert entrypoint.stat().st_mode & 0o777 == 0o750


@pytest.mark.skipif(os.name == "nt", reason="server-side symlinks are POSIX-only")
def test_install_replaces_legacy_server_skill_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
    storage = prefix / "server"
    storage.mkdir(parents=True)
    legacy = storage / "skill"
    legacy.symlink_to(ASSETS / "skill")
    install_module.install(group_read=True)
    assert not legacy.is_symlink()
    assert legacy.is_dir()
    assert (legacy / "load.il").is_file()
    assert (legacy / "headless.il").is_file()


def test_skill_oo_dir_requires_package(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> object:
        raise ModuleNotFoundError("not installed", name=name)

    monkeypatch.setattr(install_module.importlib, "import_module", missing)
    with pytest.raises(SystemExit, match="skill-oo package is not installed"):
        install_module._skill_oo_dir()


def test_skill_loader_text_loads_skill_oo_then_skill_connect() -> None:
    text = install_module._skill_loader_text(install_module._skill_oo_dir())
    lines = text.strip().splitlines()
    assert lines[0] == "; Generated by skill-connect-server install; re-run install to change."
    assert lines[1] == (
        f'load("{install_module._skill_escape(str(install_module._skill_oo_dir() / "load.il"))}")'
    )
    skill_connect_load = (ASSETS / "skill" / "load.il").resolve()
    assert lines[2] == (f'load("{install_module._skill_escape(str(skill_connect_load))}")')


def test_skill_loader_text_marks_custom_server_home(tmp_path: Path) -> None:
    prefix = tmp_path / "custom-home"
    text = install_module._skill_loader_text(install_module._skill_oo_dir(), prefix)
    lines = text.strip().splitlines()
    assert lines[0] == "; Generated by skill-connect-server install; re-run install to change."
    assert lines[1] == (
        'setShellEnvVar("SKILL_CONNECT_TEST_SERVER_HOME" '
        f'"{install_module._skill_escape(str(prefix.resolve()))}")'
    )
    assert lines[2].startswith('load("')
    assert lines[3].startswith('load("')


def test_headless_text_escapes_load_path_and_uses_fixed_env_contract() -> None:
    load_path = Path('/home/a "b"/.skill-connect/server/skill/load.il')
    text = install_module._headless_text(load_path)
    assert 'unless(findNamespace("ycSkillConnect")' in text
    escaped = install_module._skill_escape(str(load_path))
    assert '\\"' in escaped or "\\\\" in escaped
    assert f'load("{escaped}")' in text
    for env_name in (
        "SKILL_CONNECT_HEADLESS_CODE",
        "SKILL_CONNECT_HEADLESS_LABEL",
        "SKILL_CONNECT_HEADLESS_RUNTIME",
        "SKILL_CONNECT_HEADLESS_LOG_DIR",
        "SKILL_CONNECT_HEADLESS_LOG_LEVEL",
        "SKILL_CONNECT_HEADLESS_LOG_MAX_BYTES",
        "SKILL_CONNECT_HEADLESS_LOG_CODE",
    ):
        assert env_name in text
    assert "atoi(logMaxBytes)" in text
    assert "?logCode logCode" in text
    assert "ycSkillConnect::Serve()" in text


def test_install_prefix_uses_test_marker_and_ignores_skill_connect_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SKILL_CONNECT_TEST_SERVER_HOME", raising=False)
    monkeypatch.setenv("SKILL_CONNECT_HOME", str(tmp_path / "ignored"))
    assert install_module._install_prefix() == Path("~/.skill-connect").expanduser()

    prefix = tmp_path / "custom-home"
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(prefix))
    assert install_module._install_prefix() == prefix


def test_install_uses_test_server_home_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "marker-home"
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(prefix))
    result = install_module.install(group_read=True)
    assert result["prefix"] == str(prefix.resolve())
    loader = (prefix / "server" / "skill" / "load.il").read_text(encoding="utf-8")
    assert "SKILL_CONNECT_TEST_SERVER_HOME" in loader


@pytest.mark.skipif(os.name == "nt", reason="shell launchers are POSIX-only")
def test_generated_entrypoint_imports_skill_connect_and_snapshot_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "snapshot_probe.py").write_text("VALUE = 42\n", encoding="utf-8")
    polluted = tmp_path / "polluted"
    polluted.mkdir()
    (polluted / "skill_connect.py").write_text(
        "raise RuntimeError('polluted skill_connect shadowed real package')\n",
        encoding="utf-8",
    )
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    monkeypatch.syspath_prepend(str(extra))
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
    install_module.install(group_read=True)
    entrypoint = prefix / "server" / "run-python.sh"
    completed = subprocess.run(
        [
            str(entrypoint),
            "-c",
            (
                "import json, os, sys, skill_connect, snapshot_probe; "
                "print(json.dumps({"
                "'module': skill_connect.__file__, "
                "'value': snapshot_probe.VALUE, "
                "'safe_path': os.environ.get('PYTHONSAFEPATH'), "
                "'pythonpath': os.environ.get('PYTHONPATH'), "
                "'no_bytecode': os.environ.get('PYTHONDONTWRITEBYTECODE'), "
                "'runtime': os.environ.get('SKILL_CONNECT_RUNTIME_DIR'), "
                "'cwd_in_path': os.getcwd() in sys.path or '' in sys.path, "
                "'version': list(sys.version_info[:2])}))"
            ),
        ],
        capture_output=True,
        text=True,
        cwd=workdir,
        env={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONHOME": "/nonexistent-python-home",
            "PYTHONPATH": str(polluted),
            "PYTHONSAFEPATH": "",
            "PYTHONDONTWRITEBYTECODE": "",
            "SKILL_CONNECT_RUNTIME_DIR": "keep-me",
        },
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["value"] == 42
    assert Path(payload["module"]).resolve() == Path(skill_connect.__file__).resolve()
    assert "polluted" not in payload["module"]
    assert payload["safe_path"] == "1"
    assert str(polluted) not in payload["pythonpath"]
    assert payload["no_bytecode"] == "1"
    assert payload["runtime"] == "keep-me"
    if tuple(payload["version"]) >= (3, 11):
        assert payload["cwd_in_path"] is False


@pytest.mark.skipif(os.name == "nt", reason="server-side symlinks are Linux-only")
def test_install_keeps_existing_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / ".skill-connect"
    monkeypatch.setattr(install_module, "_install_prefix", lambda: prefix)
    server = prefix / "server"
    server.mkdir(parents=True)
    toml_path = server / "config.toml"
    toml_path.write_text('[server]\nlog_level = "warning"\n', encoding="utf-8")
    result = install_module.install(group_read=False)
    assert result["toml_created"] is False
    assert toml_path.read_text(encoding="utf-8") == '[server]\nlog_level = "warning"\n'
