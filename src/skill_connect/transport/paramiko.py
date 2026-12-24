"""Optional Paramiko transport for password authentication."""

from __future__ import annotations

import collections
import contextlib
import importlib
import os
import queue
import shlex
import subprocess
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import protocol
from ..errors import ConnectionClosed, TransportError
from ._pump import ReaderPump
from ._target import validate_destination
from .ssh import _validate_server_alive

DEFAULT_REMOTE_COMMAND = (
    "PYTHONSAFEPATH=1 sh ~/.skill-connect/server/run-python.sh -m skill_connect.bridge"
)


@dataclass(frozen=True)
class _SSHTarget:
    hostname: str
    user: str | None = None
    port: int | None = None
    identities: tuple[str, ...] = ()
    proxy: str | None = None


def _is_authentication_error(paramiko: Any, exc: Exception) -> bool:
    """判断异常是否来自 Paramiko 的认证阶段。

    Paramiko 是可选的，测试或未安装 full extra 时可能拿到一个替身模块，
    因此这里不直接引用 ``paramiko.AuthenticationException``。
    """

    auth_error = getattr(paramiko, "AuthenticationException", None)
    return isinstance(auth_error, type) and isinstance(exc, auth_error)


def _authentication_hint(paramiko: Any, exc: Exception) -> str:
    """认证失败时补充可操作提示，避免用户误以为是密码写错。"""

    if not _is_authentication_error(paramiko, exc):
        return ""
    allowed = tuple(getattr(exc, "allowed_types", ()) or ())
    offered = f" (server offered: {', '.join(str(item) for item in allowed)})" if allowed else ""
    return (
        f"; authentication failed{offered}. Paramiko password authentication cannot "
        "answer keyboard-interactive/MFA prompts; use public-key authentication with "
        "the system ssh client, or an account that allows non-interactive key login"
    )


