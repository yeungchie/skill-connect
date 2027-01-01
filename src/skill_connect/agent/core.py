"""Server-side Agent: one per CIW, started by the SKILL bootstrap.

The Agent owns the request queue and talks to the CIW over stdin/stdout lines.
Bridge processes (or a local client) connect over a socket.

This module intentionally imports only the standard library so it can run
directly from the package (or a source checkout) without extra wheels.
"""

from __future__ import annotations

import argparse
import contextlib
import math
import os
import queue
import re
import secrets
import signal
import socket
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .. import __version__ as VERSION
from .. import protocol
from .._internal import jsoncodec
from .._internal import runtime as _runtime
from .._internal.compat import BooleanOptionalAction
from ..i18n import (
    add_language_options,
    detect_language,
    finalize_parser,
    parser_class,
    prescan_language,
    resolve_language,
    strings_for,
)
from ..server import config as server_config
from ..server import log as server_log
from .x11 import X11Config, X11Service

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_PATTERN = re.compile(r"^[A-Z0-9]{4,16}$")
CODE_ATTEMPTS = 16
STARTING_GRACE = 10.0
LEGACY_MAX_AGE = 7 * 24 * 60 * 60
RECEIPT_LIMIT = 100
RECEIPT_TTL = 600.0
TRANSFER_TTL = 300.0
CIW_GRACE = 2.0
MAX_JOBS = 256


