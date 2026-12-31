from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from skill_connect.server import virtual_gui


class _FakeProcess:
    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.argv = argv
        self.kwargs = kwargs
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._running = True
        self._child_exit = 0

    def poll(self) -> int | None:
        return None if self._running else self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.argv and self.argv[0] == "/bin/sh":
            self._running = False
            self.returncode = self._child_exit
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self._running = False
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self._running = False
        self.returncode = -9


def test_parse_screen_normalizes_and_rejects_invalid_values() -> None:
    assert virtual_gui.parse_screen("1600x1000x24") == "1600x1000x24"
    assert virtual_gui.parse_screen(" 800X600X24 ") == "800x600x24"
    invalid = ("", "1600x1000", "0x100x24", "100x0x24", "100x100x12", "800x600x16", "abc")
    for value in invalid:
        with pytest.raises(ValueError, match="screen"):
            virtual_gui.parse_screen(value)


def test_render_ciw_command_quotes_script_path() -> None:
    rendered = virtual_gui.render_ciw_command(
        "dbAccess -load {script}",
        "/tmp/a b/headless.il",
    )
    assert rendered == "dbAccess -load '/tmp/a b/headless.il'"
    assert virtual_gui.render_ciw_command("virtuoso", "/tmp/headless_gui.il") == "virtuoso"
    with pytest.raises(ValueError, match="command template"):
        virtual_gui.render_ciw_command("", "/tmp/headless_gui.il")
    with pytest.raises(ValueError, match="command template"):
        virtual_gui.render_ciw_command("   ", "/tmp/headless_gui.il")


def test_find_free_display_skips_used_displays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        virtual_gui,
        "_display_in_use",
        lambda number: number in {90, 91},
    )
    assert virtual_gui.find_free_display(start=90, stop=95) == 92
    monkeypatch.setattr(virtual_gui, "_display_in_use", lambda number: True)
    with pytest.raises(virtual_gui.LauncherError, match="no free X display"):
        virtual_gui.find_free_display(start=90, stop=92)


