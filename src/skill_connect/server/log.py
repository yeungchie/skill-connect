"""Server-side JSONL logging for Agent and Bridge.

Only the standard library is used: the installed server scripts run without
extra wheels.  Logging never raises into the protocol path; an unusable log
directory degrades to stderr and an empty ``LogDir()``/``LogFile()``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .._internal import jsoncodec
from .._internal.runtime import ensure_private_dirs
from . import config as server_config

LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
DEFAULT_LEVEL = "info"
DEFAULT_AGENT_MAX_BYTES = 50 * 1024 * 1024
DEFAULT_BRIDGE_MAX_BYTES = 10 * 1024 * 1024
TEXT_LIMIT = 4096
ERROR_LIMIT = 1024
PREVIEW_LIMIT = 256


def _warn(message: str) -> None:
    print(f"skill-connect log: {message}", file=sys.stderr)


def level_value(name: str | None) -> int:
    return LEVELS.get(str(name or "").lower(), LEVELS[DEFAULT_LEVEL])


def resolve_level(value: Any, *, default: str = DEFAULT_LEVEL) -> str:
    name = str(value or "").strip().lower()
    if name in LEVELS:
        return name
    if name in {"off", "none", "disabled"}:
        return "off"
    if name:
        _warn(f"invalid log level {value!r}; using {default}")
    return default


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clip_text(text: Any, limit: int = TEXT_LIMIT) -> dict[str, Any]:
    """Return clipped text plus length/hash/truncated metadata."""
    raw = "" if text is None else str(text)
    data = raw.encode("utf-8")
    total = len(data)
    result: dict[str, Any] = {
        "text": raw,
        "len": total,
        "sha256": _sha256(raw),
        "truncated": False,
    }
    if total <= limit:
        return result
    marker = f"<<< skill-connect truncated {total} bytes >>>"
    keep = max(0, limit - len(marker.encode("utf-8")))
    head = data[:keep].decode("utf-8", "ignore")
    omitted = total - len(head.encode("utf-8"))
    marker = f"<<< skill-connect truncated {omitted} bytes >>>"
    result["text"] = head + marker
    result["truncated"] = True
    return result


def preview(value: Any, limit: int = PREVIEW_LIMIT) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit]


def _chmod(path: Path, mode: int) -> None:
    with contextlib.suppress(OSError):
        path.chmod(mode)


def _ensure_dir(path: Path, mode: int, *, root: Path | None = None) -> bool:
    return ensure_private_dirs(path, mode, root=root)


def _group_read_default() -> bool:
    value = os.environ.get("SKILL_CONNECT_LOG_GROUP_READ", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _default_root(runtime: Path, mode: int) -> Path | None:
    override = os.environ.get("SKILL_CONNECT_LOG_DIR")
    if override:
        candidate = Path(override).expanduser()
        return candidate if _ensure_dir(candidate, mode) else None
    home = server_config.home() / "logs"
    if _ensure_dir(home, mode):
        return home
    fallback = runtime / "logs"
    if _ensure_dir(fallback, mode):
        return fallback
    return None


def _safe_component(value: str, fallback: str) -> str:
    text = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(value))
    return text or fallback


class Logger:
    """One run directory with sequential JSONL segments."""

    def __init__(
        self,
        component: str,
        runtime: Path,
        *,
        log_dir: str | Path | None = None,
        level: str | None = None,
        max_bytes: int | None = None,
        group_read: bool | None = None,
        prefix: tuple[str, str] | None = None,
        meta: dict[str, Any] | None = None,
        version: str = "",
        protocol: int = 0,
    ) -> None:
        self.component = component
        self.version = version
        self.protocol = protocol
        self.pid = os.getpid()
        self.hostname = socket_hostname()
        self._lock = threading.RLock()
        self.level = resolve_level(
            level if level is not None else os.environ.get("SKILL_CONNECT_LOG_LEVEL")
        )
        self._max_bytes = _positive_int(
            max_bytes if max_bytes is not None else os.environ.get("SKILL_CONNECT_LOG_MAX_BYTES"),
            DEFAULT_AGENT_MAX_BYTES if component == "agent" else DEFAULT_BRIDGE_MAX_BYTES,
        )
        group = _group_read_default() if group_read is None else group_read
        self._dir_mode = 0o750 if group else 0o700
        self._file_mode = 0o640 if group else 0o600
        self._root: Path | None = None
        self._dir: Path | None = None
        self._file: Path | None = None
        self._handle: Any = None
        self._size = 0
        self._sequence = 0
        self._disabled = self.level == "off"
        if self._disabled:
            return
        # 显式配置的根目录允许是符号链接；解析后再做逐级权限收敛。
        root = Path(log_dir).expanduser().resolve() if log_dir else None
        if root is None:
            root = _default_root(runtime, self._dir_mode)
        elif not _ensure_dir(root, self._dir_mode):
            root = None
        if root is None:
            self._disabled = True
            _warn("log directory is not writable; logging disabled")
            return
        self._root = root
        now = datetime.now().astimezone()
        day = now.strftime("%Y-%m-%d")
        clock = now.strftime("%H-%M-%S")
        section, name = prefix or (f"{component}s", f"{component}-{self.pid}")
        run_dir = root / _safe_component(self.hostname, "host") / day / clock / section
        if not _ensure_dir(run_dir, self._dir_mode, root=self._root):
            self._disabled = True
            _warn(f"cannot create {run_dir}; logging disabled")
            return
        self._dir = run_dir / _safe_component(name, f"{component}-{self.pid}")
        if not _ensure_dir(self._dir, self._dir_mode, root=self._root):
            self._disabled = True
            _warn(f"cannot create {self._dir}; logging disabled")
            return
        if meta:
            payload = dict(meta)
            payload.setdefault("started_at", now.isoformat(timespec="milliseconds"))
            payload.setdefault("hostname", self.hostname)
            payload.setdefault("log_level", self.level)
            path = self._dir / "meta.json"
            try:
                path.write_text(
                    jsoncodec.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                _chmod(path, self._file_mode)
            except OSError as exc:
                _warn(f"cannot write {path}: {exc}")
        self._open_segment()

    @property
    def enabled(self) -> bool:
        return not self._disabled and self._handle is not None

    @property
    def log_dir(self) -> str:
        return str(self._dir) if self.enabled and self._dir is not None else ""

    @property
    def log_file(self) -> str:
        return str(self._file) if self.enabled and self._file is not None else ""

    def event(self, event: str, level: str = "info", **fields: Any) -> None:
        with self._lock:
            if not self.enabled:
                return
            if LEVELS.get(level, LEVELS[DEFAULT_LEVEL]) < LEVELS[self.level]:
                return
            record: dict[str, Any] = {
                "ts": _iso_now(),
                "level": level,
                "component": self.component,
                "event": event,
                "version": self.version,
                "protocol": self.protocol,
                "pid": self.pid,
                "uid": _uid(),
                "user": _user(),
                "hostname": self.hostname,
            }
            for key, value in fields.items():
                if value is not None:
                    record[key] = value
            line = jsoncodec.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            self._write(line)

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                with contextlib.suppress(OSError):
                    self._handle.close()
            self._handle = None

    def _open_segment(self) -> None:
        assert self._dir is not None
        self.close()
        self._sequence += 1
        path = self._dir / f"{self.component}-{self._sequence}.jsonl"
        try:
            self._handle = path.open("a", encoding="utf-8", newline="\n")
            _chmod(path, self._file_mode)
            self._size = path.stat().st_size
            self._file = path
        except OSError as exc:
            self._disabled = True
            self._handle = None
            self._file = None
            _warn(f"cannot open {path}: {exc}; logging disabled")

    def _write(self, line: str) -> None:
        if self._handle is None:
            return
        size = len(line.encode("utf-8"))
        if self._size and self._size + size > self._max_bytes:
            self._open_segment()
            if self._handle is None:
                return
        try:
            self._handle.write(line)
            self._handle.flush()
            self._size += size
        except OSError as exc:
            self._disabled = True
            self.close()
            _warn(f"log write failed: {exc}; logging disabled")


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _uid() -> int | None:
    return os.getuid() if hasattr(os, "getuid") else None


def _user() -> str:
    return os.environ.get("USER") or os.environ.get("LOGNAME") or ""


def socket_hostname() -> str:
    import socket

    return socket.gethostname()


def elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
