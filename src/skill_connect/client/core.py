"""Python client: connection lifecycle, sessions and instance binding."""

from __future__ import annotations

import contextlib
import copy
import math
import os
import queue
import subprocess
import threading
import time
import warnings
import weakref
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from .. import protocol
from .._internal import fileio as _file
from .._internal import run as _run
from .._internal.runtime import normalize_code, process_alive
from ..errors import (
    AmbiguousInstance,
    ClientClosed,
    InstanceAlreadyActive,
    InstanceGone,
    InstanceNotFound,
    ProtocolError,
    SessionGone,
    SkillConnectError,
    TransportError,
    WireError,
    exception_for,
)
from ..transport import LocalTransport, ParamikoTransport, SSHTransport, Transport
from ..transport._target import validate_destination
from ..transport.local import default_runtime_dir, list_instances
from ..transport.ssh import _build_remote_command, _validate_server_alive
from .instance import Instance
from .instance import _validate_timeout as _validate_instance_timeout
from .job import Job
from .result import SessionInfo, _int_or_none, _session_from_registry

_FILE_IO_TIMEOUT = 60.0
_REPLY_POLL_INTERVAL = 0.1

if TYPE_CHECKING:
    from .local import LocalClient
    from .remote import RemoteClient
    from .x11 import X11Session