def _number_field(value: Any, *, default: float, field: str, minimum: float = 0.0) -> float:
    try:
        result = float(default if value is None else value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{field} must be a finite number >= {minimum}")
    return result


def _integer_field(value: Any, *, default: int, field: str, minimum: int = 0) -> int:
    try:
        result = int(default if value is None else value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if result < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return result


def _version_field(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


try:
    import fcntl
except ImportError:  # pragma: no cover - Windows test hosts
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX hosts
    msvcrt = None

_FLOCK = getattr(fcntl, "flock", None) if fcntl is not None else None
_LOCK_EX = getattr(fcntl, "LOCK_EX", 0) if fcntl is not None else 0
_LOCK_UN = getattr(fcntl, "LOCK_UN", 0) if fcntl is not None else 0

# 这些名字来自 _runtime，保留本地别名方便现有调用点与测试。
normalize_code = _runtime.normalize_code
process_start_ticks = _runtime.process_start_ticks
pid_alive = _runtime.pid_alive
runtime_dir = _runtime.runtime_dir
_read_registry = _runtime.read_registry


def make_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def _log_code_enabled(value: Any) -> bool:
    if value is not None:
        return bool(value)
    env = os.environ.get("SKILL_CONNECT_LOG_CODE", "1").strip().lower()
    return env not in {"0", "false", "no", "off"}


class AgentStartError(RuntimeError):
    """Startup failure that should be reported without a traceback."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _lock_fd(fd: int) -> None:
    # 服务端只部署 Linux，但测试会在 Windows 上跑；两边都提供进程级互斥。
    if _FLOCK is not None:
        _FLOCK(fd, _LOCK_EX)
        return
    if msvcrt is not None:  # pragma: no cover - Windows test hosts
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)


def _unlock_fd(fd: int) -> None:
    if _FLOCK is not None:
        _FLOCK(fd, _LOCK_UN)
        return
    if msvcrt is not None:  # pragma: no cover - Windows test hosts
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _registry_is_stale(data: dict[str, Any]) -> bool:
    """Decide whether an existing registry entry can be replaced safely."""
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        return True
    if pid <= 0 or not pid_alive(pid):
        return True
    recorded = data.get("agent_start_ticks")
    if recorded is not None:
        current = process_start_ticks(pid)
        try:
            if current is not None and int(recorded) != current:
                return True
        except (TypeError, ValueError):
            return True
    try:
        created = float(data.get("created_at") or data.get("start_time") or 0)
    except (TypeError, ValueError):
        created = 0.0
    if data.get("state") == "starting" and time.time() - created < STARTING_GRACE:
        # 启动中的实例有短 grace，避免并发启动互相把占位当 stale 删除。
        return False
    return bool(recorded is None and time.time() - created > LEGACY_MAX_AGE)


def _total_or_none(total: object) -> int | None:
    text = str(total).strip()
    if text in {"", "-"}:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _error_text(raw: str) -> str:
    try:
        data = jsoncodec.loads(raw)
    except jsoncodec.JSONDecodeError:
        return raw
    if isinstance(data, dict):
        return str(data.get("message") or data.get("code") or raw)
    return raw


def _text_fields(name: str, value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    clipped = server_log.clip_text(value)
    fields = {
        name: clipped["text"],
        f"{name}_len": clipped["len"],
        f"{name}_sha256": clipped["sha256"],
        f"{name}_truncated": clipped["truncated"],
    }
    if clipped["truncated"]:
        fields["truncated"] = True
    return fields


def _value_kind(value: Any) -> str:
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "table"
    return type(value).__name__


def _value_bytes(value: Any) -> int:
    try:
        return len(jsoncodec.dumps_bytes(value, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return 0


def _mkdir(path: Path, root: Path) -> bool:
    return _runtime.ensure_private_dirs(path, 0o700, root=root)


@dataclass
class Job:
    session: Session
    message: dict[str, Any]
    received_at: float
    received_mono: float
    reply: Callable[[dict[str, Any]], None]
    queue_ms: int = 0
    started_mono: float = 0.0


class _Drain:
    """写入队列中的屏障：写线程处理到它时置位，用于冲刷退出回复。"""

    __slots__ = ("done",)

    def __init__(self) -> None:
        self.done = threading.Event()


class CiwChannel:
    """Line protocol between Agent and the SKILL bootstrap in the CIW."""

    def __init__(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._out_lock = threading.Lock()
        self._lock = threading.Lock()
        self._responses: dict[str, queue.Queue[dict[str, Any]]] = {}
        self._probes: dict[str, queue.Queue[bool]] = {}
        self._arg_waiters: dict[str, queue.Queue[dict[str, Any]]] = {}
        self._closed = threading.Event()
        self.on_xfer_begin: Callable[[str, str, str, str], None] = lambda *a: None
        self.on_xfer_data: Callable[[str, int, str], None] = lambda *a: None
        self.on_xfer_end: Callable[[str, str | None], None] = lambda *a: None
        self.on_code: Callable[[str, dict[str, Any]], None] = lambda *a: None
        self.on_status: Callable[[str], None] = lambda *a: None
        self.on_shutdown: Callable[[], None] = lambda: None
        self.on_eof: Callable[[], None] = lambda: None

    def start(self) -> None:
        threading.Thread(target=self._read_loop, name="ciw-reader", daemon=True).start()

    def _read_loop(self) -> None:
        try:
            for raw in self._stdin:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line:
                    self._dispatch(line)
        except (OSError, ValueError):
            pass
        finally:
            self._closed.set()
            with self._lock:
                for waiter in self._responses.values():
                    waiter.put({"_closed": True})
                for waiter in self._probes.values():
                    waiter.put(False)
                for waiter in self._arg_waiters.values():
                    waiter.put({"_closed": True})
            self.on_eof()

    def _dispatch(self, line: str) -> None:
        kind, _, rest = line.partition(" ")
        try:
            if kind in {"RES_DATA", "ERR"}:
                request_id, _, payload = rest.partition(" ")
                message = jsoncodec.loads(payload) if payload else {}
                if kind == "ERR":
                    message.setdefault("status", "error")
                with self._lock:
                    waiter = self._responses.get(request_id)
                if waiter is not None:
                    waiter.put(message)
            elif kind == "PONG":
                probe_id = rest.strip()
                with self._lock:
                    waiter = self._probes.get(probe_id)
                if waiter is not None:
                    waiter.put(True)
            elif kind == "EXIT_READY":
                request_id = rest.strip()
                with self._lock:
                    waiter = self._responses.get(request_id)
                if waiter is not None:
                    waiter.put({"exit_ready": True})
            elif kind == "CODE":
                request_id, _, payload = rest.partition(" ")
                self.on_code(request_id, jsoncodec.loads(payload) if payload else {})
            elif kind == "STATUS":
                self.on_status(rest.strip())
            elif kind == "SHUTDOWN":
                self.on_shutdown()
            elif kind == "XFER_BEGIN":
                request_id, _, tail = rest.partition(" ")
                xfer_id, _, tail = tail.partition(" ")
                xfer_kind, _, total = tail.partition(" ")
                self.on_xfer_begin(request_id, xfer_id, xfer_kind, total.strip())
            elif kind == "XFER_DATA":
                xfer_id, _, tail = rest.partition(" ")
                seq, _, payload = tail.partition(" ")
                self.on_xfer_data(xfer_id, int(seq), payload)
            elif kind == "XFER_END":
                self.on_xfer_end(rest.strip(), None)
            elif kind == "XFER_ERR":
                xfer_id, _, payload = rest.partition(" ")
                self.on_xfer_end(xfer_id, payload)
            elif kind in {"ARG_ACK", "ARG_ERR"}:
                arg_id, _, tail = rest.partition(" ")
                with self._lock:
                    waiter = self._arg_waiters.get(arg_id)
                if waiter is not None:
                    payload = tail if kind == "ARG_ERR" else tail.strip()
                    waiter.put({"seq": payload, "error": kind == "ARG_ERR"})
        except jsoncodec.JSONDecodeError:
            return

    def send_line(self, line: str) -> None:
        # 行内的 JSON 可能含 lone surrogate；用合法 JSON 转义写入，避免编码异常逃逸。
        data = (line + "\n").encode("utf-8", "backslashreplace")
        with self._out_lock:
            self._stdout.write(data)
            self._stdout.flush()

    def expect(self, request_id: str) -> queue.Queue[dict[str, Any]]:
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._lock:
            self._responses[request_id] = waiter
        return waiter

    def forget(self, request_id: str) -> None:
        with self._lock:
            self._responses.pop(request_id, None)

    def send_exec(
        self,
        request_id: str,
        deadline: int | None,
        payload: dict[str, Any],
    ) -> None:
        body = jsoncodec.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        token = 0 if deadline is None else int(deadline)
        self.send_line(f"EXEC {request_id} {token} {body}")

    def send_op(
        self,
        request_id: str,
        deadline: int | None,
        payload: dict[str, Any],
    ) -> None:
        body = jsoncodec.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        token = 0 if deadline is None else int(deadline)
        self.send_line(f"OP {request_id} {token} {body}")

    def arg_waiter(self, arg_id: str) -> queue.Queue[dict[str, Any]]:
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._lock:
            self._arg_waiters[arg_id] = waiter
        return waiter

    def forget_arg(self, arg_id: str) -> None:
        with self._lock:
            self._arg_waiters.pop(arg_id, None)

    def ping(self, probe_id: str, timeout: float) -> bool:
        waiter: queue.Queue[bool] = queue.Queue(maxsize=1)
        with self._lock:
            self._probes[probe_id] = waiter
        try:
            self.send_line(f"PING {probe_id}")
            return waiter.get(timeout=timeout)
        except queue.Empty:
            return False
        finally:
            with self._lock:
                self._probes.pop(probe_id, None)


class Session:
    """One connected Bridge (or local client)."""

    def __init__(self, agent: Agent, conn: socket.socket, session_id: str) -> None:
        self.agent = agent
        self.conn = conn
        self.session_id = session_id
        self.reader = protocol.FrameReader(conn.makefile("rb"))
        self.writer = protocol.FrameWriter(conn.makefile("wb"), lock=threading.Lock())
        self.closed = threading.Event()
        self.released = threading.Event()
        self.chunk = protocol.DEFAULT_CHUNK_SIZE
        self._out: queue.Queue[dict[str, Any] | protocol.BinaryFrame | _Drain | None] = queue.Queue(
            maxsize=16
        )
        self._xfer_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._writer = threading.Thread(target=self._write_loop, daemon=True)
        self._writer.start()
        self._xfer_worker = threading.Thread(
            target=self._xfer_loop,
            name="session-xfer",
            daemon=True,
        )
        self._xfer_worker.start()

    def send(
        self,
        message: dict[str, Any] | protocol.BinaryFrame,
        *,
        timeout: float = 30.0,
        close_on_timeout: bool = True,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while not self.closed.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if close_on_timeout:
                    self.close()
                return False
            try:
                self._out.put(message, timeout=min(0.2, remaining))
                return True
            except queue.Full:
                continue
        return False

    def _write_loop(self) -> None:
        while True:
            try:
                message = self._out.get()
            except Exception:  # pragma: no cover - queue.get has no timeout
                break
            if message is None:
                break
            if isinstance(message, _Drain):
                message.done.set()
                continue
            try:
                self.writer.write(message)
            except (OSError, protocol.WireError, protocol.FrameTooLarge):
                break
        self.closed.set()
        with contextlib.suppress(OSError):
            self.conn.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.conn.close()

    def drain(self, timeout: float = 2.0) -> bool:
        """等待此前排队的帧真正写出，再允许调用方关闭进程。"""

        if self.closed.is_set():
            return False
        marker = _Drain()
        try:
            self._out.put(marker, timeout=timeout)
        except queue.Full:
            return False
        return marker.done.wait(timeout)

    def queue_xfer(self, item: dict[str, Any]) -> None:
        self._xfer_queue.put(item)

    def _xfer_loop(self) -> None:
        while not self.closed.is_set():
            item = self._xfer_queue.get()
            if item is None:
                break
            kind = item.get("kind")
            xfer_id = str(item.get("xfer_id") or "")
            try:
                if kind == "begin":
                    if self.closed.is_set():
                        self.agent._drop_transfer(xfer_id)
                        continue
                    self.send(
                        {
                            "type": protocol.RES_BEGIN,
                            "request_id": item["request_id"],
                            "kind": item["xfer_kind"],
                            "total": item["total"],
                        }
                    )
                    if not self.closed.is_set():
                        self.agent.ciw.send_line(f"XFER_NEXT {xfer_id} {self.session_id}")
                elif kind == "data":
                    if self.closed.is_set():
                        self.agent._drop_transfer(xfer_id)
                        continue
                    self.send(
                        {
                            "type": protocol.RES_CHUNK,
                            "request_id": item["request_id"],
                            "seq": item["seq"],
                            "data": item["data"],
                        }
                    )
                    if not self.closed.is_set():
                        self.agent.ciw.send_line(f"XFER_NEXT {xfer_id} {self.session_id}")
                else:
                    frame = item["frame"]
                    transfer = item["transfer"]
                    if not transfer["nested"]:
                        self.agent._remember(str(transfer["request_id"]), frame)
                        self.agent._clear_running(str(transfer["request_id"]))
                    if not self.closed.is_set():
                        self.send(frame)
                    self.agent._finish_transfer(transfer, frame)
            except Exception:
                self.agent._drop_transfer(xfer_id)
                self.close()
                return

    def run(self) -> None:
        try:
            hello = self.reader.read()
            if hello is not None and not isinstance(hello, dict):
                return
            if hello is not None and hello.get("type") == protocol.HELLO:
                if hello.get("protocol") != protocol.PROTOCOL_VERSION:
                    self.send(
                        {
                            "type": protocol.ERROR,
                            "request_id": None,
                            "status": protocol.STATUS_REJECTED,
                            "error": {
                                "code": "PROTOCOL_ERROR",
                                "message": f"protocol mismatch: agent {protocol.PROTOCOL_VERSION}, "
                                f"client {hello.get('protocol')}",
                            },
                        }
                    )
                    return
                inline, chunk = self.agent._apply_session_limits(self, hello)
                self.agent._log_session_start(hello, self.session_id)
                self.send(
                    {
                        "type": protocol.HELLO_ACK,
                        "protocol": protocol.PROTOCOL_VERSION,
                        "instance": protocol.display_code(self.agent.code),
                        "session_id": self.session_id,
                        "max_frame": protocol.DEFAULT_MAX_FRAME,
                        "inline": inline,
                        "chunk": chunk,
                        "agent_version": VERSION,
                        "version": VERSION,
                        **self.agent._hello_log_fields(),
                    }
                )
            while not self.closed.is_set():
                message = self.reader.read()
                if message is None:
                    break
                if not isinstance(message, dict):
                    break
                try:
                    self.agent.handle(self, message)
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    request_id = message.get("request_id")
                    self.send(
                        {
                            "type": protocol.ERROR,
                            "request_id": request_id,
                            "status": protocol.STATUS_REJECTED,
                            "error": {"code": "PROTOCOL_ERROR", "message": str(exc)},
                            "executed": False,
                        }
                    )
        except (OSError, protocol.WireError, protocol.FrameTooLarge, TypeError, ValueError):
            pass
        finally:
            self.release()

    def close(self) -> None:
        self.closed.set()
        with contextlib.suppress(queue.Full):
            self._out.put_nowait(None)
        self._xfer_queue.put(None)
        with contextlib.suppress(OSError):
            self.conn.close()

    def release(self) -> None:
        if self.released.is_set():
            return
        self.released.set()
        with self.agent._state_lock:
            xfer_ids = [
                xfer_id
                for xfer_id, transfer in self.agent._transfers.items()
                if transfer.get("session") is self
            ]
        for xfer_id in xfer_ids:
            self.agent._drop_transfer(xfer_id)
        with contextlib.suppress(Exception):
            self.agent.ciw.send_line(f"RELEASE_SESSION {self.session_id}")
        self.close()


class Agent:
    def __init__(
        self,
        *,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
        runtime: Path | None = None,
        transport: str | None = None,
        label: str | None = None,
        code: str | None = None,
        ciw_pid: int | None = None,
        log_dir: str | None = None,
        log_level: str | None = None,
        log_max_bytes: int | None = None,
        log_code: bool | None = None,
        x11_config: X11Config | None = None,
        x11_backend_factory: Callable[[], Any] | None = None,
    ) -> None:
        requested = normalize_code(code) if code else None
        # 显式 code 先记住，真正的唯一性裁决要等 start() 在 flock 内完成。
        self.requested_code = requested
        self.code = requested or ""
        self.display = protocol.display_code(self.code) if self.code else ""
        self.pid = os.getpid()
        self._agent_start_ticks = process_start_ticks(self.pid)
        self._created_at = time.time()
        self.ciw_pid = ciw_pid or os.getppid()
        self._ciw_start_ticks = process_start_ticks(self.ciw_pid)
        self.workdir = os.getcwd()
        self.label = label or f"{Path(self.workdir).name or 'ciw'}#{self.ciw_pid}"
        requested_origin = os.environ.get(server_config.ENV_ORIGIN, "")
        self.origin = (
            requested_origin
            if requested_origin in {"manual", "headless", "headless_gui"}
            else "manual"
        )
        self.runtime = runtime or runtime_dir()
        requested_transport = transport
        if requested_transport is None:
            requested_transport = os.environ.get("SKILL_CONNECT_AGENT_TRANSPORT", "unix")
            if requested_transport != "unix":
                raise ValueError("SKILL_CONNECT_AGENT_TRANSPORT only accepts unix")
        self.transport = requested_transport
        self._log_dir_arg = log_dir
        self._log_level_arg = log_level
        self._log_max_bytes_arg = log_max_bytes
        self.log_code = _log_code_enabled(log_code)
        self._started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.log: server_log.Logger | None = None
        self._code_logs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.stdin = stdin if stdin is not None else sys.stdin.buffer
        self.stdout = stdout if stdout is not None else sys.stdout.buffer
        self.ciw = CiwChannel(self.stdin, self.stdout)
        self.jobs: queue.Queue[Job | None] = queue.Queue(maxsize=MAX_JOBS)
        self.running: Job | None = None
        self.lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self.stopping = threading.Event()
        self._watch_wake = threading.Event()
        # EXIT_GO 已发出后，CIW 退出信号不能打断 Agent 的收尾流程。
        self._exit_go_sent = threading.Event()
        self.receipts: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._waiters: dict[str, queue.Queue[dict[str, Any]]] = {}
        self._transfers: dict[str, dict[str, Any]] = {}
        self.socket_path = ""
        self.server: socket.socket | None = None
        self._instance_file: Path | None = None
        self.x11 = X11Service(
            self.ciw_pid,
            config=x11_config,
            backend_factory=x11_backend_factory,
            is_ciw_alive=self._ciw_alive,
            queue_facts=self._x11_queue_facts,
        )

    # ---------- lifecycle ----------

    def start(self) -> None:
        if not _mkdir(self.runtime / "instances", self.runtime):
            raise RuntimeError(f"cannot create runtime directory under {self.runtime}")
        if not _mkdir(self.runtime / "sockets", self.runtime):
            raise RuntimeError(f"cannot create runtime directory under {self.runtime}")
        self._open_instance()
        self._start_logger()
        self.ciw.on_shutdown = self._shutdown
        self.ciw.on_eof = self._watch_wake.set
        self.ciw.on_xfer_begin = self._xfer_begin
        self.ciw.on_xfer_data = self._xfer_data
        self.ciw.on_xfer_end = self._xfer_end
        self.ciw.on_code = self._on_code
        self.ciw.on_status = self._on_status
        self.ciw.start()
        self.ciw.send_line(
            "HELLO "
            + jsoncodec.dumps(
                {
                    "type": "HELLO",
                    "protocol": protocol.PROTOCOL_VERSION,
                    "version": VERSION,
                    "instance": self.display,
                    "code": self.code,
                    "label": self.label,
                    "pid": self.pid,
                    "ciw_pid": self.ciw_pid,
                    "ciw_start_ticks": self._ciw_start_ticks,
                    "workdir": self.workdir,
                    "socket": self.socket_path,
                    "runtime": str(self.runtime),
                    "transport": self.transport,
                    "state": "active",
                    "started_at": self._started_at,
                    "log_code": self.log_code,
                    "log_dir": self.log.log_dir if self.log else "",
                    "log_file": self.log.log_file if self.log else "",
                    "log_level": self.log.level if self.log else "off",
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        threading.Thread(target=self._worker, name="worker", daemon=True).start()
        threading.Thread(target=self._watch_ciw, name="ciw-watch", daemon=True).start()
        self._serve()

    def _start_logger(self) -> None:
        self.log = server_log.Logger(
            "agent",
            self.runtime,
            log_dir=self._log_dir_arg,
            level=self._log_level_arg,
            max_bytes=self._log_max_bytes_arg,
            prefix=(
                "agents",
                f"{self.code}-ciw{self.ciw_pid}-agent{self.pid}",
            ),
            meta={
                "code": self.code,
                "display": self.display,
                "label": self.label,
                "ciw_pid": self.ciw_pid,
                "agent_pid": self.pid,
                "workdir": self.workdir,
                "version": VERSION,
                "protocol": protocol.PROTOCOL_VERSION,
                "transport": self.transport,
            },
            version=VERSION,
            protocol=protocol.PROTOCOL_VERSION,
        )
        self.log.event(
            "event_agent_start",
            code=self.code,
            display=self.display,
            label=self.label,
            ciw_pid=self.ciw_pid,
            workdir=self.workdir,
            transport=self.transport,
            runtime=str(self.runtime),
        )

    def _on_code(self, request_id: str, payload: dict[str, Any]) -> None:
        if not self.log_code or not request_id:
            return
        fields: dict[str, Any] = {}
        for source, target in (
            ("expr", "skill_expr"),
            ("code", "skill_code"),
            ("lookup", "skill_lookup"),
        ):
            fields.update(_text_fields(target, payload.get(source)))
        for source, target in (("source", "skill_source"), ("execution", "skill_execution")):
            value = payload.get(source)
            if value is not None:
                fields[target] = server_log.preview(value)
        if payload.get("op") is not None:
            fields["op"] = server_log.preview(payload.get("op"))
        if fields:
            self._code_logs[request_id] = fields
            while len(self._code_logs) > 256:
                self._code_logs.popitem(last=False)

    def _on_status(self, request_id: str) -> None:
        with self.lock:
            running = self.running.message.get("request_id") if self.running is not None else None
        payload = {
            "state": "busy" if running or not self.jobs.empty() else "idle",
            "queueDepth": self.jobs.qsize(),
            "runningRequest": running,
        }
        self.ciw.send_line(
            f"STATUS_RESULT {request_id} "
            + jsoncodec.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )

    def _hello_log_fields(self) -> dict[str, Any]:
        return {
            "agent_log": self.log.log_file if self.log else "",
            "agent_log_dir": self.log.log_dir if self.log else "",
            "agent_pid": self.pid,
            "log_code": self.log_code,
        }

    def _log_session_start(self, hello: dict[str, Any], session_id: str) -> None:
        if self.log is None:
            return
        client_version = _version_field(hello.get("client_version"))
        bridge_version = _version_field(hello.get("bridge_version"))
        self.log.event(
            "event_session_start",
            session_id=session_id,
            code=self.code,
            display=self.display,
            bridge_id=hello.get("bridge_id"),
            bridge_pid=hello.get("bridge_pid"),
            bridge_log=hello.get("bridge_log"),
            bridge_log_dir=hello.get("bridge_log_dir"),
            client_version=client_version,
            bridge_version=bridge_version,
            agent_version=VERSION,
        )
        if (client_version and client_version != VERSION) or (
            bridge_version and bridge_version != VERSION
        ):
            self.log.event(
                "event_version_skew",
                level="warning",
                session_id=session_id,
                code=self.code,
                display=self.display,
                bridge_id=hello.get("bridge_id"),
                bridge_pid=hello.get("bridge_pid"),
                bridge_log=hello.get("bridge_log"),
                bridge_log_dir=hello.get("bridge_log_dir"),
                client_version=client_version,
                bridge_version=bridge_version,
                agent_version=VERSION,
            )
        self.log.event("event_agent_ready", level="debug", session_id=session_id)

    def _open_instance(self) -> None:
        """Reserve the CODE, bind the socket and publish state=active under one lock."""
        if not _mkdir(self.runtime / "instances", self.runtime):
            raise RuntimeError(f"cannot create runtime directory under {self.runtime}")
        if not _mkdir(self.runtime / "sockets", self.runtime):
            raise RuntimeError(f"cannot create runtime directory under {self.runtime}")
        lock_path = self.runtime / "instances" / ".lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            with contextlib.suppress(OSError):
                os.chmod(lock_path, 0o600)
            _lock_fd(fd)
            try:
                self._resolve_code_locked()
                # state=starting 占位先落盘，其他 Agent 在 grace 内不会把它当 stale。
                self._write_registry("starting")
                try:
                    self.server = self._listen()
                except Exception:
                    self._remove_instance_files(self.code)
                    raise
                self._write_registry("active")
            finally:
                _unlock_fd(fd)
        finally:
            os.close(fd)

    def _resolve_code_locked(self) -> None:
        if self.requested_code is not None:
            if not CODE_PATTERN.match(self.requested_code):
                raise AgentStartError(
                    "INVALID_CODE",
                    "code must be 4-16 letters or digits (hyphens allowed): "
                    f"{self.requested_code!r}",
                )
            self._claim_code(self.requested_code, explicit=True)
            return
        for _ in range(CODE_ATTEMPTS):
            candidate = make_code()
            if self._claim_code(candidate, explicit=False):
                return
        raise AgentStartError(
            "CODE_CONFLICT",
            f"could not allocate a unique instance code after {CODE_ATTEMPTS} attempts",
        )

    def _claim_code(self, code: str, *, explicit: bool) -> bool:
        path = self.runtime / "instances" / f"{code}.json"
        data = _read_registry(path)
        if data is None:
            self._set_code(code)
            return True
        if not _registry_is_stale(data):
            if explicit:
                raise AgentStartError(
                    "CODE_IN_USE",
                    f"code {protocol.display_code(code)} is already in use "
                    f"by pid {data.get('pid')}",
                )
            return False
        # 显式 code 或随机候选命中 stale 文件时，先清掉旧注册表和 socket 再复用。
        self._remove_instance_files(code)
        self._set_code(code)
        return True

    def _set_code(self, code: str) -> None:
        self.code = code
        self.display = protocol.display_code(code)
        self._instance_file = self.runtime / "instances" / f"{code}.json"
        if self.transport != "tcp":
            # unix socket 路径在 bind 前就能确定，starting 占位里直接写上真实地址。
            self.socket_path = str(self.runtime / "sockets" / f"{code}.sock")

    def _listen(self) -> socket.socket:
        if self.transport == "tcp":
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", 0))
            host, port = server.getsockname()[:2]
            self.socket_path = f"tcp:{host}:{port}"
        else:
            path = self.runtime / "sockets" / f"{self.code}.sock"
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            server = socket.socket(protocol.unix_family(), socket.SOCK_STREAM)
            server.bind(str(path))
            with contextlib.suppress(OSError):
                path.chmod(0o600)
            self.socket_path = str(path)
        server.listen(16)
        return server

    def _write_registry(self, state: str) -> None:
        assert self._instance_file is not None
        data = {
            "instance_id": self.code,
            "display": self.display,
            "label": self.label,
            "pid": self.pid,
            "agent_pid": self.pid,
            "agent_start_ticks": self._agent_start_ticks,
            "ciw_pid": self.ciw_pid,
            "ciw_start_ticks": self._ciw_start_ticks,
            "state": state,
            "created_at": self._created_at,
            "start_time": time.time(),
            "workdir": self.workdir,
            "socket": self.socket_path,
            "transport": self.transport,
            "agent_version": VERSION,
            "protocol": protocol.PROTOCOL_VERSION,
            "origin": self.origin,
        }
        tmp = self._instance_file.with_suffix(".json.tmp")
        tmp.write_text(jsoncodec.dumps(data, ensure_ascii=False), encoding="utf-8")
        with contextlib.suppress(OSError):
            tmp.chmod(0o600)
        _runtime.replace_file(tmp, self._instance_file)

    def _remove_instance_files(self, code: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            (self.runtime / "instances" / f"{code}.json").unlink()
        with contextlib.suppress(FileNotFoundError):
            (self.runtime / "sockets" / f"{code}.sock").unlink()

    def _remove_runtime_files(self) -> None:
        # 只删属于自己的条目：极端情况下同一路径可能已被新一轮启动接管。
        if self._instance_file is not None and self._owns_registry():
            with contextlib.suppress(FileNotFoundError):
                self._instance_file.unlink()
        if self.transport == "unix" and self.socket_path:
            with contextlib.suppress(FileNotFoundError):
                Path(self.socket_path).unlink()

    def _cleanup(self, *, reason: str = "shutdown") -> None:
        # 并发退出路径（SHUTDOWN 线程、主线程 accept 收尾、信号）必须等
        # 首个清理完整执行完，否则先置 stopping 会让其它线程提前结束进程。
        with self._cleanup_lock:
            if self.stopping.is_set():
                return
            self.stopping.set()
            self._watch_wake.set()
            self.x11.close()
            # 先摘掉实例注册，Bridge/CLI 之后就不会再发现这个 Agent。
            self._remove_runtime_files()
            if self.server is not None:
                with contextlib.suppress(OSError):
                    self.server.close()
            if self.log is not None:
                self.log.event(
                    "event_agent_stop",
                    code=self.code,
                    display=self.display,
                    reason=reason,
                )
                self.log.close()
                self.log = None

    def _owns_registry(self) -> bool:
        assert self._instance_file is not None
        data = _read_registry(self._instance_file)
        if data is None:
            return False
        try:
            pid = int(data.get("pid") or 0)
        except (TypeError, ValueError):
            return False
        if pid != self.pid:
            return False
        recorded = data.get("agent_start_ticks")
        if recorded is None or self._agent_start_ticks is None:
            return True
        try:
            return int(recorded) == self._agent_start_ticks
        except (TypeError, ValueError):
            return False

    def _shutdown(self) -> None:
        # CIW 主动 Stop：先唤醒阻塞在 accept() 的 _serve，再统一清理。
        if self.server is not None:
            with contextlib.suppress(OSError):
                self.server.shutdown(socket.SHUT_RDWR)
        self._cleanup()

    def _ciw_alive(self) -> bool:
        if not pid_alive(self.ciw_pid):
            return False
        if self._ciw_start_ticks is None:
            return True
        current = process_start_ticks(self.ciw_pid)
        return current is None or current == self._ciw_start_ticks

    def _x11_queue_facts(self) -> tuple[int, str | None]:
        with self.lock:
            running = self.running.message.get("request_id") if self.running is not None else None
        return self.jobs.qsize(), running

    def _watch_ciw(self) -> None:
        # Virtuoso 退出时内核会关闭 CIW 管道；PID 检查是管道未及时断开的兜底。
        # 任一命中就清理注册表/socket 并退出，避免留下孤儿 Agent。
        while not self.stopping.is_set():
            self._watch_wake.wait(2.0)
            self._watch_wake.clear()
            if self.stopping.is_set():
                return
            self._clean_transfers()
            if self.ciw._closed.is_set() or not self._ciw_alive():
                with self.lock:
                    running = self.running
                    exiting = running is not None and running.message.get("type") == protocol.EXIT
                if exiting:
                    # EXIT 任务还要先把成功回复冲刷给客户端并有序收尾，
                    # 看门狗不能抢先清理导致回复丢失；保持唤醒立即复查。
                    time.sleep(0.02)
                    self._watch_wake.set()
                    continue
                reason = "instance_exit" if self._exit_go_sent.is_set() else "ciw_gone"
                if self.server is not None:
                    with contextlib.suppress(OSError):
                        self.server.shutdown(socket.SHUT_RDWR)
                self._cleanup(reason=reason)
                return

    def _serve(self) -> None:
        assert self.server is not None
        try:
            while not self.stopping.is_set():
                try:
                    conn, _ = self.server.accept()
                except OSError:
                    break
                session = Session(
                    self,
                    conn,
                    session_id="s_" + secrets.token_hex(8),
                )
                threading.Thread(target=session.run, daemon=True).start()
        finally:
            self._cleanup()

    # ---------- request queue ----------

    def _xfer_begin(self, request_id: str, xfer_id: str, kind: str, total: str) -> None:
        job = self.running
        if job is None or str(job.message.get("request_id")) != request_id:
            self.ciw.send_line(f"CANCEL_XFER {xfer_id}")
            return
        with self._state_lock:
            now = time.monotonic()
            self._transfers[xfer_id] = {
                "session": job.session,
                "request_id": request_id,
                "kind": kind,
                "total": total,
                "chunks": 0,
                "started": now,
                # 结果根帧到达即视为执行结束；exec_ms 不再包含后续分块传输。
                "queue_ms": job.queue_ms,
                "exec_ms": int((now - job.started_mono) * 1000) if job.started_mono else 0,
                "nested": False,
            }
        job.session.queue_xfer(
            {
                "kind": "begin",
                "request_id": request_id,
                "xfer_id": xfer_id,
                "xfer_kind": kind,
                "total": _total_or_none(total),
            }
        )

    def _xfer_data(self, xfer_id: str, seq: int, payload: str) -> None:
        with self._state_lock:
            transfer = self._transfers.get(xfer_id)
        if transfer is None:
            self.ciw.send_line(f"CANCEL_XFER {xfer_id}")
            return
        if transfer["session"].closed.is_set():
            self._drop_transfer(xfer_id)
            return
        try:
            data = jsoncodec.loads(payload) if payload.strip() else {}
        except jsoncodec.JSONDecodeError:
            self._drop_transfer(xfer_id)
            transfer["session"].queue_xfer(
                {
                    "kind": "end",
                    "xfer_id": xfer_id,
                    "transfer": transfer,
                    "frame": {
                        "type": protocol.ERROR,
                        "request_id": transfer["request_id"],
                        "status": protocol.STATUS_ERROR,
                        "error": {
                            "code": "TRANSFER_ERROR",
                            "message": "server produced an invalid chunk",
                        },
                    },
                }
            )
            return
        with self._state_lock:
            transfer["chunks"] = int(transfer["chunks"]) + 1
        transfer["session"].queue_xfer(
            {
                "kind": "data",
                "request_id": transfer["request_id"],
                "xfer_id": xfer_id,
                "seq": seq,
                "data": data,
            }
        )

    def _xfer_end(self, xfer_id: str, error: str | None) -> None:
        with self._state_lock:
            transfer = self._transfers.pop(xfer_id, None)
        if transfer is None:
            return
        elapsed = int((time.monotonic() - float(transfer["started"])) * 1000)
        session: Session = transfer["session"]
        request_id = str(transfer["request_id"])
        if self.log:
            self.log.event(
                "event_transfer_end",
                request_id=request_id,
                kind=transfer.get("kind"),
                chunks=transfer.get("chunks"),
                duration_ms=elapsed,
                status="error" if error else "ok",
            )
        if error is None:
            queue_ms = int(transfer.get("queue_ms", 0))
            exec_ms = int(transfer.get("exec_ms", 0))
            frame = {
                "type": protocol.RES_END,
                "request_id": request_id,
                "status": protocol.STATUS_OK,
                "chunks": transfer["chunks"],
                "queue_ms": queue_ms,
                "exec_ms": exec_ms,
                "transfer_ms": elapsed,
                "duration_ms": queue_ms + exec_ms + elapsed,
                "executed": True,
                "chunked": True,
            }
            session.queue_xfer(
                {
                    "kind": "end",
                    "xfer_id": xfer_id,
                    "transfer": transfer,
                    "frame": frame,
                }
            )
        else:
            queue_ms = int(transfer.get("queue_ms", 0))
            exec_ms = int(transfer.get("exec_ms", 0))
            frame = {
                "type": protocol.ERROR,
                "request_id": request_id,
                "status": protocol.STATUS_ERROR,
                "error": {
                    "code": "TRANSFER_ERROR",
                    "message": _error_text(error),
                },
                "queue_ms": queue_ms,
                "exec_ms": exec_ms,
                "transfer_ms": elapsed,
                "duration_ms": queue_ms + exec_ms + elapsed,
                "executed": True,
            }
            session.queue_xfer(
                {
                    "kind": "end",
                    "xfer_id": xfer_id,
                    "transfer": transfer,
                    "frame": frame,
                }
            )

    def _finish_transfer(self, transfer: dict[str, Any], frame: dict[str, Any]) -> None:
        request_id = str(transfer["request_id"])
        if transfer["nested"]:
            return
        self._remember(request_id, frame)
        if self.log:
            fields = self._code_logs.pop(request_id, {})
            fields.update(
                {
                    "request_id": request_id,
                    "status": frame.get("status"),
                    "chunked": True,
                    "result_kind": "chunked",
                    "chunks": frame.get("chunks"),
                    "queue_ms": frame.get("queue_ms"),
                    "exec_ms": frame.get("exec_ms"),
                    "transfer_ms": frame.get("transfer_ms"),
                    "duration_ms": frame.get("duration_ms"),
                }
            )
            self.log.event("event_request_finish", **fields)
        with self._state_lock:
            waiter = self._waiters.get(request_id)
        if waiter is not None:
            waiter.put({"_stream_end": True})

    def _drop_transfer(self, xfer_id: str) -> None:
        with self._state_lock:
            transfer = self._transfers.pop(xfer_id, None)
        if transfer is not None:
            self.ciw.send_line(f"CANCEL_XFER {xfer_id}")

    def _clean_transfers(self, now: float | None = None) -> None:
        cutoff = (time.monotonic() if now is None else now) - TRANSFER_TTL
        with self._state_lock:
            xfer_ids = [
                xfer_id
                for xfer_id, transfer in self._transfers.items()
                if float(transfer.get("started", 0.0)) < cutoff
            ]
        for xfer_id in xfer_ids:
            self._drop_transfer(xfer_id)

    def _busy(self) -> bool:
        with self.lock:
            return self.running is not None or not self.jobs.empty()

    def _clear_running(self, request_id: str) -> None:
        """在发出完成结果前清除 running，避免客户端紧接着查询时误报 busy。"""

        with self.lock:
            job = self.running
            if job is None or str(job.message.get("request_id")) != request_id:
                return
            self.running = None

    def _worker(self) -> None:
        while not self.stopping.is_set():
            job = self.jobs.get()
            if job is None:
                break
            if job.session.closed.is_set():
                continue
            try:
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001 - malformed client input must not kill the worker
                request_id = str(job.message.get("request_id") or protocol.new_request_id())
                job.reply(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {"code": "PROTOCOL_ERROR", "message": str(exc)},
                        "executed": False,
                    }
                )

    def _run_job(self, job: Job) -> None:
        message = job.message
        if job.session.closed.is_set():
            return
        request_id = str(message.get("request_id") or protocol.new_request_id())
        kind = message.get("type")
        raw_timeout = message.get("timeout")
        if raw_timeout is None:
            timeout: float | None = 30.0 if kind == protocol.EXIT else None
        else:
            timeout = _number_field(raw_timeout, default=0.0, field="timeout")
            if timeout <= 0:
                raise ValueError("timeout must be greater than zero")
        deadline = None if timeout is None else job.received_at + timeout
        started = time.monotonic()
        queue_ms = max(0, int((started - job.received_mono) * 1000))
        job.queue_ms = queue_ms
        job.started_mono = started
        if self.log:
            self.log.event(
                "event_request_started",
                level="debug",
                request_id=request_id,
                session=job.session.session_id,
                kind=message.get("type"),
                op=message.get("op"),
                queue_ms=queue_ms,
            )
        if deadline is not None and time.time() >= deadline:
            frame = self._error_frame(
                request_id, "timeout", "deadline expired before execution", False
            )
            self._clear_running(request_id)
            job.reply(frame)
            self._log_result(job, frame, started, queue_ms)
            return

        with self.lock:
            self.running = job
        if kind == protocol.EXIT:
            if timeout is None or deadline is None:
                raise ValueError("EXIT requires a timeout")
            try:
                self._run_exit(
                    job,
                    request_id,
                    timeout=timeout,
                    deadline=deadline,
                    started=started,
                    queue_ms=queue_ms,
                )
            finally:
                with self.lock:
                    self.running = None
            return
        waiter = self.ciw.expect(request_id)
        with self._state_lock:
            self._waiters[request_id] = waiter
        keep_waiter = False
        try:
            if kind == protocol.OP:
                payload = {
                    key: message[key]
                    for key in (
                        "op",
                        "name",
                        "namespace",
                        "ref",
                        "loc",
                        "args",
                        "kwargs",
                        "form",
                        "value",
                    )
                    if key in message
                }
                payload["session"] = job.session.session_id
                self.ciw.send_op(
                    request_id,
                    None if deadline is None else int(deadline),
                    payload,
                )
            else:
                self.ciw.send_exec(
                    request_id,
                    None if deadline is None else int(deadline),
                    {
                        "code": message.get("code", ""),
                        "wrap": bool(message.get("wrap", False)),
                        "session": job.session.session_id,
                    },
                )
            if deadline is None:
                response = waiter.get()
            else:
                remaining = max(0.05, deadline - time.time()) + CIW_GRACE
                try:
                    response = waiter.get(timeout=remaining)
                except queue.Empty:
                    frame = self._error_frame(
                        request_id,
                        "uncertain",
                        "CIW did not answer before the deadline",
                        True,
                        executed=True,
                    )
                    self._clear_running(request_id)
                    job.reply(frame)
                    self._remember(request_id, frame)
                    self._log_result(job, frame, started, queue_ms)
                    keep_waiter = True
                    threading.Thread(
                        target=self._await_late,
                        args=(request_id, waiter, started, queue_ms),
                        name="late-result",
                        daemon=True,
                    ).start()
                    return
            if response.get("_closed"):
                frame = self._error_frame(
                    request_id, "SESSION_GONE", "Agent lost the CIW channel", False
                )
                self._clear_running(request_id)
                job.reply(frame)
                self._log_result(job, frame, started, queue_ms)
                return
            if response.get("_stream_end"):
                return
            frame_started = time.monotonic()
            frame = self._response_frame(request_id, response, started, queue_ms)
            # 内联结果只有一帧，transfer_ms 度量 Agent 组帧成本；
            # 分块结果的传输耗时在 _xfer_end 里按 XFER_BEGIN→XFER_END 计算。
            transfer_ms = int((time.monotonic() - frame_started) * 1000)
            frame["transfer_ms"] = transfer_ms
            frame["duration_ms"] = queue_ms + int(frame.get("exec_ms", 0)) + transfer_ms
            self._clear_running(request_id)
            job.reply(frame)
            self._remember(request_id, frame)
            self._log_result(job, frame, started, queue_ms)
        finally:
            if not keep_waiter:
                with self._state_lock:
                    self._waiters.pop(request_id, None)
                self.ciw.forget(request_id)
            with self.lock:
                self.running = None

    def _run_exit(
        self,
        job: Job,
        request_id: str,
        *,
        timeout: float,
        deadline: float,
        started: float,
        queue_ms: int,
    ) -> None:
        """两阶段退出：先拿到 SKILL READY，冲刷成功回复，再触发 CIW 真正退出。"""

        if self.ciw._closed.is_set() or not self._ciw_alive():
            self._remove_runtime_files()
            frame = self._exit_success_frame(request_id, started, queue_ms, ciw_pid=0)
            self._reply_exit_result(job, frame, started, queue_ms)
            self._finish_exit_shutdown()
            return
        waiter = self.ciw.expect(request_id)
        try:
            try:
                self.ciw.send_line(f"EXIT_PREPARE {request_id}")
            except OSError as exc:
                if self.ciw._closed.is_set() or not self._ciw_alive():
                    self._remove_runtime_files()
                    frame = self._exit_success_frame(request_id, started, queue_ms, ciw_pid=0)
                    self._reply_exit_result(job, frame, started, queue_ms)
                    self._finish_exit_shutdown()
                    return
                frame = self._error_frame(
                    request_id,
                    "EXIT_FAILED",
                    f"cannot deliver exit request to CIW: {exc}",
                    False,
                )
                self._reply_exit_result(job, frame, started, queue_ms)
                return
            remaining = deadline - time.time()
            if remaining <= 0:
                frame = self._exit_timeout_frame(request_id, timeout)
                self._reply_exit_result(job, frame, started, queue_ms)
                return
            try:
                response = waiter.get(timeout=remaining)
            except queue.Empty:
                frame = self._exit_timeout_frame(request_id, timeout)
                self._reply_exit_result(job, frame, started, queue_ms)
                return
        finally:
            self.ciw.forget(request_id)
        if response.get("_closed"):
            self._remove_runtime_files()
            frame = self._exit_success_frame(request_id, started, queue_ms, ciw_pid=0)
            self._reply_exit_result(job, frame, started, queue_ms)
            self._finish_exit_shutdown()
            return
        if not response.get("exit_ready"):
            frame = self._error_frame(
                request_id,
                "PROTOCOL_ERROR",
                "unexpected reply while preparing exit",
                False,
            )
            self._reply_exit_result(job, frame, started, queue_ms)
            return
        # 先把实例从注册表移除并冲刷成功回复，再让 CIW 真正 exit()；
        # CIW 退出会很快向子进程发信号，不能把回复或清理留到之后。
        self._remove_runtime_files()
        frame = self._exit_success_frame(
            request_id,
            started,
            queue_ms,
            ciw_pid=int(self.ciw_pid),
        )
        self._reply_exit_result(job, frame, started, queue_ms)
        self._exit_go_sent.set()
        with contextlib.suppress(OSError):
            self.ciw.send_line(f"EXIT_GO {request_id}")
        # 发出 EXIT_GO 后暂留 Agent：CIW 若被退出对话框阻塞，客户端仍可通过
        # X11 侧路诊断/截图；CIW 真正退出（管道关闭）后由 ciw-watch 线程收尾。

    def _exit_timeout_frame(self, request_id: str, timeout: float) -> dict[str, Any]:
        return self._error_frame(
            request_id,
            "timeout",
            f"instance {self.display} did not exit within {timeout:g}s",
            True,
            executed=False,
        )

    def _exit_success_frame(
        self,
        request_id: str,
        started: float,
        queue_ms: int,
        *,
        ciw_pid: int = 0,
    ) -> dict[str, Any]:
        elapsed = int((time.monotonic() - started) * 1000)
        return {
            "type": protocol.RES_DATA,
            "request_id": request_id,
            "status": protocol.STATUS_OK,
            "value": ciw_pid,
            "queue_ms": queue_ms,
            "exec_ms": elapsed,
            "duration_ms": elapsed,
            "transfer_ms": 0,
            "executed": True,
        }

    def _reply_exit_result(
        self,
        job: Job,
        frame: dict[str, Any],
        started: float,
        queue_ms: int,
    ) -> None:
        job.reply(frame)
        self._log_result(job, frame, started, queue_ms)
        job.session.drain(2.0)

    def _finish_exit_shutdown(self) -> None:
        with self._cleanup_lock:
            if self.stopping.is_set():
                return
            self.stopping.set()
            self._watch_wake.set()
            if self.log is not None:
                self.log.event(
                    "event_agent_stop",
                    code=self.code,
                    display=self.display,
                    reason="instance_exit",
                )
                self.log.close()
                self.log = None
            if self.server is not None:
                with contextlib.suppress(OSError):
                    self.server.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    self.server.close()

    def _response_frame(
        self,
        request_id: str,
        response: dict[str, Any],
        started: float,
        queue_ms: int,
    ) -> dict[str, Any]:
        elapsed = int((time.monotonic() - started) * 1000)
        status = response.get("status", "error")
        if status == "ok":
            return {
                "type": protocol.RES_DATA,
                "request_id": request_id,
                "status": protocol.STATUS_OK,
                "value": response.get("value"),
                "queue_ms": queue_ms,
                "exec_ms": elapsed,
                "duration_ms": elapsed,
                "executed": True,
            }
        return {
            "type": protocol.ERROR,
            "request_id": request_id,
            "status": status
            if status
            in {
                protocol.STATUS_TIMEOUT,
                protocol.STATUS_BUSY,
                protocol.STATUS_ERROR,
                protocol.STATUS_REJECTED,
                protocol.STATUS_UNCERTAIN,
            }
            else protocol.STATUS_ERROR,
            "error": response.get("error")
            or {"message": "SKILL evaluation error", "code": "SKILL_EVAL_ERROR"},
            "queue_ms": queue_ms,
            "exec_ms": elapsed,
            "duration_ms": elapsed,
            "executed": bool(response.get("executed", status != protocol.STATUS_TIMEOUT)),
        }

    def _log_result(
        self,
        job: Job,
        frame: dict[str, Any],
        started: float,
        queue_ms: int,
    ) -> None:
        if self.log is None:
            return
        message = job.message
        request_id = str(message.get("request_id") or frame.get("request_id") or "")
        kind = message.get("type")
        fields: dict[str, Any] = {
            "request_id": request_id,
            "session": job.session.session_id,
            "kind": kind,
            "op": message.get("op"),
            "name": message.get("name"),
            "namespace": message.get("namespace"),
            "status": frame.get("status"),
            "queue_ms": queue_ms,
            "exec_ms": server_log.elapsed_ms(started),
            "transfer_ms": frame.get("transfer_ms"),
            "duration_ms": frame.get("duration_ms"),
            "executed": frame.get("executed"),
        }
        if kind == protocol.EXEC:
            actual = str(message.get("code") or "")
            if message.get("wrap"):
                actual = f"progn(\n{actual}\n)"
            raw = message.get("expr")
            raw = actual if raw is None else str(raw)
            if self.log_code:
                fields.update(_text_fields("skill_expr", raw))
                fields.update(_text_fields("skill_code", actual))
            fields["skill_source"] = "client"
            fields["skill_execution"] = "evalstring"
        else:
            fields.update(self._code_logs.pop(request_id, {}))
        args = message.get("args")
        if isinstance(args, list):
            fields["arg_count"] = len(args)
        kwargs = message.get("kwargs")
        if isinstance(kwargs, dict):
            fields["kw_names"] = list(kwargs)
        if "value" in message:
            value = message.get("value")
            fields["value_kind"] = _value_kind(value)
            fields["value_bytes"] = _value_bytes(value)
        if frame.get("type") == protocol.RES_DATA:
            value = frame.get("value")
            fields["result_kind"] = _value_kind(value)
            fields["result_bytes"] = _value_bytes(value)
            if self.log.level == "debug":
                fields["result_preview"] = server_log.preview(value)
        elif frame.get("type") == protocol.RES_END:
            fields["result_kind"] = "chunked"
            fields["chunked"] = True
            fields["chunks"] = frame.get("chunks")
        elif frame.get("type") == protocol.ERROR:
            error = frame.get("error") or {}
            fields["error.code"] = error.get("code")
            message_text = server_log.clip_text(error.get("message"), server_log.ERROR_LIMIT)
            fields["error.message"] = message_text["text"]
        if self.log.level == "debug" and kind == protocol.OP:
            fields["arg_preview"] = server_log.preview(
                {
                    "args": message.get("args"),
                    "kwargs": message.get("kwargs"),
                    "form": message.get("form"),
                    "value": message.get("value"),
                }
            )
        status = str(frame.get("status") or "")
        if status == protocol.STATUS_UNCERTAIN or status == protocol.STATUS_TIMEOUT:
            self.log.event("event_request_uncertain", level="warning", **fields)
        elif frame.get("type") == protocol.ERROR:
            self.log.event("event_skill_error", level="warning", **fields)
        else:
            self.log.event("event_request_finish", **fields)

    def _await_late(
        self,
        request_id: str,
        waiter: queue.Queue[dict[str, Any]],
        started: float,
        queue_ms: int,
    ) -> None:
        try:
            response = waiter.get(timeout=RECEIPT_TTL)
        except queue.Empty:
            response = None
        try:
            if response is None or response.get("_closed") or response.get("_stream_end"):
                return
            frame = self._response_frame(request_id, response, started, queue_ms)
            frame["transfer_ms"] = 0
            frame["duration_ms"] = queue_ms + int(frame.get("exec_ms", 0))
            self._remember(request_id, frame)
            if self.log:
                self.log.event(
                    "event_request_late_result",
                    level="warning",
                    request_id=request_id,
                    status=frame.get("status"),
                    duration_ms=frame.get("duration_ms"),
                )
        finally:
            with self._state_lock:
                self._waiters.pop(request_id, None)
            self.ciw.forget(request_id)

    def _remember(self, request_id: str, frame: dict[str, Any]) -> None:
        with self._state_lock:
            now = time.monotonic()
            self.receipts[request_id] = (now, frame)
            while len(self.receipts) > RECEIPT_LIMIT:
                self.receipts.popitem(last=False)
            cutoff = now - RECEIPT_TTL
            for key in list(self.receipts):
                if self.receipts[key][0] < cutoff:
                    self.receipts.pop(key, None)
                else:
                    break

    def _error_frame(
        self,
        request_id: str,
        code: str,
        message: str,
        retryable: bool,
        *,
        executed: bool = False,
    ) -> dict[str, Any]:
        return {
            "type": protocol.ERROR,
            "request_id": request_id,
            "status": protocol.STATUS_TIMEOUT if code == "timeout" else code.lower(),
            "error": {
                "code": code,
                "message": message,
                "repr": message,
                "retryable": retryable,
            },
            "duration_ms": 0,
            "executed": executed,
        }

    def _busy_frame(self, request_id: str, state: str, started: float) -> dict[str, Any]:
        with self.lock:
            running = self.running.message.get("request_id") if self.running else None
        return {
            "type": protocol.BUSY,
            "request_id": request_id,
            "state": state,
            "queue_depth": self.jobs.qsize(),
            "running_request": running,
            "waited_ms": int((time.monotonic() - started) * 1000),
        }

    # ---------- session messages ----------

    def handle(self, session: Session, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind in {
            protocol.X11_DIAGNOSE,
            protocol.X11_SCREENSHOT,
            protocol.X11_KEYMAP,
            protocol.X11_CLICK,
            protocol.X11_KEY,
            protocol.X11_CLOSE_WINDOW,
            protocol.X11_TYPE_TEXT,
            protocol.X11_SCROLL,
            protocol.X11_DRAG,
            protocol.X11_HOVER,
            protocol.X11_ACTIVATE_WINDOW,
        }:
            request_id = str(message.get("request_id") or protocol.new_request_id())
            try:
                timeout = _number_field(
                    message.get("timeout"),
                    default=5.0,
                    field="timeout",
                )
            except ValueError as exc:
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {"code": "PROTOCOL_ERROR", "message": str(exc)},
                    }
                )
                return
            if timeout <= 0:
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {
                            "code": "PROTOCOL_ERROR",
                            "message": "timeout must be greater than zero",
                        },
                    }
                )
                return
            self.x11.submit(session, message, request_id=request_id, timeout=timeout)
            return
        if kind in {protocol.EXEC, protocol.OP, protocol.EXIT}:
            request_id = str(message.get("request_id") or protocol.new_request_id())
            message["request_id"] = request_id
            if self.log:
                self.log.event(
                    "event_request_received",
                    request_id=request_id,
                    kind=kind,
                    op=message.get("op"),
                    name=message.get("name"),
                    namespace=message.get("namespace"),
                    session=session.session_id,
                    queue=bool(message.get("queue", True)),
                )
            if not message.get("queue", True):
                if self._busy():
                    if self.log:
                        self.log.event(
                            "event_request_rejected",
                            request_id=request_id,
                            session=session.session_id,
                            reason="busy",
                        )
                    session.send(self._busy_frame(request_id, "busy", time.monotonic()))
                    return
                probe_id = "p_" + secrets.token_hex(6)
                if not self.ciw.ping(probe_id, 1.0):
                    if self.log:
                        self.log.event(
                            "event_request_rejected",
                            request_id=request_id,
                            session=session.session_id,
                            reason="unknown",
                        )
                    session.send(self._busy_frame(request_id, "unknown", time.monotonic()))
                    return
            job = Job(
                session=session,
                message=message,
                received_at=time.time(),
                received_mono=time.monotonic(),
                reply=session.send,
            )
            rejected = False
            with self.lock:
                if not message.get("queue", True) and (
                    self.running is not None or not self.jobs.empty()
                ):
                    rejected = True
                else:
                    try:
                        self.jobs.put_nowait(job)
                    except queue.Full:
                        rejected = True
            if rejected:
                if self.log:
                    self.log.event(
                        "event_request_rejected",
                        request_id=request_id,
                        session=session.session_id,
                        reason="queue_full",
                    )
                session.send(self._busy_frame(request_id, "busy", time.monotonic()))
            return
        if kind == protocol.XFER_GET:
            request_id = str(message.get("request_id") or protocol.new_request_id())
            xfer_id = str(message.get("xfer_id") or "")
            xfer_kind = str(message.get("kind") or "list")
            total = message.get("total", "-")
            if not xfer_id:
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {"code": "PROTOCOL_ERROR", "message": "missing xfer_id"},
                    }
                )
                return
            with self._state_lock:
                self._transfers[xfer_id] = {
                    "session": session,
                    "request_id": request_id,
                    "kind": xfer_kind,
                    "total": total,
                    "chunks": 0,
                    "started": time.monotonic(),
                    "nested": True,
                }
            session.queue_xfer(
                {
                    "kind": "begin",
                    "request_id": request_id,
                    "xfer_id": xfer_id,
                    "xfer_kind": xfer_kind,
                    "total": _total_or_none(total),
                }
            )
            return
        if kind == protocol.ARG_BEGIN:
            arg_id = str(message.get("arg_id") or "")
            self.ciw.send_line(
                "ARG_BEGIN {} {} {} {}".format(
                    arg_id,
                    message.get("kind", "list"),
                    message.get("total", "-"),
                    session.session_id,
                )
            )
            return
        if kind == protocol.ARG_CHUNK:
            arg_id = str(message.get("arg_id") or "")
            seq = _integer_field(message.get("seq"), default=0, field="seq")
            payload = jsoncodec.dumps(
                message.get("data") or {},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            waiter = self.ciw.arg_waiter(arg_id)
            try:
                self.ciw.send_line(f"ARG_CHUNK {arg_id} {seq} {session.session_id} {payload}")
                try:
                    reply = waiter.get(timeout=15.0)
                except queue.Empty:
                    reply = {"error": True, "seq": "timeout"}
            finally:
                self.ciw.forget_arg(arg_id)
            if self.log:
                self.log.event(
                    "event_arg_end",
                    arg_id=arg_id,
                    session=session.session_id,
                    status="error" if reply.get("error") else "ok",
                )
            if reply.get("error"):
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": arg_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {
                            "code": "ARG_ERROR",
                            "message": _error_text(str(reply.get("seq", ""))),
                        },
                    }
                )
            else:
                session.send({"type": protocol.ARG_ACK, "arg_id": arg_id, "seq": seq})
            return
        if kind == protocol.ARG_END:
            arg_id = str(message.get("arg_id") or "")
            waiter = self.ciw.arg_waiter(arg_id)
            try:
                self.ciw.send_line(f"ARG_END {arg_id} {session.session_id}")
                try:
                    reply = waiter.get(timeout=15.0)
                except queue.Empty:
                    reply = {"error": True, "seq": "timeout"}
            finally:
                self.ciw.forget_arg(arg_id)
            if reply.get("error"):
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": arg_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {
                            "code": "ARG_ERROR",
                            "message": _error_text(str(reply.get("seq", ""))),
                        },
                    }
                )
            else:
                session.send({"type": protocol.ARG_ACK, "arg_id": arg_id, "seq": -1})
            return
        if kind == protocol.RELEASE:
            ref_id = str(message.get("ref_id") or "")
            if ref_id:
                self.ciw.send_line(f"RELEASE {ref_id} {session.session_id}")
            return
        if kind == protocol.RELEASE_BATCH:
            ref_ids = [str(item) for item in message.get("ref_ids", []) if str(item)]
            if ref_ids:
                self.ciw.send_line(f"RELEASE_BATCH {session.session_id} {' '.join(ref_ids)}")
            return
        if kind == protocol.BUSY:
            request_id = str(message.get("request_id") or protocol.new_request_id())
            started = time.monotonic()
            if self._busy():
                session.send(self._busy_frame(request_id, "busy", started))
                return
            probe_id = "p_" + secrets.token_hex(6)
            ok = self.ciw.ping(
                probe_id,
                _number_field(message.get("timeout"), default=1.0, field="timeout"),
            )
            session.send(self._busy_frame(request_id, "idle" if ok else "unknown", started))
            return
        if kind == protocol.QUERY:
            request_id = str(message.get("request_id") or "")
            with self._state_lock:
                receipt = self.receipts.get(request_id)
            if receipt is None:
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": request_id,
                        "status": protocol.STATUS_REJECTED,
                        "error": {
                            "code": "RECEIPT_NOT_FOUND",
                            "message": f"no receipt for {request_id}",
                        },
                    }
                )
            else:
                session.send(receipt[1])
            return
        if kind == protocol.BYE:
            session.release()
            return
        if kind == protocol.HELLO:
            if message.get("protocol") != protocol.PROTOCOL_VERSION:
                session.send(
                    {
                        "type": protocol.ERROR,
                        "request_id": None,
                        "status": protocol.STATUS_REJECTED,
                        "error": {"code": "PROTOCOL_ERROR", "message": "protocol mismatch"},
                    }
                )
                return
            inline, chunk = self._apply_session_limits(session, message)
            self._log_session_start(message, session.session_id)
            session.send(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "instance": self.display,
                    "session_id": session.session_id,
                    "inline": inline,
                    "chunk": chunk,
                    "agent_version": VERSION,
                    "version": VERSION,
                    **self._hello_log_fields(),
                }
            )
            return
        session.send(
            {
                "type": protocol.ERROR,
                "request_id": message.get("request_id"),
                "status": protocol.STATUS_REJECTED,
                "error": {
                    "code": "PROTOCOL_ERROR",
                    "message": f"unsupported message type: {kind}",
                },
            }
        )

    def _apply_session_limits(self, session: Session, hello: dict[str, Any]) -> tuple[int, int]:
        inline = protocol.clamp_inline_budget(hello.get("inline"))
        chunk = protocol.clamp_chunk_size(hello.get("chunk"))
        session.chunk = chunk
        self.ciw.send_line(f"INLINE {session.session_id} {inline}")
        self.ciw.send_line(f"CHUNK {session.session_id} {chunk}")
        return inline, chunk


def build_parser(lang: str | None = None) -> argparse.ArgumentParser:
    lang = lang or detect_language()
    strings = strings_for(lang)
    parser = parser_class(lang)(description=strings["agent_description"])
    parser.add_argument(
        "--transport",
        choices=("unix",),
        default=None,
        help=strings["agent_transport"],
    )
    parser.add_argument(
        "--runtime-dir",
        default=None,
        help=strings["runtime_dir_help"],
    )
    parser.add_argument("--label", default=None, help=strings["agent_label"])
    parser.add_argument(
        "--code",
        default=None,
        help=strings["agent_code"],
    )
    parser.add_argument(
        "--ciw-pid",
        type=int,
        default=None,
        help=strings["agent_ciw_pid"],
    )
    parser.add_argument(
        "--log-dir",
        default=None,
        help=strings["log_dir_help"],
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help=strings["log_level_help"],
    )
    parser.add_argument(
        "--log-max-bytes",
        type=int,
        default=None,
        help=strings["log_max_bytes_help"],
    )
    parser.add_argument(
        "--log-code",
        action=BooleanOptionalAction,
        default=None,
        help=strings["agent_log_code"],
    )
    add_language_options(parser, strings)
    finalize_parser(parser, strings)
    return parser


def main(argv: list[str] | None = None) -> int:
    config = server_config.load()
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser(prescan_language(arguments))
    args = parser.parse_args(arguments)
    resolve_language(args, parser)
    runtime = server_config.pick(
        args.runtime_dir,
        "SKILL_CONNECT_RUNTIME_DIR",
        config.get("runtime_dir"),
    )
    agent = Agent(
        # shell 不会替命令行参数展开 "~"，这里统一处理。
        runtime=Path(runtime).expanduser() if runtime else None,
        transport=args.transport,
        label=args.label,
        code=args.code,
        ciw_pid=args.ciw_pid,
        log_dir=server_config.pick(
            args.log_dir,
            "SKILL_CONNECT_LOG_DIR",
            config.get("log_dir"),
        ),
        log_level=server_config.pick(
            args.log_level,
            "SKILL_CONNECT_LOG_LEVEL",
            config.get("log_level"),
        ),
        log_max_bytes=server_config.pick(
            args.log_max_bytes,
            "SKILL_CONNECT_LOG_MAX_BYTES",
            config.get("log_max_bytes"),
        ),
        log_code=server_config.pick(
            args.log_code,
            "SKILL_CONNECT_LOG_CODE",
            config.get("log_code"),
        ),
        x11_config=X11Config.from_mapping(config),
    )

    def _graceful(signum: int, frame: object) -> None:
        # EXIT_GO 发出后 CIW 退出会向 Agent 发信号；收尾已在线程里完成，
        # 这里直接放行即可，避免抢占客户端回复与清理。
        if agent._exit_go_sent.is_set():
            return
        agent._cleanup()
        os._exit(0)

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None:
            signal.signal(signum, _graceful)
    try:
        agent.start()
    except AgentStartError as exc:
        print(f"skill-connect agent: {exc.code}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        pass
    finally:
        agent._cleanup()
    return 0
