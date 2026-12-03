"""System OpenSSH transport."""

import collections
import contextlib
import os
import shlex
import subprocess
import threading
from collections.abc import Sequence
from typing import Any

from .. import protocol
from ..errors import ConnectionClosed, TransportError, WireError
from ._pump import ReaderPump

DEFAULT_REMOTE_COMMAND = "~/.skill-connect/runtime/current/run-bridge.sh"


class SSHTransport:
    def __init__(
        self,
        destination: str,
        *,
        user: str | None = None,
        port: int | None = None,
        key: str | None = None,
        ssh_options: Sequence[str] | None = None,
        remote_command: str | None = None,
        connect_timeout: float = 10.0,
    ) -> None:
        args = [
            "ssh",
            "-T",
            "-q",
            "-o",
            "BatchMode=yes",
            "-o",
            "LogLevel=ERROR",
            "-o",
            f"ConnectTimeout={int(connect_timeout)}",
            "-o",
            "ServerAliveInterval=15",
        ]
        if key:
            args += ["-i", os.path.expanduser(key)]
        if port:
            args += ["-p", str(port)]
        if user:
            args += ["-l", user]
        if ssh_options:
            args += list(ssh_options)
        args.append(destination)
        args.append(remote_command or DEFAULT_REMOTE_COMMAND)
        self.command = args
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self._writer = protocol.FrameWriter(self.proc.stdin, lock=threading.Lock())
        self._pump = ReaderPump(self.proc.stdout, magic=True)
        self._pump.start()
        self._stderr: collections.deque[str] = collections.deque(maxlen=20)
        if self.proc.stderr is not None:
            threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self._stderr.append(line)

    def send(self, message: dict[str, Any]) -> None:
        try:
            self._writer.write(message)
        except (BrokenPipeError, OSError) as exc:
            raise ConnectionClosed(self._error_text()) from exc

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            return self._pump.recv(timeout)
        except WireError as exc:
            raise TransportError(self._error_text()) from exc

    def _error_text(self) -> str:
        detail = "\n".join(self._stderr)
        return f"ssh transport closed: {shlex.join(self.command)}" + (
            f"\n{detail}" if detail else ""
        )

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._writer.write({"type": protocol.BYE})
        with contextlib.suppress(OSError):
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._pump.join()
