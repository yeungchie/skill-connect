"""Server-side Bridge: stdio frames <-> Agent unix sockets.

One Bridge per SSH session. It handles HELLO/LIST itself and forwards every
other frame to the Agent that owns the requested instance.
"""

import argparse
import contextlib
import json
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

if __package__:
    from . import protocol, server_log
else:  # pragma: no cover - installed script mode
    from importlib import import_module

    protocol = import_module("protocol")
    server_log = import_module("server_log")

VERSION = "0.1.0"


def default_runtime_dir() -> Path:
    override = os.environ.get("SKILL_CONNECT_RUNTIME_DIR")
    if override:
        return Path(override)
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


def pid_alive(pid: int | None) -> bool:
    if pid is None:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def read_instances(runtime: Path) -> list[dict[str, Any]]:
    directory = runtime / "instances"
    if not directory.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        data.setdefault("instance_id", path.stem)
        result.append(data)
    return result


def find_instance(runtime: Path, code: str) -> dict[str, Any] | None:
    wanted = normalize_code(code)
    path = runtime / "instances" / f"{wanted}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    data.setdefault("instance_id", wanted)
    return data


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
        emit: Callable[[dict[str, Any]], None],
        *,
        bridge_id: str = "",
        bridge_log: str = "",
        bridge_log_dir: str = "",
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
        self.agent_pid: Any = None
        self.writer.write(
            {
                "type": protocol.HELLO,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": session_id,
                "inline": inline,
                "bridge_id": bridge_id,
                "bridge_pid": os.getpid(),
                "bridge_log": bridge_log,
                "bridge_log_dir": bridge_log_dir,
            }
        )
        reply = self.reader.read()
        if reply is None or reply.get("type") != protocol.HELLO_ACK:
            raise OSError(f"agent {self.code} refused the handshake")
        self.agent_log = str(reply.get("agent_log") or "")
        self.agent_log_dir = str(reply.get("agent_log_dir") or "")
        self.agent_pid = reply.get("agent_pid")
        self.thread = threading.Thread(target=self._read_loop, name="agent-reader", daemon=True)
        self.thread.start()

    def _read_loop(self) -> None:
        try:
            while True:
                message = self.reader.read()
                if message is None:
                    break
                self.emit(message)
        except (OSError, protocol.WireError):
            pass
        finally:
            self.closed.set()

    def send(self, message: dict[str, Any]) -> None:
        self.writer.write(message)

    def close(self) -> None:
        self.closed.set()
        with contextlib.suppress(Exception):
            self.writer.write({"type": protocol.BYE})
        with contextlib.suppress(OSError):
            self.sock.close()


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
    ) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.runtime = runtime or default_runtime_dir()
        self.session_id = protocol.new_session_id()
        self.bridge_id = "b_" + secrets.token_hex(6)
        self.inline = protocol.DEFAULT_INLINE_BUDGET
        self._write_lock = threading.Lock()
        self.out = protocol.FrameWriter(stdout, lock=self._write_lock)
        self.links: dict[str, AgentLink] = {}
        self.link_locks: dict[str, threading.Lock] = {}
        self.links_lock = threading.Lock()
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

    def run(self) -> None:
        self.log.event(
            "event_bridge_start",
            bridge_id=self.bridge_id,
            session_id=self.session_id,
            runtime=str(self.runtime),
        )
        self.stdout.write(protocol.MAGIC)
        self.stdout.flush()
        reader = protocol.FrameReader(self.stdin)
        try:
            while True:
                message = reader.read()
                if message is None:
                    break
                if not self._handle(message):
                    break
        except (OSError, protocol.WireError):
            pass
        finally:
            self._close_links()
            self.log.event(
                "event_bridge_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
            )
            self.log.close()

    def _handle(self, message: dict[str, Any]) -> bool:
        kind = message.get("type")
        if kind == protocol.HELLO:
            try:
                inline = int(message.get("inline", protocol.DEFAULT_INLINE_BUDGET))
            except (TypeError, ValueError):
                inline = protocol.DEFAULT_INLINE_BUDGET
            self.inline = max(4096, min(inline, 4 * 1024 * 1024))
            self.out.write(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "server_version": VERSION,
                    "session_id": self.session_id,
                    "max_frame": protocol.DEFAULT_MAX_FRAME,
                    "inline": self.inline,
                    "bridge_id": self.bridge_id,
                    "bridge_log": self.log.log_file,
                    "bridge_log_dir": self.log.log_dir,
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
        code = normalize_code(str(message.get("instance") or ""))
        link = self._link(code, request_id=message.get("request_id"))
        if link is None:
            self._error(
                message.get("request_id"),
                "SESSION_GONE",
                f"instance {code or '?'} is not available",
            )
            return True
        try:
            link.send(message)
        except OSError:
            self._drop(code)
            self._error(
                message.get("request_id"),
                "SESSION_GONE",
                f"instance {code} closed",
            )
        return True

    def _list_instances(self) -> list[dict[str, Any]]:
        hostname = socket.gethostname()
        result = []
        for entry in read_instances(self.runtime):
            code = normalize_code(str(entry.get("instance_id") or ""))
            agent_alive = pid_alive(_as_int(entry.get("pid")))
            ciw_alive = pid_alive(_as_int(entry.get("ciw_pid")))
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
        lock = self._lock_for(code)
        with lock:
            link = self.links.get(code)
            if link is not None and not link.closed.is_set():
                return link
            entry = find_instance(self.runtime, code)
            if entry is None:
                return None
            agent_alive = pid_alive(_as_int(entry.get("pid")))
            ciw_alive = pid_alive(_as_int(entry.get("ciw_pid")))
            if not (agent_alive and ciw_alive):
                return None
            try:
                link = AgentLink(
                    entry,
                    self.session_id,
                    self.inline,
                    self.out.write,
                    bridge_id=self.bridge_id,
                    bridge_log=self.log.log_file,
                    bridge_log_dir=self.log.log_dir,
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
            with self.links_lock:
                self.links[code] = link
            self.log.event(
                "event_bridge_link_start",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=code,
                agent_pid=link.agent_pid,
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

    def _drop(self, code: str) -> None:
        with self.links_lock:
            link = self.links.pop(code, None)
        if link is not None:
            link.close()
            self.log.event(
                "event_bridge_link_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=code,
            )

    def _error(self, request_id: str | None, code: str, message: str) -> None:
        self.out.write(
            {
                "type": protocol.ERROR,
                "request_id": request_id,
                "status": protocol.STATUS_REJECTED,
                "error": {"code": code, "message": message, "repr": message},
            }
        )

    def _close_links(self) -> None:
        with self.links_lock:
            links = list(self.links.values())
            self.links.clear()
        for link in links:
            link.close()
            self.log.event(
                "event_bridge_link_stop",
                bridge_id=self.bridge_id,
                session_id=self.session_id,
                code=link.code,
            )


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="skill-connect Bridge")
    parser.add_argument("--runtime-dir", default=None)
    parser.add_argument("--log-dir", default=None)
    parser.add_argument("--log-level", default=None)
    parser.add_argument("--log-max-bytes", type=int, default=None)
    parser.add_argument(
        "--no-group-read",
        dest="group_read",
        action="store_false",
        default=None,
    )
    args = parser.parse_args(argv)
    Bridge(
        sys.stdin.buffer,
        sys.stdout.buffer,
        runtime=Path(args.runtime_dir) if args.runtime_dir else None,
        log_dir=args.log_dir,
        log_level=args.log_level,
        log_max_bytes=args.log_max_bytes,
        group_read=args.group_read,
    ).run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
