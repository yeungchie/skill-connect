"""Server-side launcher for a GUI CIW on an isolated Xvfb display.

This module is only imported/executed when the optional virtual GUI mode is
explicitly requested.  ``Xvfb`` is required for that request; a window
manager is optional and is never discovered or started implicitly.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from .config import DEFAULT_GUI_SCREEN, ENV_GUI_COMMAND

_DISPLAY_START = 90
_DISPLAY_STOP = 1000
_READY_TIMEOUT = 10.0
_WM_GRACE = 0.3
_STOP_GRACE = 2.0
_SCREEN_DEPTHS = (24,)


class LauncherError(RuntimeError):
    """A virtual GUI launcher failure with an actionable message."""


class _Terminated(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def parse_screen(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("screen must be WIDTHxHEIGHTxDEPTH")
    parts = value.strip().lower().split("x")
    if len(parts) != 3:
        raise ValueError("screen must be WIDTHxHEIGHTxDEPTH")
    try:
        width, height, depth = (int(part) for part in parts)
    except ValueError:
        raise ValueError("screen must be WIDTHxHEIGHTxDEPTH") from None
    if width <= 0 or height <= 0 or width > 16384 or height > 16384:
        raise ValueError("screen width and height must be between 1 and 16384")
    if depth not in _SCREEN_DEPTHS:
        raise ValueError("screen depth must be 24")
    return f"{width}x{height}x{depth}"


def render_ciw_command(template: Any, script_path: str | os.PathLike[str]) -> str:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("virtual GUI command template must not be empty")
    return template.replace("{script}", shlex.quote(os.fspath(script_path)))


def _skill_path(value: str | os.PathLike[str]) -> str:
    return os.path.abspath(os.fspath(value)).replace("\\", "\\\\").replace('"', '\\"')


def _create_init_directory(init_script: str | os.PathLike[str]) -> Path:
    script = os.path.abspath(os.fspath(init_script))
    if not os.path.isfile(script):
        raise LauncherError(
            f"virtual GUI startup script not found: {script}; run skill-connect-server install"
        )
    directory = Path(tempfile.mkdtemp(prefix="skill-connect-virtual-gui-"))
    text = f'changeWorkingDir("{_skill_path(os.getcwd())}")\nload("{_skill_path(script)}")\n'
    try:
        (directory / ".cdsinit").write_text(text, encoding="utf-8")
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return directory


def _display_in_use(number: int) -> bool:
    if number < 0:
        return True
    socket_path = f"/tmp/.X11-unix/X{number}"
    lock_path = f"/tmp/.X{number}-lock"
    return os.path.exists(socket_path) or os.path.exists(lock_path)


@contextlib.contextmanager
def _display_allocation_lock() -> Any:
    """Serialize auto display selection and Xvfb startup across launchers."""

    try:
        import fcntl
    except ImportError:
        yield
        return
    lock_path = os.path.join(tempfile.gettempdir(), ".skill-connect-virtual-gui.lock")
    fd = None
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDONLY, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        yield
        return
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def find_free_display(
    start: int = _DISPLAY_START,
    stop: int = _DISPLAY_STOP,
) -> int:
    for number in range(start, stop):
        if not _display_in_use(number):
            return number
    raise LauncherError(f"no free X display in :{start}..:{stop - 1}")


def _connect_display(number: int) -> bool:
    path = f"/tmp/.X11-unix/X{number}"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.2)
        sock.connect(path)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            sock.close()


def _wait_for_display(display: int, proc: Any, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            raise LauncherError(f"Xvfb exited early with code {code} on display :{display}")
        if _connect_display(display):
            return
        time.sleep(0.05)
    raise LauncherError(f"Xvfb did not become ready on display :{display} within {timeout:g}s")


def _resolve_window_manager(command: str | None, env: dict[str, str]) -> list[str] | None:
    if command is None:
        return None
    if not isinstance(command, str) or not command.strip():
        raise LauncherError("window manager command must not be empty")
    try:
        parts = shlex.split(command)
    except ValueError as exc:
        raise LauncherError(f"invalid window manager command: {exc}") from None
    if not parts:
        raise LauncherError("window manager command must not be empty")
    executable = shutil.which(parts[0], path=env.get("PATH"))
    if executable is None:
        raise LauncherError(f"window manager command not found: {parts[0]}")
    return [executable, *parts[1:]]


def _build_display_env(base: dict[str, str], display: int) -> dict[str, str]:
    env = dict(base)
    env["DISPLAY"] = f":{display}"
    for name in ("XAUTHORITY", "XAUTHLOCALHOSTNAME"):
        env.pop(name, None)
    return env


def _wait_window_manager(proc: Any, command: str, grace: float) -> None:
    deadline = time.monotonic() + max(0.0, grace)
    while True:
        code = proc.poll()
        if code is not None:
            raise LauncherError(f"window manager exited early with code {code}: {command}")
        if time.monotonic() >= deadline:
            return
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _stop_process(proc: Any, *, grace: float = _STOP_GRACE) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=1.0)
    except (OSError, subprocess.SubprocessError):
        pass


def run_session(
    *,
    screen: str = DEFAULT_GUI_SCREEN,
    window_manager: str | None = None,
    display: int | None = None,
    script_path: str | os.PathLike[str],
    command_template: str,
    ready_timeout: float = _READY_TIMEOUT,
    wm_grace: float = _WM_GRACE,
    stop_grace: float = _STOP_GRACE,
) -> int:
    """Start Xvfb (and an optional WM), run the CIW command, then clean up."""

    normalized_screen = parse_screen(screen)
    rendered_command = render_ciw_command(command_template, os.path.abspath(os.fspath(script_path)))
    base_env = os.environ.copy()
    xvfb = shutil.which("Xvfb", path=base_env.get("PATH"))
    if xvfb is None:
        raise LauncherError(
            "Xvfb not found in PATH; install Xvfb to use headless_gui or use headless()"
        )
    wm_argv = (
        _resolve_window_manager(window_manager, base_env) if window_manager is not None else None
    )

    init_dir = _create_init_directory(script_path)
    xvfb_proc = None
    wm_proc = None
    child = None
    try:
        with _display_allocation_lock():
            if display is None:
                chosen = find_free_display()
            else:
                if isinstance(display, bool) or not isinstance(display, int) or display < 0:
                    raise LauncherError("display must be a non-negative integer")
                if _display_in_use(display):
                    raise LauncherError(f"X display :{display} is already in use")
                chosen = display
            xvfb_proc = subprocess.Popen(
                [
                    xvfb,
                    f":{chosen}",
                    "-screen",
                    "0",
                    normalized_screen,
                    "-nolisten",
                    "tcp",
                    "-ac",
                ],
                stdin=subprocess.DEVNULL,
                env=base_env,
            )
            try:
                _wait_for_display(chosen, xvfb_proc, ready_timeout)
            except BaseException:
                _stop_process(xvfb_proc, grace=stop_grace)
                xvfb_proc = None
                raise
        env = _build_display_env(base_env, chosen)
        if wm_argv is not None:
            wm_proc = subprocess.Popen(wm_argv, stdin=subprocess.DEVNULL, env=env)
            _wait_window_manager(wm_proc, window_manager or "", wm_grace)
        child = subprocess.Popen(
            ["/bin/sh", "-c", rendered_command],
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=str(init_dir),
        )
        return int(child.wait())
    finally:
        if child is not None and child.poll() is None:
            _stop_process(child, grace=stop_grace)
        if wm_proc is not None:
            _stop_process(wm_proc, grace=stop_grace)
        if xvfb_proc is not None:
            _stop_process(xvfb_proc, grace=stop_grace)
        shutil.rmtree(init_dir, ignore_errors=True)


def _parse_display_arg(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("display must be a non-negative integer") from None
    if number < 0:
        raise argparse.ArgumentTypeError("display must be a non-negative integer")
    return number


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="skill-connect virtual-gui")
    parser.add_argument("--screen", default=DEFAULT_GUI_SCREEN)
    parser.add_argument("--window-manager", default=None)
    parser.add_argument("--display", type=_parse_display_arg, default=None)
    parser.add_argument("--script", required=True)
    return parser.parse_args(argv)


def _install_signal_handlers() -> dict[int, Any]:
    previous: dict[int, Any] = {}

    def handle(signum: int, frame: Any) -> None:
        raise _Terminated(signum)

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            previous[sig] = signal.signal(sig, handle)
    return previous


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    command_template = os.environ.get(ENV_GUI_COMMAND)
    if not command_template:
        print(
            f"skill-connect virtual-gui: {ENV_GUI_COMMAND} is not set",
            file=sys.stderr,
        )
        return 2
    previous = _install_signal_handlers()
    try:
        return run_session(
            screen=args.screen,
            window_manager=args.window_manager,
            display=args.display,
            script_path=args.script,
            command_template=command_template,
        )
    except _Terminated as exc:
        return 128 + exc.signum
    except ValueError as exc:
        print(f"skill-connect virtual-gui: {exc}", file=sys.stderr)
        return 2
    except (LauncherError, OSError) as exc:
        print(f"skill-connect virtual-gui: {exc}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in previous.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