def test_main_requires_gui_command_environment(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(virtual_gui.ENV_GUI_COMMAND, raising=False)
    assert virtual_gui.main(["--script", "/tmp/headless.il"]) == 2
    assert virtual_gui.ENV_GUI_COMMAND in capsys.readouterr().err


def test_main_reports_missing_xvfb(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(virtual_gui.ENV_GUI_COMMAND, "dbAccess -load {script}")
    monkeypatch.setattr(virtual_gui.shutil, "which", lambda name, path=None: None)
    assert virtual_gui.main(["--script", "/tmp/headless.il"]) == 1
    assert "Xvfb not found" in capsys.readouterr().err


def test_run_session_starts_xvfb_and_runs_child_on_display(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[_FakeProcess] = []
    init_files: list[str] = []
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(argv, **kwargs)
        if argv and argv[0] == "/bin/sh":
            init_files.append((Path(kwargs["cwd"]) / ".cdsinit").read_text(encoding="utf-8"))
        processes.append(proc)
        return proc

    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: "/usr/bin/Xvfb" if name == "Xvfb" else None,
    )
    monkeypatch.setattr(virtual_gui, "find_free_display", lambda: 99)
    monkeypatch.setattr(virtual_gui, "_connect_display", lambda number: True)

    code = virtual_gui.run_session(
        screen="800x600x24",
        window_manager=None,
        display=None,
        script_path=script,
        command_template="dbAccess -load {script}",
        ready_timeout=1.0,
        wm_grace=0.0,
    )

    assert code == 0
    assert len(processes) == 2
    xvfb, child = processes
    assert xvfb.argv[:2] == ["/usr/bin/Xvfb", ":99"]
    assert "-screen" in xvfb.argv
    assert "0" in xvfb.argv
    assert "800x600x24" in xvfb.argv
    assert "-nolisten" in xvfb.argv and "tcp" in xvfb.argv
    assert xvfb.kwargs["stdin"] is subprocess.DEVNULL
    assert xvfb.terminated
    assert child.argv == ["/bin/sh", "-c", f"dbAccess -load {shlex.quote(str(script))}"]
    assert child.kwargs["env"]["DISPLAY"] == ":99"
    assert "XAUTHORITY" not in child.kwargs["env"]
    assert child.kwargs["cwd"] != str(tmp_path)
    assert not os.path.exists(child.kwargs["cwd"])
    assert len(init_files) == 1
    expected_cwd = os.path.abspath(tmp_path).replace("\\", "\\\\")
    expected_script = os.path.abspath(script).replace("\\", "\\\\")
    assert f'changeWorkingDir("{expected_cwd}")' in init_files[0]
    assert f'load("{expected_script}")' in init_files[0]


def test_run_session_optional_window_manager_is_used_and_cleaned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[_FakeProcess] = []
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(argv, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: {
            "Xvfb": "/usr/bin/Xvfb",
            "metacity": "/usr/bin/metacity",
        }.get(name),
    )
    monkeypatch.setattr(virtual_gui, "find_free_display", lambda: 101)
    monkeypatch.setattr(virtual_gui, "_connect_display", lambda number: True)

    code = virtual_gui.run_session(
        screen="1024x768x24",
        window_manager="metacity --sm-disable",
        display=None,
        script_path=script,
        command_template="dbAccess -load {script}",
        ready_timeout=1.0,
        wm_grace=0.0,
    )

    assert code == 0
    assert len(processes) == 3
    xvfb, wm, child = processes
    assert wm.argv == ["/usr/bin/metacity", "--sm-disable"]
    assert wm.kwargs["env"]["DISPLAY"] == ":101"
    assert wm.terminated
    assert xvfb.terminated
    assert child.kwargs["env"]["DISPLAY"] == ":101"


def test_run_session_fails_when_window_manager_exits_early(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[_FakeProcess] = []
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(argv, **kwargs)
        processes.append(proc)
        if len(processes) == 2:
            proc._running = False
            proc.returncode = 3
        return proc

    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: {
            "Xvfb": "/usr/bin/Xvfb",
            "metacity": "/usr/bin/metacity",
        }.get(name),
    )
    monkeypatch.setattr(virtual_gui, "find_free_display", lambda: 102)
    monkeypatch.setattr(virtual_gui, "_connect_display", lambda number: True)

    with pytest.raises(virtual_gui.LauncherError, match="window manager exited early"):
        virtual_gui.run_session(
            screen="1024x768x24",
            window_manager="metacity --sm-disable",
            display=None,
            script_path=script,
            command_template="dbAccess -load {script}",
            ready_timeout=1.0,
            wm_grace=0.0,
        )
    assert processes[0].terminated
    assert len(processes) == 2


def test_run_session_reports_missing_window_manager_before_xvfb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: "/usr/bin/Xvfb" if name == "Xvfb" else None,
    )
    with pytest.raises(virtual_gui.LauncherError, match="window manager command not found"):
        virtual_gui.run_session(
            screen="1024x768x24",
            window_manager="missing-wm --flag",
            display=None,
            script_path=script,
            command_template="dbAccess -load {script}",
        )


def test_run_session_rejects_used_explicit_display(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: "/usr/bin/Xvfb" if name == "Xvfb" else None,
    )
    monkeypatch.setattr(virtual_gui, "_display_in_use", lambda number: number == 42)
    processes: list[_FakeProcess] = []

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(argv, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)

    with pytest.raises(virtual_gui.LauncherError, match=r"X display :42 is already in use"):
        virtual_gui.run_session(
            display=42,
            script_path=script,
            command_template="virtuoso",
        )
    assert processes == []


def test_run_session_cleans_up_when_child_spawn_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")
    init_dir = tmp_path / "init-dir"
    init_dir.mkdir()
    processes: list[_FakeProcess] = []

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        if argv and argv[0] == "/bin/sh":
            raise OSError("spawn failed")
        proc = _FakeProcess(argv, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(virtual_gui.tempfile, "mkdtemp", lambda prefix: str(init_dir))
    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: "/usr/bin/Xvfb" if name == "Xvfb" else None,
    )
    monkeypatch.setattr(virtual_gui, "find_free_display", lambda: 104)
    monkeypatch.setattr(virtual_gui, "_connect_display", lambda number: True)

    with pytest.raises(OSError, match="spawn failed"):
        virtual_gui.run_session(
            screen="800x600x24",
            window_manager=None,
            display=None,
            script_path=script,
            command_template="virtuoso",
            ready_timeout=1.0,
        )
    assert len(processes) == 1
    assert processes[0].terminated
    assert not init_dir.exists()


def test_run_session_returns_child_exit_code_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[_FakeProcess] = []
    script = tmp_path / "headless_gui.il"
    script.write_text("; fake\n", encoding="utf-8")

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(argv, **kwargs)
        if argv and argv[0] == "/bin/sh":
            proc._child_exit = 7
        processes.append(proc)
        return proc

    monkeypatch.setattr(virtual_gui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        virtual_gui.shutil,
        "which",
        lambda name, path=None: "/usr/bin/Xvfb" if name == "Xvfb" else None,
    )
    monkeypatch.setattr(virtual_gui, "find_free_display", lambda: 103)
    monkeypatch.setattr(virtual_gui, "_connect_display", lambda number: True)

    code = virtual_gui.run_session(
        screen="800x600x24",
        window_manager=None,
        display=None,
        script_path=script,
        command_template="exit {script}",
        ready_timeout=1.0,
    )
    assert code == 7
    assert processes[0].terminated


def test_build_environment_sets_display_and_removes_stale_xauthority() -> None:
    env = virtual_gui._build_display_env({"DISPLAY": ":0", "XAUTHORITY": "/tmp/xauth"}, 42)
    assert env["DISPLAY"] == ":42"
    assert "XAUTHORITY" not in env
    assert shlex.quote("metacity --sm-disable") == "'metacity --sm-disable'"


def test_main_accepts_gui_command_without_placeholder(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(virtual_gui.ENV_GUI_COMMAND, "virtuoso")
    monkeypatch.setattr(virtual_gui.shutil, "which", lambda name, path=None: None)
    assert virtual_gui.main(["--script", "/tmp/headless_gui.il"]) == 1
    assert "Xvfb not found" in capsys.readouterr().err


def test_main_rejects_negative_display_number() -> None:
    with pytest.raises(SystemExit):
        virtual_gui.main(["--display", "-1", "--script", "/tmp/headless.il"])
