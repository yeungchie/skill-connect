"""Server-side Bridge: stdio frames <-> Agent unix sockets.

One Bridge per SSH session. It handles HELLO/LIST itself and forwards every
other frame to the Agent that owns the requested instance.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import secrets
import signal
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

from .. import __version__ as VERSION
from .. import protocol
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
from .files import FileService
from .run import RunService

_FILE_KINDS = frozenset(
    {
        protocol.FILE_OPEN,
        protocol.FILE_READ,
        protocol.FILE_WRITE,
        protocol.FILE_SEEK,
        protocol.FILE_TRUNCATE,
        protocol.FILE_CLOSE,
    }
)
WATCHDOG_INTERVAL = 1.0
PENDING_REQUEST_KINDS = {
    protocol.EXEC,
    protocol.OP,
    protocol.EXIT,
    protocol.XFER_GET,
    protocol.QUERY,
    protocol.BUSY,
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
}
PENDING_ARGUMENT_KINDS = {protocol.ARG_CHUNK, protocol.ARG_END}
ARGUMENT_KINDS = {
    protocol.ARG_BEGIN,
    protocol.ARG_CHUNK,
    protocol.ARG_END,
    protocol.ARG_ABORT,
}
TERMINAL_FRAME_KINDS = {
    protocol.RES_DATA,
    protocol.RES_END,
    protocol.ERROR,
    protocol.BUSY,
    protocol.ACK,
    protocol.RES_BINARY_END,
    "ARG_ABORT",
}

# 共享实现见 _runtime；这里保留原名字，避免调用点和测试跟着改。
default_runtime_dir = _runtime.runtime_dir
normalize_code = _runtime.normalize_code
process_start_ticks = _runtime.process_start_ticks
process_alive = _runtime.process_alive
read_instances = _runtime.read_instances
find_instance = _runtime.find_instance


def entry_alive(entry: dict[str, Any]) -> tuple[bool, bool]:
    """Return (agent_alive, ciw_alive); unknown states count as alive."""
    agent = process_alive(
        _as_int(entry.get("pid")),
        _as_int(entry.get("agent_start_ticks")),
    )
    ciw = process_alive(
        _as_int(entry.get("ciw_pid")),
        _as_int(entry.get("ciw_start_ticks")),
    )
    return agent is not False, ciw is not False


def connect_socket(address: str) -> socket.socket:
    if address.startswith("tcp:"):
        _, host, port = address.split(":", 2)
        return socket.create_connection((host, int(port)), timeout=10.0)
    sock = socket.socket(protocol.unix_family(), socket.SOCK_STREAM)
    sock.settimeout(10.0)
    sock.connect(address)
    return sock


class AgentLink:
    def __init__(
        self,
        entry: dict[str, Any],
        session_id: str,
        inline: int,
        chunk: int,
        emit: Callable[[dict[str, Any]], None],
        *,
        bridge_id: str = "",
        bridge_log: str = "",
        bridge_log_dir: str = "",
        client_version: str = "",
    ) -> None:
        address = str(entry.get("socket") or "")
        if not address:
            raise OSError("instance has no socket address")
        self.code = normalize_code(str(entry.get("instance_id") or entry.get("code") or ""))
        self.sock = connect_socket(address)
        self.sock.settimeout(None)
        self.reader = protocol.FrameReader(self.sock.makefile("rb"))
        self.writer = protocol.FrameWriter(self.sock.makefile("wb"), lock=threading.Lock())
        self.emit = emit
        self.closed = threading.Event()
        self.agent_log = ""
        self.agent_log_dir = ""
        self.agent_version = ""
        self.agent_pid = _as_int(entry.get("pid"))
        self.agent_start_ticks = _as_int(entry.get("agent_start_ticks"))
        self.ciw_pid = _as_int(entry.get("ciw_pid"))
        self.ciw_start_ticks = _as_int(entry.get("ciw_start_ticks"))
        self.pending: dict[str, str] = {}
        self._pending_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed_once = False
        self.writer.write(
            {
                "type": protocol.HELLO,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": session_id,
                "inline": inline,
                "chunk": chunk,
                "bridge_id": bridge_id,
                "bridge_pid": os.getpid(),
                "bridge_log": bridge_log,
                "bridge_log_dir": bridge_log_dir,
                "bridge_version": VERSION,
                "client_version": client_version,
            }
        )
        reply = self.reader.read()
        if not isinstance(reply, dict) or reply.get("type") != protocol.HELLO_ACK:
            raise OSError(f"agent {self.code} refused the handshake")
        self.agent_version = (
            _version_field(reply.get("agent_version")) or _version_field(reply.get("version")) or ""
        )
        self.agent_log = str(reply.get("agent_log") or "")
        self.agent_log_dir = str(reply.get("agent_log_dir") or "")
        reply_pid = _as_int(reply.get("agent_pid"))
        if reply_pid is not None:
            self.agent_pid = reply_pid
        self.thread = threading.Thread(target=self._read_loop, name="agent-reader", daemon=True)
        self.thread.start()

    def _read_loop(self) -> None:
        try:
            while True:
                message = self.reader.read()
                if message is None:
                    break
                if isinstance(message, protocol.BinaryFrame):
                    if message.meta.get("type") != protocol.RES_BINARY_CHUNK:
                        raise protocol.WireError("unsupported binary frame on agent link")
                elif not isinstance(message, dict):
                    raise protocol.WireError("invalid frame on agent link")
                self._forget_pending(message)
                self.emit(message)
        except (OSError, protocol.WireError, protocol.FrameTooLarge):
            pass
        finally:
            self.close(notify=True, say_bye=False, reason="agent connection closed")

    def send(self, message: dict[str, Any]) -> None:
        key = self._pending_key(message)
        if key:
            with self._pending_lock:
                self.pending[key] = str(message.get("type") or "")
        self.writer.write(message)

    def _pending_key(self, message: dict[str, Any]) -> str:
        kind = str(message.get("type") or "")
        if kind in PENDING_REQUEST_KINDS:
            return str(message.get("request_id") or "")
        if kind in PENDING_ARGUMENT_KINDS:
            return str(message.get("arg_id") or "")
        return ""

    def _forget_pending(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        meta = protocol.frame_meta(message)
        kind = str(meta.get("type") or "")
        if kind == "ARG_ACK":
            key = str(meta.get("arg_id") or "")
        elif kind in TERMINAL_FRAME_KINDS:
            key = str(meta.get("request_id") or "")
        else:
            return
        if not key:
            return
        with self._pending_lock:
            self.pending.pop(key, None)

    def pending_count(self) -> int:
        with self._pending_lock:
            return len(self.pending)

    def _fail_pending(self, reason: str, *, notify: bool) -> None:
        with self._pending_lock:
            pending = list(self.pending.items())
            self.pending.clear()
        if not notify:
            return
        display = protocol.display_code(self.code)
        for key, kind in pending:
            is_argument = kind in PENDING_ARGUMENT_KINDS
            executed = kind in {protocol.EXEC, protocol.OP, protocol.EXIT}
            message = (
                f"argument upload interrupted: instance {display} is gone ({reason})"
                if is_argument
                else f"instance {display} is gone before replying ({reason})"
            )
            frame = {
                "type": protocol.ERROR,
                "request_id": key,
                "status": protocol.STATUS_ERROR,
                "error": {
                    "code": "INSTANCE_GONE",
                    "message": message,
                    "repr": message,
                    "retryable": False,
                    "details": {
                        "instance": display,
                        "reason": reason,
                    },
                },
                "executed": executed,
            }
            # 客户端可能已经退出；不能因为补错误帧失败而影响 Bridge 清理。
            with contextlib.suppress(Exception):
                self.emit(frame)

    def dead_reason(self) -> str | None:
        if self.closed.is_set():
            return "agent link is closed"
        agent = process_alive(self.agent_pid, self.agent_start_ticks)
        if agent is False:
            return f"agent pid {self.agent_pid} exited"
        ciw = process_alive(self.ciw_pid, self.ciw_start_ticks)
        if ciw is False:
            return f"CIW pid {self.ciw_pid} exited"
        return None

    def close(
        self,
        *,
        notify: bool = True,
        say_bye: bool = False,
        reason: str = "agent connection closed",
    ) -> None:
        with self._close_lock:
            if self._closed_once:
                return
            self._closed_once = True
        self.closed.set()
        if say_bye:
            # BYE 只是礼貌通知；对端不读时不能让它阻塞清理。
            with contextlib.suppress(Exception):
                self.sock.settimeout(0.2)
                self.writer.write({"type": protocol.BYE})
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.sock.close()
        # 先断开 Agent 侧，再向客户端补错误；即使客户端暂时不读，
        # Agent 的 socket 也已经释放。
        self._fail_pending(reason, notify=notify)


class Bridge:
    def __init__(
        self,
        stdin: BinaryIO,
        stdout: BinaryIO,
        *,
        runtime: Path | None = None,
        log_dir: str | None = None,
        log_level: str | None = None,
        log_max_bytes: int | None = None,
        group_read: bool | None = None,
        log_code: bool | None = None,
    ) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.runtime = Path(os.path.expanduser(str(runtime or default_runtime_dir())))
        self.session_id = protocol.new_session_id()
        self.bridge_id = "b_" + secrets.token_hex(6)
        self.inline = protocol.DEFAULT_INLINE_BUDGET
        self.chunk = protocol.DEFAULT_CHUNK_SIZE
        self._client_version: str | None = None
        self._write_lock = threading.Lock()
        self.out = protocol.FrameWriter(stdout, lock=self._write_lock)
        self.links: dict[str, AgentLink] = {}
        self.link_locks: dict[str, threading.Lock] = {}
        self.links_lock = threading.Lock()
        self._watchdog_stop = threading.Event()
        self._watchdog = threading.Thread(
            target=self._watchdog_loop,
            name="agent-watchdog",
            daemon=True,
        )
        self.log = server_log.Logger(
            "bridge",
            self.runtime,
            log_dir=log_dir,
            level=log_level,
            max_bytes=log_max_bytes,
            group_read=group_read,
            prefix=("bridges", f"bridge-{os.getpid()}"),
            version=VERSION,
            protocol=protocol.PROTOCOL_VERSION,
        )
        self.runs = RunService(
            self.out.write,
            logger=self.log,
            log_code=log_code,
        )
        self.files = FileService(self.out.write)

    def run(self) -> None:
        self.log.event(
            "event_bridge_start",
            bridge_id=self.bridge_id,
            session_id=self.session_id,
            runtime=str(self.runtime),
        )
        self.stdout.write(protocol.MAGIC)
        self.stdout.flush()
        self._watchdog.start()
        reader = protocol.FrameReader(self.stdin)
        try:
            while True:
                message = reader.read()
                if message is None:
                    break
                if not self._handle(message):
                    break
        except (OSError, protocol.WireError, protocol.FrameTooLarge):
            pass
        finally:
            self._watchdog_stop.set()
            self._watchdog.join(timeout=2.0)
            self.runs.close()
            self.files.close()
            self._close_links()
            self.log.event(
                "event_bridge_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
            )
            self.log.close()

    def _handle(self, message: dict[str, Any] | protocol.BinaryFrame) -> bool:
        if isinstance(message, protocol.BinaryFrame):
            kind = message.meta.get("type")
            if kind in {protocol.RUN, protocol.RUN_INPUT, protocol.RUN_CANCEL}:
                self.runs.handle(message)
            elif kind in _FILE_KINDS:
                self.files.handle(message)
            else:
                self._error(
                    message.meta.get("request_id"),
                    "PROTOCOL_ERROR",
                    f"unsupported binary frame: {kind}",
                )
            return True
        kind = message.get("type")
        if kind == protocol.HELLO:
            if message.get("protocol") != protocol.PROTOCOL_VERSION:
                self._error(
                    None,
                    "PROTOCOL_ERROR",
                    f"protocol mismatch: bridge {protocol.PROTOCOL_VERSION}, "
                    f"client {message.get('protocol')}",
                )
                return False
            self.inline = protocol.clamp_inline_budget(message.get("inline"))
            self.chunk = protocol.clamp_chunk_size(message.get("chunk"))
            self._client_version = _version_field(message.get("client_version"))
            self.runs.configure(inline=self.inline, chunk=self.chunk)
            self.log.event(
                "event_bridge_hello",
                level="debug",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                client_version=self._client_version,
                bridge_version=VERSION,
            )
            if self._client_version and self._client_version != VERSION:
                self.log.event(
                    "event_version_skew",
                    level="warning",
                    bridge_id=self.bridge_id,
                    session_id=self.session_id,
                    client_version=self._client_version,
                    bridge_version=VERSION,
                )
            self.out.write(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "bridge_version": VERSION,
                    "server_version": VERSION,
                    "session_id": self.session_id,
                    "max_frame": protocol.DEFAULT_MAX_FRAME,
                    "inline": self.inline,
                    "chunk": self.chunk,
                    "bridge_id": self.bridge_id,
                    "bridge_log": self.log.log_file,
                    "bridge_log_dir": self.log.log_dir,
                    "encoding": self.runs.encoding,
                    "runtime": os.path.abspath(str(self.runtime)),
                }
            )
            return True
        if kind == protocol.LIST:
            self.log.event(
                "event_bridge_list",
                level="debug",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
            )
            self.out.write(
                {
                    "type": protocol.LIST_RESULT,
                    "request_id": message.get("request_id"),
                    "instances": self._list_instances(),
                }
            )
            return True
        if kind == protocol.BYE:
            return False
        if kind == protocol.DETACH:
            code = normalize_code(str(message.get("instance") or ""))
            if code:
                self._drop(code, reason="client detached", notify=False)
            return True
        if kind in {protocol.RUN, protocol.RUN_INPUT, protocol.RUN_CANCEL}:
            self.runs.handle(message)
            return True
        if kind in _FILE_KINDS:
            self.files.handle(message)
            return True
        code = normalize_code(str(message.get("instance") or ""))
        link = self._link(code, request_id=message.get("request_id"))
        if link is None:
            arg_id = message.get("arg_id") if kind in ARGUMENT_KINDS else None
            self._error(
                message.get("request_id") or arg_id,
                "INSTANCE_GONE",
                f"instance {code or '?'} is not available",
                status=protocol.STATUS_ERROR,
                arg_id=arg_id,
            )
            return True
        try:
            link.send(message)
        except OSError:
            # send() 已经把这个请求记入 pending；_drop 会统一补错误，
            # 不再额外发一帧，避免同一个 request_id 收到两条冲突结果。
            self._drop(
                code,
                expected=link,
                reason=f"send to instance {code} failed",
                notify=True,
                say_bye=False,
            )
        return True

    def _list_instances(self) -> list[dict[str, Any]]:
        hostname = socket.gethostname()
        result = []
        for entry in read_instances(self.runtime):
            code = normalize_code(str(entry.get("instance_id") or ""))
            agent_alive, ciw_alive = entry_alive(entry)
            if not (agent_alive and ciw_alive):
                continue
            result.append(
                {
                    "code": protocol.display_code(code),
                    "label": entry.get("label", ""),
                    "pid": entry.get("pid"),
                    "workdir": entry.get("workdir", ""),
                    "hostname": hostname,
                    "agent_alive": agent_alive,
                    "ciw_alive": ciw_alive,
                    "last_seen": entry.get("start_time"),
                    "agent_version": entry.get("agent_version", ""),
                    "origin": entry.get("origin") or "unknown",
                }
            )
        return result

    def _link(self, code: str, *, request_id: str | None) -> AgentLink | None:
        if not code:
            self._error(request_id, "PROTOCOL_ERROR", "frame has no instance code")
            return None
        with self.links_lock:
            link = self.links.get(code)
        if link is not None and not link.closed.is_set():
            return link
        if link is not None:
            # 已失效的 Link 不应继续留在表里；先摘掉，避免后续请求复用。
            self._drop(
                code,
                expected=link,
                reason="agent link closed",
                notify=True,
                say_bye=False,
            )
        lock = self._lock_for(code)
        with lock:
            link = self.links.get(code)
            if link is not None and not link.closed.is_set():
                return link
            entry = find_instance(self.runtime, code)
            if entry is None:
                return None
            agent_alive, ciw_alive = entry_alive(entry)
            if not (agent_alive and ciw_alive):
                return None
            try:
                link = AgentLink(
                    entry,
                    self.session_id,
                    self.inline,
                    self.chunk,
                    self.out.write,
                    bridge_id=self.bridge_id,
                    bridge_log=self.log.log_file,
                    bridge_log_dir=self.log.log_dir,
                    client_version=self._client_version or "",
                )
            except OSError:
                self.log.event(
                    "event_bridge_link_failed",
                    level="warning",
                    bridge_id=self.bridge_id,
                    session_id=self.session_id,
                    code=code,
                )
                return None
            if link.agent_version and link.agent_version != VERSION:
                self.log.event(
                    "event_version_skew",
                    level="warning",
                    bridge_id=self.bridge_id,
                    session_id=self.session_id,
                    code=code,
                    client_version=self._client_version,
                    bridge_version=VERSION,
                    agent_version=link.agent_version,
                    agent_log=link.agent_log,
                    agent_log_dir=link.agent_log_dir,
                )
            with self.links_lock:
                self.links[code] = link
            self.log.event(
                "event_bridge_link_start",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=code,
                bridge_version=VERSION,
                client_version=self._client_version,
                agent_version=link.agent_version or None,
                agent_pid=link.agent_pid,
                ciw_pid=link.ciw_pid,
                agent_log=link.agent_log,
                agent_log_dir=link.agent_log_dir,
            )
            return link

    def _lock_for(self, code: str) -> threading.Lock:
        with self.links_lock:
            lock = self.link_locks.get(code)
            if lock is None:
                lock = threading.Lock()
                self.link_locks[code] = lock
            return lock

    def _drop(
        self,
        code: str,
        *,
        expected: AgentLink | None = None,
        reason: str = "agent link closed",
        notify: bool = True,
        say_bye: bool = True,
    ) -> None:
        with self.links_lock:
            if expected is not None and self.links.get(code) is not expected:
                return
            link = self.links.pop(code, None)
        if link is not None:
            pending = link.pending_count()
            link.close(notify=notify, say_bye=say_bye, reason=reason)
            self.log.event(
                "event_bridge_link_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=code,
                reason=reason,
                pending=pending,
            )

    def _watchdog_loop(self) -> None:
        while not self._watchdog_stop.wait(WATCHDOG_INTERVAL):
            self._watchdog_once()

    def _watchdog_once(self) -> None:
        with self.links_lock:
            links = list(self.links.items())
        for code, link in links:
            reason = link.dead_reason()
            if reason is not None:
                self._drop(
                    code,
                    expected=link,
                    reason=reason,
                    notify=True,
                    say_bye=False,
                )

    def _error(
        self,
        request_id: str | None,
        code: str,
        message: str,
        *,
        status: str = protocol.STATUS_REJECTED,
        arg_id: str | None = None,
    ) -> None:
        frame = {
            "type": protocol.ERROR,
            "request_id": request_id,
            "status": status,
            "error": {"code": code, "message": message, "repr": message},
        }
        if arg_id is not None:
            frame["arg_id"] = arg_id
        self.out.write(frame)

    def _close_links(self) -> None:
        with self.links_lock:
            links = list(self.links.values())
            self.links.clear()
        for link in links:
            pending = link.pending_count()
            link.close(notify=False, say_bye=True, reason="bridge closing")
            self.log.event(
                "event_bridge_link_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=link.code,
                reason="bridge closing",
                pending=pending,
            )


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _version_field(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def build_parser(lang: str | None = None) -> argparse.ArgumentParser:
    lang = lang or detect_language()
    strings = strings_for(lang)
    parser = parser_class(lang)(description=strings["bridge_description"])
    parser.add_argument(
        "--runtime-dir",
        default=None,
        help=strings["runtime_dir_help"],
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
        "--no-group-read",
        dest="group_read",
        action="store_false",
        default=None,
        help=strings["bridge_no_group_read"],
    )
    parser.add_argument(
        "--log-code",
        action=BooleanOptionalAction,
        default=None,
        help=strings["bridge_log_code"],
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
    bridge = Bridge(
        sys.stdin.buffer,
        sys.stdout.buffer,
        runtime=Path(runtime) if runtime else None,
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
        group_read=args.group_read,
        log_code=server_config.pick(
            args.log_code,
            "SKILL_CONNECT_LOG_CODE",
            config.get("log_code"),
        ),
    )

    interrupted = False

    def _graceful(signum: int, frame: object) -> None:
        nonlocal interrupted
        if interrupted:
            return
        interrupted = True
        # 抛异常走 Bridge.run 的 finally，先终止 Client.run 子进程再收尾；
        # 不在信号处理器里直接拿锁，避免打断持锁的主线程造成死锁。
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signum, _graceful)
    try:
        bridge.run()
    except KeyboardInterrupt:
        return 0
    return 0