class Client:
    """连接到一个 SSH 目标或本机 runtime。

    对外通过 ``Client.local()`` / ``Client.host()`` / ``Client.from_config()``
    构造，避免用户直接组合互斥参数。远程 Client 创建时不建连，
    首次远程操作或 ``check_connection()`` 时建立唯一连接。
    """

    allow_multiple_instances = False

    def __init__(
        self,
        *,
        _host: str | None = None,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        server_alive_interval: int | None = None,
        server_alive_count_max: int | None = None,
        remote_command: str | None = None,
        _server_home: str | None = None,
        known_hosts: str | None = None,
        host_key_policy: str = "reject",
        runtime: str | os.PathLike[str] | None = None,
        inline: int | None = None,
        chunk: int | None = None,
        _local: bool | None = None,
        _transport: Transport | None = None,
        **kwargs: Any,
    ) -> None:
        # 内部构造器：目标类型只能由工厂方法决定，直接 Client(...) 会落到这里报错。
        if _local is None or kwargs:
            raise TypeError("construct a Client with Client.local() or Client.host(host, ...)")
        # 空字符串会被 ssh 当成合法目标，提前拒绝，避免生成 host = "" 的配置。
        if _host == "":
            raise TypeError("host must not be empty")
        if _local and _host is not None:
            raise TypeError("a local Client cannot take host=")
        if _host is not None:
            validate_destination(_host, field="host")
        if _server_home is not None:
            if remote_command is not None:
                raise ValueError("_server_home cannot be combined with remote_command")
            _build_remote_command(_server_home)
        self.destination = _host
        self.user = user
        self.password = password
        self.is_local = _local
        if not _local and _host is None and _transport is None:
            raise TypeError("a remote Client needs host=...")
        self._key = key
        self._port = port
        self._ssh_options = list(ssh_options or ())
        # 提前校验探活参数，避免等到首次建立连接才报错。
        _validate_server_alive(server_alive_interval, server_alive_count_max)
        self._server_alive_interval = server_alive_interval
        self._server_alive_count_max = server_alive_count_max
        self._remote_command = remote_command
        self._server_home = _server_home
        self._known_hosts = known_hosts
        self._host_key_policy = host_key_policy
        self._runtime = default_runtime_dir() if runtime is None else local_path(runtime)
        self.inline = protocol.clamp_inline_budget(inline)
        self.chunk = protocol.clamp_chunk_size(chunk)
        self._ssh: Transport | None = None
        self._injected = _transport
        self._injected_ready = False
        self._bridge_version: str | None = None
        self._agent_versions: dict[str, str] = {}
        self._version_warnings: set[tuple[str, str]] = set()
        self._version_lock = threading.Lock()
        self._local: dict[str, LocalTransport] = {}
        self._local_lock = threading.RLock()
        self._instances: weakref.WeakSet[Instance] = weakref.WeakSet()
        # headless 进程由 Client 持有所有权：即使 Instance.close() 解除绑定或
        # 调用方丢弃 Instance，Client.close() 仍能找到并回收未退出的进程。
        self._headless_instances: set[Instance] = set()
        self._instances_lock = threading.Lock()
        # headless 启动与 Client.close 级联清理串行，避免关闭时漏掉刚绑定的实例。
        self._headless_lock = threading.RLock()
        # 由 from_config() 记录实际选中的 profile 与 headless 命令；不修改 _config 快照。
        self._profile_name: str | None = None
        self._headless_command: str | None = None
        self._headless_gui_command: str | None = None
        self._bind_lock = threading.RLock()
        # 首次建立连接的互斥：并发 _ensure_connected() 只能创建一条 SSH。
        self._remote_lock = threading.Lock()
        # 资源清理只做一次；失败路径可能先置 _closed，close() 仍需完成清理。
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        # 当前活跃的 Instance，按 code 索引；remote 模式最多一个，local 可多个。
        self._active: dict[str, Instance] = {}
        self._session_id: str | None = None
        self._server_encoding: str | None = None
        self._server_runtime: str | None = None
        self._closed = False
        # from_config() 保存的原始配置快照，不随显式参数或磁盘修改变化。
        self._config: dict[str, Any] | None = None
        self.trace: Callable[[dict[str, Any]], None] | None = None

    @classmethod
    def local(
        cls,
        *,
        runtime: str | os.PathLike[str] | None = None,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> LocalClient:
        """本机模式：直接访问同一台机器上的 Agent，不建立 SSH 连接。"""
        from .local import LocalClient

        return LocalClient(
            runtime=runtime,
            inline=inline,
            chunk=chunk,
        )

    @classmethod
    def from_config(
        cls,
        path: str | os.PathLike[str] | None = None,
        *,
        profile: str | None = None,
    ) -> LocalClient | RemoteClient:
        """从本地 skill-connect.toml 构造客户端；构造时不建立连接。"""
        from .config import load_client

        return load_client(path, profile=profile)

    @property
    def config(self) -> dict[str, Any] | None:
        """返回 from_config() 配置快照的深拷贝；其他方式构造的客户端返回 None。"""
        if self._config is None:
            return None
        return copy.deepcopy(self._config)

    @property
    def client_version(self) -> str:
        """当前客户端包的版本。"""

        return _version()

    @property
    def bridge_version(self) -> str | None:
        """当前连接的 Bridge 包版本；本地模式或尚未连接时为 None。"""

        return self._bridge_version

    @classmethod
    def host(
        cls,
        host: str,
        *,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        server_alive_interval: int | None = None,
        server_alive_count_max: int | None = None,
        remote_command: str | None = None,
        _server_home: str | None = None,
        known_hosts: str | None = None,
        host_key_policy: str = "reject",
        inline: int | None = None,
        chunk: int | None = None,
    ) -> RemoteClient:
        """按 SSH destination 配置远程目标（主机名、IP 或 ssh_config Host 别名）；构造时不建连。"""
        from .remote import RemoteClient

        return RemoteClient(
            host=host,
            user=user,
            password=password,
            key=key,
            port=port,
            ssh_options=ssh_options,
            server_alive_interval=server_alive_interval,
            server_alive_count_max=server_alive_count_max,
            remote_command=remote_command,
            _server_home=_server_home,
            known_hosts=known_hosts,
            host_key_policy=host_key_policy,
            inline=inline,
            chunk=chunk,
        )

    @classmethod
    def _for_transport(
        cls,
        transport: Transport,
        *,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> RemoteClient:
        """内部/测试用：注入已经建立的 transport，不再创建新连接。"""
        from .remote import RemoteClient

        return RemoteClient(
            _transport=transport,
            inline=inline,
            chunk=chunk,
        )

    # ---------- connection ----------

    def _make_remote_transport(self, connect_timeout: float = 10.0) -> Transport:
        """按当前配置建立一个远程 transport；每个连接对应一个 Bridge。"""

        destination = self.destination
        if destination is None:
            raise TransportError("a remote Client needs a destination")
        remote_command = self._remote_command
        if remote_command is None and self._server_home is not None:
            remote_command = _build_remote_command(self._server_home)
        # 密码模式同样走 ssh -G 解析 ssh_config，与系统 ssh 的 destination 语义一致。
        if self.password:
            return ParamikoTransport(
                destination,
                user=self.user,
                password=self.password,
                key=self._key,
                port=self._port,
                remote_command=remote_command,
                known_hosts=self._known_hosts,
                host_key_policy=self._host_key_policy,
                server_alive_interval=self._server_alive_interval,
                server_alive_count_max=self._server_alive_count_max,
                connect_timeout=connect_timeout,
            )
        return SSHTransport(
            destination,
            user=self.user,
            port=self._port,
            key=self._key,
            ssh_options=self._ssh_options,
            remote_command=remote_command,
            server_alive_interval=self._server_alive_interval,
            server_alive_count_max=self._server_alive_count_max,
            connect_timeout=connect_timeout,
        )

    def _ensure_connected(self, timeout: float = 10.0) -> Transport:
        """首次远程访问的唯一建连入口；并发调用只建立一条连接。"""

        deadline = time.monotonic() + timeout
        if self._closed:
            raise ClientClosed("client is closed")
        # 并发首次调用只允许建立一条连接；握手期间也持锁，避免两条 SSH 互相覆盖。
        # close() 的资源清理也会等待这把锁，避免清理完成后又写回一条新连接。
        with self._remote_lock:
            if self._closed:
                raise ClientClosed("client is closed")
            if self._injected is not None:
                if not self._injected_ready:
                    transport = self._injected
                    try:
                        self._handshake(
                            transport,
                            timeout=_remaining(deadline, "handshake"),
                        )
                        if self._closed:
                            raise ClientClosed("client is closed")
                    except BaseException:
                        transport.close()
                        self._injected = None
                        self._injected_ready = False
                        raise
                    self._injected_ready = True
                return self._injected
            if self._ssh is not None:
                return self._ssh
            # 给底层 transport 的 TCP 建连留出当前 deadline 剩余的时间。
            connect_timeout = max(1.0, _remaining(deadline, "connect"))
            transport = self._make_remote_transport(connect_timeout=connect_timeout)
            try:
                self._handshake(
                    transport,
                    timeout=_remaining(deadline, "handshake"),
                )
                if self._closed:
                    raise ClientClosed("client is closed")
            except BaseException:
                transport.close()
                raise
            self._ssh = transport
            return transport

    def _control_transport(self) -> Transport:
        """sessions() 使用的连接；远程 Client 只有一条 SSH。"""

        return self._ensure_connected()

    def _handshake(
        self,
        transport: Transport,
        timeout: float = 10.0,
        *,
        instance_code: str | None = None,
    ) -> dict[str, Any]:
        client_version = _version()
        hello = {
            "type": protocol.HELLO,
            "protocol": protocol.PROTOCOL_VERSION,
            "client_version": client_version,
            "max_frame": protocol.DEFAULT_MAX_FRAME,
            "inline": self.inline,
            "chunk": self.chunk,
        }
        self._trace(hello)
        transport.send(hello)
        reply = transport.recv(timeout=timeout)
        if reply is None:
            raise SessionGone("server closed during handshake")
        self._trace(reply)
        if not isinstance(reply, dict):
            raise TransportError("unexpected non-JSON handshake reply")
        if reply.get("type") != protocol.HELLO_ACK:
            raise TransportError(f"unexpected handshake reply: {reply.get('type')}")
        if int(reply.get("protocol", 0)) != protocol.PROTOCOL_VERSION:
            raise TransportError(
                f"protocol mismatch: client {protocol.PROTOCOL_VERSION}, "
                f"server {reply.get('protocol')}"
            )
        self._session_id = reply.get("session_id")
        encoding = reply.get("encoding")
        self._server_encoding = encoding if isinstance(encoding, str) and encoding else None
        runtime = reply.get("runtime")
        self._server_runtime = runtime if isinstance(runtime, str) and runtime else None
        if self.is_local:
            agent_version = _version_field(reply.get("agent_version")) or _version_field(
                reply.get("version")
            )
            code = normalize_code(instance_code or str(getattr(transport, "code", "") or ""))
            if agent_version and code:
                self._agent_versions[code] = agent_version
            self._check_version_skew(agent_version=agent_version, instance=code or None)
        else:
            self._bridge_version = (
                _version_field(reply.get("bridge_version"))
                or _version_field(reply.get("server_version"))
                or _version_field(reply.get("version"))
            )
        return reply

    def _check_version_skew(
        self,
        *,
        agent_version: str | None = None,
        instance: str | None = None,
    ) -> None:
        """协议兼容但包版本不一致时发出带组件与版本定位的一次性警告。"""

        client_version = self.client_version
        bridge_version = self._bridge_version
        agent_version = _version_field(agent_version)
        if bridge_version is not None and bridge_version != client_version:
            key = ("bridge", bridge_version)
        elif agent_version is not None and agent_version != client_version:
            key = ("agent", agent_version)
        else:
            return
        with self._version_lock:
            if key in self._version_warnings:
                return
            self._version_warnings.add(key)
        known = [("client", client_version)]
        if bridge_version is not None:
            known.append(("bridge", bridge_version))
        if agent_version is not None:
            known.append(("agent", agent_version))
        differing = [name for name, version in known if version != client_version]
        bridge_text = bridge_version
        if bridge_text is None:
            bridge_text = "n/a" if self.is_local else "unknown"
        parts = [
            f"client={client_version}",
            f"bridge={bridge_text}",
            f"agent={agent_version or 'unknown'}",
        ]
        if not self.is_local and self.destination:
            parts.append(f"target={self.destination}")
        if instance:
            parts.append(f"instance={protocol.display_code(instance)}")
        warnings.warn(
            "skill-connect version skew: "
            + ", ".join(parts)
            + "; differs from client: "
            + ", ".join(differing)
            + "; align all components to the same package release",
            RuntimeWarning,
            stacklevel=3,
        )

    def _existing_connection(self) -> Transport | None:
        """只返回已经建立的连接，绝不触发首次建连。"""

        if self._ssh is not None:
            return self._ssh
        if self._injected is not None and self._injected_ready:
            return self._injected
        return None

    def _trace(self, frame: dict[str, Any] | protocol.BinaryFrame) -> None:
        if self.trace is None:
            return
        if isinstance(frame, protocol.BinaryFrame):
            summary = dict(frame.meta)
            summary["data_size"] = len(frame.data)
            self.trace(summary)
            return
        self.trace(frame)

    def _transport_for(self, code: str) -> Transport:
        """返回指定实例使用的 transport。"""

        if not self.is_local:
            transport = self._ensure_connected()
            self._check_version_skew()
            return transport
        key = normalize_code(code)
        with self._local_lock:
            transport = self._local.get(key)
            if transport is None:
                transport = LocalTransport(key, runtime=self._runtime)
                self._handshake(transport, instance_code=key)
                self._local[key] = transport
            return transport

    def _transport_for_instance(self, instance: Instance) -> Transport:
        transport = self._transport_for(instance.code)
        instance._transport_obj = transport
        instance._session_id = self._session_id
        agent_version = self._agent_versions.get(normalize_code(instance.code))
        if agent_version:
            instance.agent_version = agent_version
        return transport

    def _close_instance_transport(self, code: str, transport: Transport) -> None:
        key = normalize_code(code)
        with self._local_lock:
            if self._local.get(key) is transport:
                self._local.pop(key, None)
                self._agent_versions.pop(key, None)
        transport.close()

    def _abandon_instance(self, instance: Instance) -> None:
        """实例已确认不可用：只摘除该实例，不关闭 Client。

        本地模式下还会关闭它自己的 socket；远程模式共享 SSH，不能在这里关闭。
        """

        instance._closed = True
        with self._bind_lock:
            if self._active.get(instance.code) is instance:
                self._active.pop(instance.code, None)
        transport = instance._transport_obj
        instance._transport_obj = None
        if transport is not None and self.is_local:
            self._close_instance_transport(instance.code, transport)
        with instance._release_lock:
            instance._releases.clear()

    def _detach_instance(self, instance: Instance) -> None:
        """远程 Client 收到 Instance.close() 后的钩子；本机模式无操作。"""

    def _register_instance(self, instance: Instance) -> None:
        with self._instances_lock:
            self._instances.add(instance)
        with self._bind_lock:
            self._active[instance.code] = instance

    def _instance_snapshot(self) -> list[Instance]:
        with self._instances_lock:
            return list(self._instances)

    def _forget_headless_instance(self, instance: Instance) -> None:
        with self._instances_lock:
            self._headless_instances.discard(instance)

    @property
    def active_instances(self) -> tuple[Instance, ...]:
        """返回当前活跃 Instance 的不可变快照。"""

        with self._bind_lock:
            return tuple(instance for instance in self._active.values() if not instance._closed)

    def check_connection(self, timeout: float = 10.0) -> None:
        """主动校验连接可用性；必要时建立首次连接，成功后连接保留。"""

        value = _validate_timeout(timeout)
        if self._closed:
            raise ClientClosed("client is closed")
        if self.is_local:
            # 本机模式没有 Client 级单一连接，只检查 runtime 目录是否可访问。
            runtime = self._runtime
            if not runtime.is_dir() or not os.access(runtime, os.R_OK | os.X_OK):
                raise TransportError(f"local runtime directory is not accessible: {runtime}")
            return
        deadline = time.monotonic() + value
        self._sessions_until(deadline=deadline)

    # ---------- command execution ----------

    def run(
        self,
        args: str
        | bytes
        | os.PathLike[str]
        | os.PathLike[bytes]
        | Sequence[str | bytes | os.PathLike[str] | os.PathLike[bytes]],
        *,
        input: str | bytes | bytearray | memoryview | None = None,
        timeout: float | None = None,
        check: bool = False,
        text: bool | None = None,
        encoding: str | None = None,
        errors: str | None = None,
        cwd: str | bytes | os.PathLike[str] | os.PathLike[bytes] | None = None,
        env: Mapping[str, str] | None = None,
        shell: bool = False,
    ) -> subprocess.CompletedProcess:
        """Run a command on the server, following ``subprocess.run`` semantics."""

        if self._closed:
            raise ClientClosed("client is closed")
        _run.validate_shell_args(args, shell)
        text_mode = _run.is_text_mode(text, encoding, errors)
        _run.validate_input(input, text_mode=text_mode)
        _run.validate_text_options(encoding, errors, text_mode=text_mode)
        timeout_value = _run.normalize_timeout(timeout)
        resolved_errors = _run.resolve_errors(errors)
        wire_env = _run.wire_env(env)
        if self.is_local:
            return self._run_local(
                args,
                input=input,
                timeout=timeout_value,
                check=check,
                text_mode=text_mode,
                encoding=encoding,
                errors=resolved_errors,
                cwd=cwd,
                env=wire_env,
                shell=shell,
            )
        return self._run_remote(
            args,
            input=input,
            timeout=timeout_value,
            check=check,
            text_mode=text_mode,
            encoding=encoding,
            errors=resolved_errors,
            cwd=cwd,
            env=wire_env,
            shell=shell,
        )

    def _run_local(
        self,
        args: str
        | bytes
        | os.PathLike[str]
        | os.PathLike[bytes]
        | Sequence[str | bytes | os.PathLike[str] | os.PathLike[bytes]],
        *,
        input: str | bytes | bytearray | memoryview | None,
        timeout: float | None,
        check: bool,
        text_mode: bool,
        encoding: str | None,
        errors: str,
        cwd: str | bytes | os.PathLike[str] | os.PathLike[bytes] | None,
        env: dict[str, str] | None,
        shell: bool,
    ) -> subprocess.CompletedProcess:
        effective_encoding = _run.resolve_encoding(encoding, None)
        if text_mode:
            _run.validate_encoding(effective_encoding)
        input_bytes = _run.encode_input(
            input,
            text_mode=text_mode,
            encoding=effective_encoding,
            errors=errors,
            translate_newlines=True,
        )
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "timeout": timeout,
            "check": False,
            "cwd": cwd,
            "env": env,
            "shell": shell,
        }
        try:
            # 文本编解码统一放在共享逻辑中，避免 subprocess 读线程静默吞掉解码错误。
            if input_bytes is None:
                completed = subprocess.run(args, stdin=subprocess.DEVNULL, **kwargs)
            else:
                completed = subprocess.run(args, input=input_bytes, **kwargs)
        except subprocess.TimeoutExpired as exc:
            stdout_raw = exc.output if isinstance(exc.output, bytes) else b""
            stderr_raw = exc.stderr if isinstance(exc.stderr, bytes) else b""
            stdout_value = _run.decode_timeout_output(
                stdout_raw,
                text_mode=text_mode,
                encoding=effective_encoding,
                errors=errors,
            )
            stderr_value = _run.decode_timeout_output(
                stderr_raw,
                text_mode=text_mode,
                encoding=effective_encoding,
                errors=errors,
            )
            raise subprocess.TimeoutExpired(
                exc.cmd,
                exc.timeout,
                output=stdout_value,
                stderr=stderr_value,
            ) from exc
        assert isinstance(completed.stdout, bytes) and isinstance(completed.stderr, bytes)
        stdout_value = _run.decode_output(
            completed.stdout,
            text_mode=text_mode,
            encoding=effective_encoding,
            errors=errors,
        )
        stderr_value = _run.decode_output(
            completed.stderr,
            text_mode=text_mode,
            encoding=effective_encoding,
            errors=errors,
        )
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode,
                completed.args,
                output=stdout_value,
                stderr=stderr_value,
            )
        return subprocess.CompletedProcess(
            completed.args,
            completed.returncode,
            stdout_value,
            stderr_value,
        )

    def _run_remote(
        self,
        args: str
        | bytes
        | os.PathLike[str]
        | os.PathLike[bytes]
        | Sequence[str | bytes | os.PathLike[str] | os.PathLike[bytes]],
        *,
        input: str | bytes | bytearray | memoryview | None,
        timeout: float | None,
        check: bool,
        text_mode: bool,
        encoding: str | None,
        errors: str,
        cwd: str | bytes | os.PathLike[str] | os.PathLike[bytes] | None,
        env: dict[str, str] | None,
        shell: bool,
    ) -> subprocess.CompletedProcess:
        wire_args = _run.wire_args(args)
        wire_cwd = _run.wire_cwd(cwd)
        request_id = protocol.new_request_id()
        transport = self._ensure_connected()
        self._check_version_skew()
        server_encoding = self._server_encoding or _run.default_encoding()
        input_encoding = _run.resolve_encoding(encoding, server_encoding)
        if text_mode:
            _run.validate_encoding(input_encoding)
        input_bytes = _run.encode_input(
            input,
            text_mode=text_mode,
            encoding=input_encoding,
            errors=errors,
        )
        message = {
            "type": protocol.RUN,
            "request_id": request_id,
            "args": wire_args,
            "shell": bool(shell),
            "timeout": timeout,
            "cwd": wire_cwd,
            "env": env,
            "input_size": None if input_bytes is None else len(input_bytes),
        }
        replies = transport.expect(request_id)
        sent = False
        completed = False
        try:
            self._send_run_frame(transport, message)
            sent = True
            if input_bytes is not None:
                if input_bytes:
                    self._wait_run_ready(
                        replies,
                        request_id=request_id,
                        timeout=timeout,
                    )
                self._send_run_input(transport, request_id, input_bytes)
            stdout_raw, stderr_raw, returncode, timed_out, response_encoding = (
                self._collect_run_reply(
                    replies,
                    request_id=request_id,
                    timeout=timeout,
                )
            )
            completed = True
        except BaseException:
            if sent and not completed and not self._closed:
                self._send_run_cancel(transport, request_id)
            raise
        finally:
            transport.release(request_id)

        output_encoding = _run.resolve_encoding(encoding, response_encoding or server_encoding)
        if text_mode:
            _run.validate_encoding(output_encoding)
        if timed_out:
            stdout_value = _run.decode_timeout_output(
                stdout_raw,
                text_mode=text_mode,
                encoding=output_encoding,
                errors=errors,
            )
            stderr_value = _run.decode_timeout_output(
                stderr_raw,
                text_mode=text_mode,
                encoding=output_encoding,
                errors=errors,
            )
            effective_timeout = timeout if timeout is not None else 0.0
            raise subprocess.TimeoutExpired(
                args,
                effective_timeout,
                output=stdout_value,
                stderr=stderr_value,
            )
        stdout_value = _run.decode_output(
            stdout_raw,
            text_mode=text_mode,
            encoding=output_encoding,
            errors=errors,
        )
        stderr_value = _run.decode_output(
            stderr_raw,
            text_mode=text_mode,
            encoding=output_encoding,
            errors=errors,
        )
        if check and returncode != 0:
            raise subprocess.CalledProcessError(
                returncode,
                args,
                output=stdout_value,
                stderr=stderr_value,
            )
        return subprocess.CompletedProcess(
            args,
            returncode,
            stdout_value,
            stderr_value,
        )

    # ---------- file access ----------

    def open(
        self,
        file: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        """Open a file on the target machine, following built-in ``open`` semantics."""

        if self._closed:
            raise ClientClosed("client is closed")
        prepared = _file.prepare_open(file, mode, buffering, encoding, errors, newline)
        return self._open_prepared(prepared, base=None)

    def _open_prepared(
        self,
        prepared: _file.PreparedOpen,
        *,
        base: str | bytes | None,
    ) -> Any:
        if self.is_local:
            return _file.open_local(prepared, base)
        return _file.open_remote(self, prepared, base)

    def _file_control(
        self,
        transport: Transport,
        message: dict[str, Any] | protocol.BinaryFrame,
        *,
        expected: str,
    ) -> dict[str, Any]:
        try:
            return self._roundtrip(
                transport,
                message,
                {expected},
                timeout=_FILE_IO_TIMEOUT,
            )
        except SkillConnectError as exc:
            if exc.code == "OS_ERROR":
                raise _file.os_error_from_details(str(exc), exc.details) from exc
            raise

    @staticmethod
    def _file_int(message: dict[str, Any], key: str, kind: str) -> int:
        value = message.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ProtocolError(f"{kind} has invalid {key}")
        return value

    def _file_open(
        self,
        prepared: _file.PreparedOpen,
        base: str | bytes | None,
    ) -> tuple[str, int, str | bytes]:
        transport = self._ensure_connected()
        self._check_version_skew()
        request_id = protocol.new_request_id()
        message = {
            "type": protocol.FILE_OPEN,
            "request_id": request_id,
            "path": _run.wire_value(prepared.file),
            "base": None if base is None else _run.wire_value(base),
            "mode": prepared.mode,
        }
        reply = self._file_control(transport, message, expected=protocol.FILE_OK)
        handle = reply.get("handle")
        if not isinstance(handle, str) or not handle:
            raise ProtocolError("FILE_OK has invalid handle")
        raw_path = reply.get("path")
        try:
            resolved = _run.unwire_value(raw_path)
        except ValueError as exc:
            raise ProtocolError("FILE_OK has invalid path") from exc
        return handle, self._file_int(reply, "position", protocol.FILE_OK), resolved

    def _file_read(self, handle: str, size: int) -> tuple[bytes, int]:
        transport = self._ensure_connected()
        request_id = protocol.new_request_id()
        message = {
            "type": protocol.FILE_READ,
            "request_id": request_id,
            "handle": handle,
            "size": size,
        }
        replies = transport.expect(request_id)
        try:
            self._trace(message)
            try:
                transport.send(message)
            except (TransportError, WireError):
                self._on_transport_failure()
                raise
            reply = self._next_reply(replies, _FILE_IO_TIMEOUT)
            self._trace(reply)
            meta = protocol.frame_meta(reply)
            kind = meta.get("type")
            if kind == protocol.ERROR:
                if not isinstance(reply, dict):
                    raise ProtocolError("ERROR must be a JSON frame")
                _file.raise_wire_error(reply.get("error"), request_id)
            if kind == protocol.FILE_DATA and isinstance(reply, protocol.BinaryFrame):
                return reply.data, self._file_int(meta, "position", protocol.FILE_DATA)
            raise ProtocolError(f"unexpected FILE_READ reply: {kind}")
        finally:
            transport.release(request_id)

    def _file_write(self, handle: str, data: bytes) -> tuple[int, int]:
        transport = self._ensure_connected()
        request_id = protocol.new_request_id()
        frame = protocol.BinaryFrame(
            {
                "type": protocol.FILE_WRITE,
                "request_id": request_id,
                "handle": handle,
            },
            data,
        )
        reply = self._file_control(transport, frame, expected=protocol.FILE_OK)
        return (
            self._file_int(reply, "written", protocol.FILE_OK),
            self._file_int(reply, "position", protocol.FILE_OK),
        )

    def _file_seek(self, handle: str, offset: int, whence: int) -> int:
        transport = self._ensure_connected()
        request_id = protocol.new_request_id()
        message = {
            "type": protocol.FILE_SEEK,
            "request_id": request_id,
            "handle": handle,
            "offset": offset,
            "whence": whence,
        }
        reply = self._file_control(transport, message, expected=protocol.FILE_OK)
        return self._file_int(reply, "position", protocol.FILE_OK)

    def _file_truncate(self, handle: str, size: int | None) -> tuple[int, int]:
        transport = self._ensure_connected()
        request_id = protocol.new_request_id()
        message = {
            "type": protocol.FILE_TRUNCATE,
            "request_id": request_id,
            "handle": handle,
            "size": size,
        }
        reply = self._file_control(transport, message, expected=protocol.FILE_OK)
        return (
            self._file_int(reply, "size", protocol.FILE_OK),
            self._file_int(reply, "position", protocol.FILE_OK),
        )

    def _file_close(self, handle: str) -> None:
        transport = self._ensure_connected()
        request_id = protocol.new_request_id()
        message = {
            "type": protocol.FILE_CLOSE,
            "request_id": request_id,
            "handle": handle,
        }
        self._file_control(transport, message, expected=protocol.FILE_OK)

    def _send_run_input(
        self,
        transport: Transport,
        request_id: str,
        data: bytes,
    ) -> None:
        chunk_size = max(protocol.MIN_CHUNK_SIZE, min(self.chunk, protocol.MAX_CHUNK_SIZE))
        for seq, offset in enumerate(range(0, len(data), chunk_size)):
            piece = data[offset : offset + chunk_size]
            frame = protocol.BinaryFrame(
                {
                    "type": protocol.RUN_INPUT,
                    "request_id": request_id,
                    "seq": seq,
                },
                piece,
            )
            self._send_run_frame(transport, frame)

    def _send_run_frame(
        self,
        transport: Transport,
        message: dict[str, Any] | protocol.BinaryFrame,
    ) -> None:
        self._trace(message)
        try:
            transport.send(message)
        except (TransportError, WireError):
            self._on_transport_failure()
            raise

    def _send_run_cancel(self, transport: Transport, request_id: str) -> None:
        frame = {"type": protocol.RUN_CANCEL, "request_id": request_id}
        self._trace(frame)
        try:
            transport.send(frame)
        except Exception:
            self._on_transport_failure()

    def _wait_run_ready(
        self,
        replies: queue.Queue[Any],
        *,
        request_id: str,
        timeout: float | None,
    ) -> None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout) + 60.0
        while True:
            wait: float | None
            if deadline is None:
                wait = None
            else:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    raise TransportError(f"timed out waiting for RUN_READY {request_id}")
            message = self._next_reply(replies, wait)
            self._trace(message)
            meta = protocol.frame_meta(message)
            kind = meta.get("type")
            if kind == protocol.RUN_READY:
                if not isinstance(message, dict):
                    raise ProtocolError("RUN_READY must be a JSON frame")
                return
            if kind == protocol.ERROR:
                if not isinstance(message, dict):
                    raise ProtocolError("ERROR must be a JSON frame")
                self._raise_run_error(message, request_id=request_id)
            raise ProtocolError(f"unexpected reply before RUN_INPUT: {kind}")

    def _collect_run_reply(
        self,
        replies: queue.Queue[Any],
        *,
        request_id: str,
        timeout: float | None,
    ) -> tuple[bytes, bytes, int, bool, str | None]:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout) + 60.0
        metadata: dict[str, Any] | None = None
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        next_seq = {"stdout": 0, "stderr": 0}
        chunk_count = 0
        while True:
            wait: float | None
            if deadline is None:
                wait = None
            else:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    raise TransportError(f"timed out waiting for RUN result {request_id}")
            message = self._next_reply(replies, wait)
            self._trace(message)
            if deadline is not None:
                # 命令一旦完成，后续分块可能很长；按帧续期，避免大输出传输被总时限截断。
                deadline = time.monotonic() + 60.0
            meta = protocol.frame_meta(message)
            kind = meta.get("type")
            if kind == protocol.ERROR:
                if not isinstance(message, dict):
                    raise ProtocolError("ERROR must be a JSON frame")
                self._raise_run_error(message, request_id=request_id)
            if kind == protocol.RUN_RESULT:
                if not isinstance(message, protocol.BinaryFrame):
                    raise ProtocolError("RUN_RESULT must be a binary frame")
                metadata = self._parse_run_metadata(meta, kind)
                stdout_size = int(metadata["stdout_size"])
                stderr_size = int(metadata["stderr_size"])
                if len(message.data) != stdout_size + stderr_size:
                    raise ProtocolError("RUN_RESULT size mismatch")
                return (
                    message.data[:stdout_size],
                    message.data[stdout_size:],
                    int(meta["returncode"]),
                    bool(meta["timed_out"]),
                    meta.get("encoding"),
                )
            if kind == protocol.RUN_BEGIN:
                if not isinstance(message, dict):
                    raise ProtocolError("RUN_BEGIN must be a JSON frame")
                metadata = self._parse_run_metadata(meta, kind)
                out_chunks.clear()
                err_chunks.clear()
                next_seq = {"stdout": 0, "stderr": 0}
                chunk_count = 0
                continue
            if kind == protocol.RUN_CHUNK:
                if not isinstance(message, protocol.BinaryFrame):
                    raise ProtocolError("RUN_CHUNK must be a binary frame")
                if metadata is None:
                    raise ProtocolError("RUN_CHUNK received before RUN_BEGIN")
                stream = meta.get("stream")
                if stream not in ("stdout", "stderr"):
                    raise ProtocolError(f"invalid RUN_CHUNK stream: {stream!r}")
                seq = meta.get("seq")
                if isinstance(seq, bool) or not isinstance(seq, int) or seq != next_seq[stream]:
                    raise ProtocolError(f"RUN_CHUNK sequence mismatch for {stream}")
                piece = message.data
                if stream == "stdout":
                    out_chunks.append(piece)
                else:
                    err_chunks.append(piece)
                next_seq[stream] += 1
                chunk_count += 1
                continue
            if kind == protocol.RUN_END:
                if not isinstance(message, dict):
                    raise ProtocolError("RUN_END must be a JSON frame")
                if metadata is None:
                    raise ProtocolError("RUN_END received before RUN_BEGIN")
                raw_chunks = message.get("chunks")
                if (
                    isinstance(raw_chunks, bool)
                    or not isinstance(raw_chunks, int)
                    or raw_chunks != chunk_count
                ):
                    raise ProtocolError(
                        f"RUN_END chunk count mismatch: expected {raw_chunks}, got {chunk_count}"
                    )
                stdout = b"".join(out_chunks)
                stderr = b"".join(err_chunks)
                if len(stdout) != int(metadata["stdout_size"]):
                    raise ProtocolError("RUN stdout size mismatch")
                if len(stderr) != int(metadata["stderr_size"]):
                    raise ProtocolError("RUN stderr size mismatch")
                return (
                    stdout,
                    stderr,
                    int(metadata["returncode"]),
                    bool(metadata["timed_out"]),
                    metadata.get("encoding"),
                )
            raise ProtocolError(f"unexpected RUN reply: {kind}")

    @staticmethod
    def _parse_run_metadata(message: dict[str, Any], kind: str) -> dict[str, Any]:
        returncode = message.get("returncode")
        timed_out = message.get("timed_out")
        if isinstance(returncode, bool) or not isinstance(returncode, int):
            raise ProtocolError(f"{kind} has invalid returncode")
        if not isinstance(timed_out, bool):
            raise ProtocolError(f"{kind} has invalid timed_out")
        raw_encoding = message.get("encoding")
        if raw_encoding is not None and not isinstance(raw_encoding, str):
            raise ProtocolError(f"{kind} has invalid encoding")
        metadata: dict[str, Any] = {
            "returncode": returncode,
            "timed_out": timed_out,
            "encoding": raw_encoding,
        }
        if kind in {protocol.RUN_RESULT, protocol.RUN_BEGIN}:
            for key in ("stdout_size", "stderr_size"):
                value = message.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ProtocolError(f"{kind} has invalid {key}")
                metadata[key] = value
        return metadata

    def _raise_run_error(
        self,
        message: dict[str, Any],
        *,
        request_id: str,
    ) -> NoReturn:
        raw = message.get("error")
        error = raw if isinstance(raw, dict) else {}
        code = str(error.get("code", "PROTOCOL_ERROR"))
        text = str(error.get("message", "run request failed"))
        raw_details = error.get("details")
        details = dict(raw_details) if isinstance(raw_details, dict) else {}
        if code in {"RUN_START_FAILED", "RUN_FAILED"}:
            raise _run_start_exception(text, details)
        raise exception_for(
            code,
            text,
            details=details,
            request_id=request_id,
            retryable=bool(error.get("retryable", False)),
        )

    # ---------- reference release ----------

    def _queue_release(self, code: str, ref_id: str, *, flush: bool = False) -> None:
        """兼容入口：引用释放现在由对应 Instance 自己的队列负责。"""

        key = normalize_code(code)
        for instance in self._instance_snapshot():
            if instance.code == key:
                instance._release(ref_id, flush=flush)
                return

    def flush_releases(self, code: str | None = None) -> None:
        """发送所有匹配 Instance 已排队的释放消息。"""

        key = None if code is None else normalize_code(code)
        for instance in self._instance_snapshot():
            if key is None or instance.code == key:
                instance.flush_releases()

    # ---------- discovery ----------

    @property
    def sessions(self) -> tuple[SessionInfo, ...]:
        """每次读取都重新查询，返回当前存活实例的不可变快照。"""

        return self._sessions_until()

    def _sessions_until(self, deadline: float | None = None) -> tuple[SessionInfo, ...]:
        """查询存活实例；远程 LIST 可带 monotonic deadline 供启动超时约束。"""

        if self._closed:
            raise ClientClosed("client is closed")
        if self.is_local:
            sessions = [
                _session_from_registry(entry)
                for entry in list_instances(self._runtime)
                if _alive(entry)
            ]
        else:
            sessions = [
                _session_from_registry(item) for item in self._request_list(deadline=deadline)
            ]
        for session in sessions:
            session._client = self
            if not session.agent_version:
                cached = self._agent_versions.get(session.code)
                if cached:
                    session.agent_version = cached
            self._check_version_skew(
                agent_version=session.agent_version or None,
                instance=session.code,
            )
        if not sessions:
            self._check_version_skew()
        return tuple(sessions)

    def instance(
        self,
        code: str | None = None,
        *,
        label: str | None = None,
        lazy_init: bool = False,
        timeout: float | None = None,
    ) -> Instance:
        if not isinstance(lazy_init, bool):
            raise TypeError("lazy_init must be a boolean")
        timeout_value = _validate_instance_timeout(timeout)
        if code is None and label is None:
            raise TypeError("instance() needs code or label")

        with self._bind_lock:
            if self._closed:
                raise ClientClosed("client is closed")

            if code is not None:
                key = normalize_code(code)
                existing = self._active.get(key)
                sessions = self.sessions
                matches = [item for item in sessions if item.code == key]
                if not matches:
                    raise InstanceNotFound(f"no live instance matched code {code!r}")
                if len(matches) > 1:
                    raise AmbiguousInstance(f"{len(matches)} instances share code {key!r}")
                if existing is not None and not existing._closed:
                    return self._reuse_instance(
                        existing,
                        lazy_init=lazy_init,
                        timeout=timeout_value,
                    )
                # 先确认 code 真实存在，再检查单活跃实例限制。
                self._reject_other_active(key)
                return self._bind_session(
                    matches[0],
                    lazy_init=lazy_init,
                    timeout=timeout_value,
                )

            sessions = self.sessions
            matches = [item for item in sessions if item.label == label]
            if not matches:
                raise InstanceNotFound(f"no live instance matched label {label!r}")
            if len(matches) > 1:
                raise AmbiguousInstance(
                    f"{len(matches)} instances share label {label!r}; use the code"
                )
            session = matches[0]
            existing = self._active.get(session.code)
            if existing is not None and not existing._closed:
                return self._reuse_instance(
                    existing,
                    lazy_init=lazy_init,
                    timeout=timeout_value,
                )
            self._reject_other_active(session.code)
            return self._bind_session(
                session,
                lazy_init=lazy_init,
                timeout=timeout_value,
            )

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Job:
        """在后台线程执行 ``fn(*args, **kwargs)`` 并立即返回 Job 句柄。

        任务沿用当前进程中的 Client/Instance 会话；``Client.close()`` 或
        ``Instance.close()`` 会让阻塞中的连接调用以 ``SessionGone`` 结束。
        """

        if not callable(fn):
            raise TypeError("fn must be callable")
        with self._bind_lock:
            if self._closed:
                raise ClientClosed("client is closed")
            return Job(fn, *args, **kwargs)

    def x11(self, code: str | None = None, *, label: str | None = None) -> X11Session:
        """返回指定实例的 X11 旁路句柄；不创建 Instance，也不占用活跃实例名额。"""

        if code is None and label is None:
            raise TypeError("x11() needs code or label")
        from .x11 import X11Session

        with self._bind_lock:
            if self._closed:
                raise ClientClosed("client is closed")
            sessions = self.sessions
            if code is not None:
                key = normalize_code(code)
                matches = [item for item in sessions if item.code == key]
                if not matches:
                    raise InstanceNotFound(f"no live instance matched code {code!r}")
                if len(matches) > 1:
                    raise AmbiguousInstance(f"{len(matches)} instances share code {key!r}")
                session = matches[0]
            else:
                matches = [item for item in sessions if item.label == label]
                if not matches:
                    raise InstanceNotFound(f"no live instance matched label {label!r}")
                if len(matches) > 1:
                    raise AmbiguousInstance(
                        f"{len(matches)} instances share label {label!r}; use the code"
                    )
                session = matches[0]
            return X11Session(self, session.code, label=session.label)

    def headless(
        self,
        command: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
        runtime: str | os.PathLike[str] | None = None,
        log_dir: str | os.PathLike[str] | None = None,
        log_level: str | None = None,
        log_max_bytes: int | None = None,
        log_code: bool | None = None,
        cwd: str | os.PathLike[str] | None = None,
        startup_timeout: float = 60.0,
        timeout: float | None = None,
    ) -> Instance:
        """启动无头 Virtuoso/CIW 并返回绑定的 Instance。"""
        from .headless import start_headless

        return start_headless(
            self,
            command,
            code=code,
            label=label,
            runtime=runtime,
            log_dir=log_dir,
            log_level=log_level,
            log_max_bytes=log_max_bytes,
            log_code=log_code,
            cwd=cwd,
            startup_timeout=startup_timeout,
            timeout=timeout,
        )

    def headless_gui(
        self,
        command: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
        runtime: str | os.PathLike[str] | None = None,
        log_dir: str | os.PathLike[str] | None = None,
        log_level: str | None = None,
        log_max_bytes: int | None = None,
        log_code: bool | None = None,
        cwd: str | os.PathLike[str] | None = None,
        screen: str = "1280x800x24",
        window_manager: str | None = None,
        display: int | None = None,
        startup_timeout: float = 60.0,
        timeout: float | None = None,
        exit_timeout: float = 30.0,
    ) -> Instance:
        """在隔离的虚拟 X11 显示上启动 GUI Virtuoso/CIW。"""
        from .headless import start_headless_gui

        return start_headless_gui(
            self,
            command,
            code=code,
            label=label,
            runtime=runtime,
            log_dir=log_dir,
            log_level=log_level,
            log_max_bytes=log_max_bytes,
            log_code=log_code,
            cwd=cwd,
            screen=screen,
            window_manager=window_manager,
            display=display,
            startup_timeout=startup_timeout,
            timeout=timeout,
            exit_timeout=exit_timeout,
        )

    def _reuse_instance(
        self,
        instance: Instance,
        *,
        lazy_init: bool,
        timeout: float | None,
    ) -> Instance:
        if timeout is not None and instance.timeout != timeout:
            raise SkillConnectError(
                f"instance {instance.display!r} is already active with timeout "
                f"{instance.timeout!r}; close it first to change timeout"
            )
        if not lazy_init:
            instance._initialize()
        return instance

    def _reject_other_active(self, code: str) -> None:
        if self.allow_multiple_instances or not self._active:
            return
        active = next(iter(self._active.values()))
        if active.code == code:
            return
        raise InstanceAlreadyActive(
            f"client already has active instance {active.code!r}; close it before binding {code!r}"
        )

    def _bind_session(
        self,
        session: SessionInfo,
        *,
        lazy_init: bool = False,
        timeout: float | None = None,
    ) -> Instance:
        instance = Instance(self, session.code, label=session.label, timeout=timeout)
        instance.agent_version = session.agent_version
        try:
            # 默认在绑定阶段完成初始化；lazy_init=True 时留给首次使用按需完成。
            if not lazy_init:
                instance._initialize()
        except BaseException:
            instance.close()
            raise
        return instance

    # ---------- protocol helpers ----------

    def _request_list(
        self,
        *,
        timeout: float = 10.0,
        deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        """通过远程连接发送 LIST；sessions/check_connection 共用。"""

        if deadline is None:
            transport = self._ensure_connected()
            wait = timeout
        else:
            transport = self._ensure_connected(timeout=_remaining(deadline, "connection"))
            wait = _remaining(deadline, "connection check")
        request_id = protocol.new_request_id()
        reply = self._roundtrip(
            transport,
            {"type": protocol.LIST, "request_id": request_id},
            {protocol.LIST_RESULT},
            timeout=wait,
        )
        return list(reply.get("instances", []))

    def _roundtrip(
        self,
        transport: Transport,
        message: dict[str, Any] | protocol.BinaryFrame,
        types: set[str],
        *,
        timeout: float,
        instance: Instance | None = None,
    ) -> dict[str, Any]:
        """发送一条请求并等待指定回复；先注册路由，避免应答早到被投进默认队列。"""

        request_id = str(protocol.frame_meta(message)["request_id"])
        replies = transport.expect(request_id)
        try:
            self._trace(message)
            try:
                transport.send(message)
            except (TransportError, WireError):
                if instance is not None and self.is_local:
                    self._abandon_instance(instance)
                else:
                    self._on_transport_failure()
                raise
            return self._wait_for(
                replies,
                request_id,
                types,
                timeout=timeout,
                instance=instance,
            )
        finally:
            transport.release(request_id)

    def _wait_for(
        self,
        replies: queue.Queue[Any],
        request_id: str,
        types: set[str],
        *,
        timeout: float,
        instance: Instance | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"timed out waiting for {sorted(types)}")
            message = self._next_reply(replies, remaining, instance=instance)
            kind = protocol.frame_meta(message).get("type")
            if kind == protocol.ERROR:
                if not isinstance(message, dict):
                    raise ProtocolError("ERROR must be a JSON frame")
                error = message.get("error") or {}
                raise exception_for(
                    str(error.get("code", "SKILL_ERROR")),
                    str(error.get("message", "request failed")),
                    details=dict(error.get("details") or {}),
                    request_id=request_id,
                    retryable=bool(error.get("retryable", False)),
                )
            if kind in types:
                if not isinstance(message, dict):
                    raise ProtocolError(f"expected JSON reply for {kind}")
                return message

    def _next_reply(
        self,
        replies: queue.Queue[Any],
        timeout: float | None,
        *,
        instance: Instance | None = None,
    ) -> dict[str, Any]:
        """从请求专属队列取一帧，并把超时/断开统一转成异常。"""

        if timeout is None:
            while True:
                try:
                    message = replies.get(timeout=_REPLY_POLL_INTERVAL)
                    break
                except queue.Empty:
                    if self._closed and instance is None:
                        raise SessionGone("client is closed") from None
                    if instance is not None and (instance._closed or self._closed):
                        raise SessionGone("instance is closed") from None
        else:
            try:
                message = replies.get(timeout=timeout)
            except queue.Empty as exc:
                raise TransportError("timed out waiting for a reply") from exc
        if message is None:
            if instance is not None and (instance._closed or self._closed):
                raise SessionGone("instance is closed")
            if instance is not None and self.is_local:
                # 本地 Agent 随 CIW 退出时没有 Bridge 补 INSTANCE_GONE，
                # 直接按实例失联处理，Client 保持可用。
                self._abandon_instance(instance)
                raise InstanceGone(f"instance {instance.display} is gone (connection closed)")
            self._on_transport_failure()
            raise SessionGone("connection closed while waiting for a reply")
        if isinstance(message, BaseException):
            if instance is not None and self.is_local:
                self._abandon_instance(instance)
            else:
                self._on_transport_failure()
            if isinstance(message, WireError):
                raise message
            raise TransportError(str(message)) from message
        return message

    def close(self) -> None:
        with self._headless_lock:
            with self._instances_lock:
                headless = [
                    instance for instance in self._headless_instances if not instance._exited
                ]
            for instance in headless:
                if not self._closed and not instance._closed:
                    with contextlib.suppress(Exception):
                        instance.exit()
                if not instance._exited:
                    instance._force_headless_cleanup()
            with self._instances_lock:
                self._headless_instances.clear()
            # 先在锁内封闭 Client 并摘除活跃实例，避免并发 instance() 在关闭过程中重新绑定。
            with self._bind_lock:
                first = not self._closed
                self._closed = True
                instances = list(self._active.values())
                self._active.clear()
        if first:
            # 关闭所有 Instance（含各自的数据连接与待释放引用）。
            for instance in instances:
                instance.close()
        # 失败路径可能已把 _closed 置位；资源清理仍须完成且只做一次。
        self._cleanup_transports()

    def _cleanup_transports(self) -> None:
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
            with self._local_lock:
                local_transports = list(self._local.values())
                self._local.clear()
            # 与首次建连同锁，避免握手结束后把连接写回已清理的 Client。
            with self._remote_lock:
                injected, self._injected = self._injected, None
                self._injected_ready = False
                ssh, self._ssh = self._ssh, None
        for transport in local_transports:
            transport.close()
        if injected is not None:
            injected.close()
        if ssh is not None:
            ssh.close()

    def _on_transport_failure(self) -> None:
        """连接层失败时封闭 Client，后续操作不再复用坏连接。"""

        with self._bind_lock:
            if self._closed:
                return
            self._closed = True
            self._active.clear()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _alive(entry: dict[str, Any]) -> bool:
    pid = _int_or_none(entry.get("pid"))
    ciw_pid = _int_or_none(entry.get("ciw_pid"))
    if pid is None or ciw_pid is None:
        return False
    agent = process_alive(pid, _int_or_none(entry.get("agent_start_ticks")))
    ciw = process_alive(ciw_pid, _int_or_none(entry.get("ciw_start_ticks")))
    return agent is not False and ciw is not False


def _run_start_exception(message: str, details: dict[str, Any]) -> BaseException:
    raw_errno = details.get("errno")
    errno = raw_errno if isinstance(raw_errno, int) and not isinstance(raw_errno, bool) else None
    raw_filename = details.get("filename")
    filename = raw_filename if isinstance(raw_filename, str) else None
    raw_strerror = details.get("strerror")
    strerror = str(raw_strerror) if raw_strerror is not None else message
    if errno is not None:
        if filename is not None:
            return OSError(errno, strerror, filename)
        return OSError(errno, strerror)
    raw_kind = details.get("kind")
    kind = raw_kind if isinstance(raw_kind, str) else ""
    if kind in {"UnicodeEncodeError", "UnicodeDecodeError"}:
        unicode_error = _unicode_error_from_details(str(kind), details)
        if unicode_error is not None:
            return unicode_error
        return ValueError(message)
    if kind == "ValueError":
        return ValueError(message)
    if kind == "TypeError":
        return TypeError(message)
    if kind == "IndexError":
        return IndexError(message)
    if kind == "OverflowError":
        return OverflowError(message)
    return OSError(message)


def _unicode_error_from_details(
    kind: str,
    details: dict[str, Any],
) -> UnicodeError | None:
    raw_encoding = details.get("encoding")
    raw_reason = details.get("reason")
    raw_start = details.get("start")
    raw_end = details.get("end")
    raw_object = details.get("object")
    object_kind = details.get("object_kind")
    if not isinstance(raw_encoding, str) or not isinstance(raw_reason, str):
        return None
    if isinstance(raw_start, bool) or not isinstance(raw_start, int):
        return None
    if isinstance(raw_end, bool) or not isinstance(raw_end, int):
        return None
    obj: str | bytes
    if object_kind == "str":
        if not isinstance(raw_object, str):
            return None
        obj = raw_object
    elif object_kind == "bytes":
        try:
            decoded = _run.unwire_value(raw_object)
        except ValueError:
            return None
        if not isinstance(decoded, bytes):
            return None
        obj = decoded
    else:
        return None
    if kind == "UnicodeEncodeError":
        if not isinstance(obj, str):
            return None
        try:
            return UnicodeEncodeError(raw_encoding, obj, raw_start, raw_end, raw_reason)
        except (TypeError, ValueError):
            return None
    if not isinstance(obj, bytes):
        return None
    try:
        return UnicodeDecodeError(raw_encoding, obj, raw_start, raw_end, raw_reason)
    except (TypeError, ValueError):
        return None


def local_path(value: str | os.PathLike[str]) -> Path:
    return Path(value)


def _version() -> str:
    from .. import __version__

    return __version__


def _version_field(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def _validate_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a positive finite number")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be a positive finite number")
    return value


def _remaining(deadline: float, operation: str) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TransportError(f"timed out during {operation}")
    return remaining


__all__ = ["Client"]