def _resolve_target(destination: str) -> _SSHTarget:
    """用 OpenSSH 自己解析 destination，再把结果交给 Paramiko。

    ``paramiko.SSHConfig`` 不保证支持 Include/Match 等全部语法，而 ``ssh -G``
    输出的就是系统 ssh 实际生效的配置；Host 别名与普通主机名/IP 走同一套解析。
    """

    if destination.startswith("-"):
        raise TransportError(f"invalid ssh destination: {destination!r}")
    try:
        # -G 只打印解析结果，不建立连接。
        completed = subprocess.run(
            ["ssh", "-G", destination],
            check=False,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TransportError(f"cannot resolve ssh destination {destination!r}: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise TransportError(f"cannot resolve ssh destination {destination!r}: {detail}")

    values: dict[str, str] = {}
    identities: list[str] = []
    for line in completed.stdout.splitlines():
        key, _, value = line.partition(" ")
        key = key.strip().lower()
        value = value.strip()
        if not key:
            continue
        if key == "identityfile":
            try:
                parts = shlex.split(value)
            except ValueError:
                parts = [value]
            identities.extend(part for part in parts if part)
        else:
            values.setdefault(key, value)

    proxy = None
    # Paramiko 没有 ProxyCommand/ProxyJump 能力，显式报错胜过静默直连。
    for key in ("proxycommand", "proxyjump"):
        value = values.get(key, "")
        if value and value.lower() != "none":
            proxy = f"{key} {value}"
            break
    port = values.get("port", "")
    return _SSHTarget(
        hostname=values.get("hostname") or destination,
        user=values.get("user") or None,
        port=int(port) if port.isdigit() else None,
        identities=tuple(identities),
        proxy=proxy,
    )


class ParamikoTransport:
    """Run the Bridge over a Paramiko SSH channel.

    Paramiko is imported lazily so the standard-library server and the system
    SSH client remain usable without the optional full extra.
    """

    def __init__(
        self,
        destination: str,
        *,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        remote_command: str | None = None,
        connect_timeout: float = 10.0,
        known_hosts: str | None = None,
        host_key_policy: str = "reject",
        server_alive_interval: int | None = None,
        server_alive_count_max: int | None = None,
    ) -> None:
        try:
            paramiko = importlib.import_module("paramiko")
        except ImportError as exc:
            raise TransportError(
                "password authentication requires the 'full' extra: "
                "install with `pip install 'skill-connect[full]'`, "
                "`uv sync --extra full` in a source checkout, or "
                "`uv tool install 'skill-connect[full]'`"
            ) from exc

        destination = validate_destination(destination)
        if host_key_policy not in {"reject", "auto"}:
            raise TransportError("host_key_policy must be 'reject' or 'auto'")
        # Paramiko 的 keepalive 只有间隔，没有“连续多少次失败即断开”；
        # 配置里写了计数值时显式报错，避免用户以为它生效了。
        if server_alive_count_max is not None:
            raise TransportError(
                "Paramiko cannot apply server_alive_count_max; "
                "use public-key authentication with the system ssh client"
            )
        interval, _ = _validate_server_alive(server_alive_interval, None)
        target = _resolve_target(destination)
        if target.proxy:
            raise TransportError(
                f"destination {destination!r} uses {target.proxy}; "
                "Paramiko cannot use ProxyCommand or ProxyJump, "
                "use public-key authentication with the system ssh client"
            )
        # ssh -G 会列出默认 IdentityFile，其中一些可能不存在；只把真实存在的
        # 文件交给 Paramiko，避免它因为路径不存在直接报错。
        key_files = (
            [os.path.expanduser(key)]
            if key
            else [
                path
                for item in target.identities
                for path in [os.path.expanduser(item)]
                if os.path.isfile(path)
            ]
        )
        self.command = remote_command or DEFAULT_REMOTE_COMMAND
        self.client = paramiko.SSHClient()
        self.client.load_system_host_keys()
        user_known_hosts = Path.home() / ".ssh" / "known_hosts"
        if user_known_hosts.is_file():
            self.client.load_host_keys(str(user_known_hosts))
        if known_hosts:
            explicit = Path(known_hosts).expanduser()
            if not explicit.is_file():
                raise TransportError(f"known_hosts file not found: {explicit}")
            self.client.load_host_keys(str(explicit))
        policy = (
            paramiko.RejectPolicy() if host_key_policy == "reject" else paramiko.AutoAddPolicy()
        )
        self.client.set_missing_host_key_policy(policy)
        try:
            self.client.connect(
                hostname=target.hostname,
                port=port or target.port or 22,
                username=user or target.user,
                password=password,
                key_filename=key_files or None,
                timeout=connect_timeout,
                banner_timeout=connect_timeout,
                auth_timeout=connect_timeout,
                allow_agent=True,
                look_for_keys=True,
            )
            transport = self.client.get_transport()
            if transport is not None:
                transport.set_keepalive(interval)
            stdin, stdout, stderr = self.client.exec_command(self.command)
        except Exception as exc:  # noqa: BLE001 - optional backend boundary
            self.client.close()
            # 目标写错时通常只剩 DNS 报错，补一句配置位置提示。
            hint = (
                f"; check that {destination!r} is a reachable host name "
                "or a Host alias in ~/.ssh/config"
            )
            hint += _authentication_hint(paramiko, exc)
            raise TransportError(f"paramiko connection failed: {exc}{hint}") from exc

        self.stdin = stdin
        self.stdout = stdout
        self._writer = protocol.FrameWriter(stdin, lock=threading.Lock())
        self._pump = ReaderPump(stdout, magic=True)
        self._pump.start()
        self._stderr: collections.deque[str] = collections.deque(maxlen=20)
        threading.Thread(
            target=self._drain_stderr,
            args=(stderr,),
            name="paramiko-stderr",
            daemon=True,
        ).start()

    def _drain_stderr(self, stream: Iterable[bytes]) -> None:
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self._stderr.append(line)

    def send(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        try:
            self._writer.write(message)
        except (BrokenPipeError, OSError) as exc:
            raise ConnectionClosed(self._error_text()) from exc

    def recv(self, timeout: float | None = None) -> dict[str, Any] | protocol.BinaryFrame | None:
        try:
            return self._pump.recv(timeout)
        except TransportError as exc:
            raise ConnectionClosed(self._error_text()) from exc

    def expect(self, key: str) -> queue.Queue[Any]:
        return self._pump.expect(key)

    def release(self, key: str) -> None:
        self._pump.release(key)

    def _error_text(self) -> str:
        detail = "\n".join(self._stderr)
        return "paramiko transport closed" + (f"\n{detail}" if detail else "")

    def close(self) -> None:
        self._pump.close()
        with contextlib.suppress(Exception):
            self._writer.write({"type": protocol.BYE})
        with contextlib.suppress(Exception):
            self.stdin.close()
        with contextlib.suppress(Exception):
            self.stdout.close()
        with contextlib.suppress(Exception):
            self.client.close()
        self._pump.join()
