"""System OpenSSH transport."""

import collections
import contextlib
import os
import queue
import shlex
import subprocess
import threading
from collections.abc import Sequence
from typing import Any

from .. import protocol
from ..errors import ConnectionClosed, TransportError, WireError
from ._pump import ReaderPump
from ._target import validate_destination

DEFAULT_REMOTE_COMMAND = "sh ~/.skill-connect/server/run-bridge.sh"
_AUTH_FAILURE_MARKERS = (
    "permission denied",
    "authentication failed",
    "keyboard-interactive",
)


def _has_ssh_option(options: Sequence[str] | None, name: str) -> bool:
    """判断用户是否已经给出某个 -o 选项。

    OpenSSH 对同一参数取第一个出现的值，所以默认值必须写在用户选项之后才生效；
    反过来，只要用户给了同名选项，就不能再注入默认值。
    """

    if not options:
        return False
    wanted = name.casefold()
    tokens = list(options)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "-o" and index + 1 < len(tokens):
            value = tokens[index + 1]
            index += 2
        elif token.startswith("-o") and len(token) > 2:
            value = token[2:]
            index += 1
        else:
            index += 1
            continue
        if value.split("=", 1)[0].strip().casefold() == wanted:
            return True
    return False


def _build_args(
    destination: str,
    *,
    user: str | None,
    port: int | None,
    key: str | None,
    ssh_options: Sequence[str] | None,
    remote_command: str | None,
    connect_timeout: float,
) -> list[str]:
    """构造系统 OpenSSH 命令行，便于单测检查认证与跳板参数。"""

    destination = validate_destination(destination)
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
    ]
    # 15s × 8：断网 2 分钟内 TCP 仍可重传恢复；超过后客户端主动退出，
    # 避免 Python 调用无限期挂住。用户显式给出的同名选项优先。
    if not _has_ssh_option(ssh_options, "ServerAliveInterval"):
        args += ["-o", "ServerAliveInterval=15"]
    if not _has_ssh_option(ssh_options, "ServerAliveCountMax"):
        args += ["-o", "ServerAliveCountMax=8"]
    if key:
        args += ["-i", os.path.expanduser(key)]
    if port:
        args += ["-p", str(port)]
    if user:
        args += ["-l", user]
    if ssh_options:
        args += list(ssh_options)
    # destination 前显式结束选项解析，防止 host 被 OpenSSH 当成新选项。
    args.append("--")
    args.append(destination)
    args.append(remote_command or DEFAULT_REMOTE_COMMAND)
    return args


def _authentication_hint(detail: str) -> str:
    """系统 SSH 处于 BatchMode，认证失败时明确说明无法交互补充凭据。"""

    lowered = detail.lower()
    if not any(marker in lowered for marker in _AUTH_FAILURE_MARKERS):
        return ""
    return (
        "\nssh runs with BatchMode=yes; password and keyboard-interactive/MFA prompts "
        "are disabled. Use public-key authentication (optionally via ssh-agent), "
        "or reuse an existing SSH connection such as ControlMaster"
    )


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
        args = _build_args(
            destination,
            user=user,
            port=port,
            key=key,
            ssh_options=ssh_options,
            remote_command=remote_command,
            connect_timeout=connect_timeout,
        )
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

    def expect(self, key: str) -> queue.Queue[Any]:
        return self._pump.expect(key)

    def release(self, key: str) -> None:
        self._pump.release(key)

    def _error_text(self) -> str:
        detail = "\n".join(self._stderr)
        text = f"ssh transport closed: {shlex.join(self.command)}" + (
            f"\n{detail}" if detail else ""
        )
        return text + _authentication_hint(detail)

    def close(self) -> None:
        self._pump.close()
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
