"""Local same-machine transport: connect straight to an Agent socket."""

import contextlib
import json
import os
import queue
import socket
import threading
from pathlib import Path
from typing import Any

from .. import protocol
from ..errors import InstanceNotFound, SessionGone
from ._pump import ReaderPump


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


def read_instance(code: str, runtime: Path | None = None) -> dict[str, Any]:
    runtime = runtime or default_runtime_dir()
    path = runtime / "instances" / f"{normalize_code(code)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise InstanceNotFound(f"no live instance {code!r}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SessionGone(f"instance registry entry is unreadable: {path}") from exc
    return data


def list_instances(runtime: Path | None = None) -> list[dict[str, Any]]:
    runtime = runtime or default_runtime_dir()
    directory = runtime / "instances"
    if not directory.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        data.setdefault("instance_id", path.stem)
        entries.append(data)
    return entries


class LocalTransport:
    def __init__(self, code: str, *, runtime: Path | None = None) -> None:
        entry = read_instance(code, runtime)
        address = str(entry.get("socket", ""))
        if not address:
            raise SessionGone(f"instance {code!r} has no socket address")
        self.code = normalize_code(code)
        if address.startswith("tcp:"):
            _, host, port = address.split(":", 2)
            self.sock = socket.create_connection((host, int(port)), timeout=10.0)
        else:
            self.sock = socket.socket(protocol.unix_family(), socket.SOCK_STREAM)
            self.sock.settimeout(10.0)
            self.sock.connect(address)
        self.sock.settimeout(None)
        self._writer = protocol.FrameWriter(self.sock.makefile("wb"), lock=threading.Lock())
        self._pump = ReaderPump(self.sock.makefile("rb"))
        self._pump.start()

    def send(self, message: dict[str, Any]) -> None:
        try:
            self._writer.write(message)
        except OSError as exc:
            raise SessionGone(f"agent connection closed: {self.code}") from exc

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self._pump.recv(timeout)

    def expect(self, key: str) -> queue.Queue[Any]:
        return self._pump.expect(key)

    def release(self, key: str) -> None:
        self._pump.release(key)

    def close(self) -> None:
        self._pump.close()
        with contextlib.suppress(Exception):
            self._writer.write({"type": protocol.BYE})
        with contextlib.suppress(OSError):
            self.sock.close()
        self._pump.join()
