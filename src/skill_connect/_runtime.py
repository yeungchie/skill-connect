"""Shared runtime paths, code normalization and registry helpers.

Standard library only: Agent and Bridge must run without third-party
packages, and the client-side local transport reads the same registry.
"""

import json
import os
from pathlib import Path
from typing import Any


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


def normalize_code(code: str) -> str:
    return code.replace("-", "").replace(" ", "").upper()


def process_start_ticks(pid: int) -> int | None:
    """Read /proc/<pid>/stat field 22 so a recycled PID is not mistaken as live."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2 :].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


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
    if start_ticks is not None:
        current = process_start_ticks(pid)
        if current is not None and current != start_ticks:
            return False
    return True


def pid_alive(pid: int | None) -> bool:
    """Unknown counts as alive, so callers never delete a live instance."""
    if pid is None or pid <= 0:
        return False
    return process_alive(pid) is not False


def read_registry(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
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
        if data is None:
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
