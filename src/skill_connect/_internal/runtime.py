"""Shared runtime paths, code normalization and registry helpers.

Standard library only: Agent and Bridge must run without third-party
packages, and the client-side local transport reads the same registry.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import jsoncodec

T = TypeVar("T")
_IO_RETRY_ATTEMPTS = 20
_IO_RETRY_BASE_DELAY = 0.001


def _is_transient_io_error(exc: OSError) -> bool:
    if getattr(exc, "winerror", None) in {5, 32, 33}:
        return True
    return os.name == "nt" and isinstance(exc, PermissionError)


def retry_transient_io(action: Callable[[], T]) -> T:
    attempt = 0
    while True:
        try:
            return action()
        except OSError as exc:
            attempt += 1
            if attempt >= _IO_RETRY_ATTEMPTS or not _is_transient_io_error(exc):
                raise
            time.sleep(_IO_RETRY_BASE_DELAY * attempt)


def read_text_retry(path: Path) -> str:
    return retry_transient_io(lambda: path.read_text(encoding="utf-8"))


def replace_file(source: Path, target: Path) -> None:
    retry_transient_io(lambda: os.replace(source, target))


def runtime_dir() -> Path:
    override = os.environ.get("SKILL_CONNECT_RUNTIME_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "skill-connect"
    uid = os.getuid() if hasattr(os, "getuid") else 0
    run_user = Path(f"/run/user/{uid}")
    if run_user.is_dir() and os.access(run_user, os.W_OK):
        return run_user / "skill-connect"
    return Path(f"/tmp/skill-connect-{uid}")


def ensure_private_dirs(path: Path, mode: int, *, root: Path | None = None) -> bool:
    """逐级创建并收敛本工具目录；拒绝符号链接和非属主目录。"""

    path = path.expanduser().absolute()
    root = (root or path).expanduser().absolute()
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    uid = os.getuid() if hasattr(os, "getuid") else None

    def prepare(component: Path) -> bool:
        try:
            info = component.lstat()
        except FileNotFoundError:
            try:
                component.mkdir(mode=mode)
            except OSError:
                return False
            info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            return False
        if uid is not None and info.st_uid != uid:
            return False
        try:
            component.chmod(mode)
        except OSError:
            return False
        return True

    if not prepare(root):
        return False
    current = root
    for part in relative.parts:
        current = current / part
        if not prepare(current):
            return False
    return True


def normalize_code(code: str) -> str:
    return code.replace("-", "").replace(" ", "").upper()


def _read_proc_stat(pid: int) -> tuple[str, int] | None:
    """Read Linux /proc stat state and start ticks; return None when unavailable."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2 :].split()
    if len(fields) <= 19:
        return None
    try:
        return fields[0], int(fields[19])
    except ValueError:
        return None


def process_start_ticks(pid: int) -> int | None:
    """Read /proc/<pid>/stat field 22 so a recycled PID is not mistaken as live."""
    stat = _read_proc_stat(pid)
    return None if stat is None else stat[1]


def process_alive(pid: int | None, start_ticks: int | None = None) -> bool | None:
    """Return True/False, or None when the OS does not let us decide.

    ``None`` must be treated as alive: a permission or /proc access problem
    is not evidence that the process exited.
    """
    if pid is None or pid <= 0:
        return None
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            # ERROR_ACCESS_DENIED: the process exists but we may not query it.
            if ctypes.windll.kernel32.GetLastError() == 5:
                return None
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    except OSError:
        return None
    # Linux 僵尸进程仍能通过 kill(pid, 0)，但已经退出，不能当作存活。
    stat = _read_proc_stat(pid)
    if stat is not None:
        state, current = stat
        if state in {"Z", "X", "x"}:
            return False
        if start_ticks is not None and current != start_ticks:
            return False
    return True


def pid_alive(pid: int | None) -> bool:
    """Unknown counts as alive, so callers never delete a live instance."""
    if pid is None or pid <= 0:
        return False
    return process_alive(pid) is not False


def read_registry(path: Path) -> dict[str, Any] | None:
    try:
        data = jsoncodec.loads(read_text_retry(path))
    except (OSError, jsoncodec.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_instances(runtime: Path | None = None) -> list[dict[str, Any]]:
    runtime = runtime or runtime_dir()
    directory = runtime / "instances"
    if not directory.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        data = read_registry(path)
        if data is None or data.get("state") == "starting":
            continue
        data.setdefault("instance_id", path.stem)
        result.append(data)
    return result


def find_instance(runtime: Path, code: str) -> dict[str, Any] | None:
    wanted = normalize_code(code)
    data = read_registry(runtime / "instances" / f"{wanted}.json")
    if data is not None:
        data.setdefault("instance_id", wanted)
    return data
