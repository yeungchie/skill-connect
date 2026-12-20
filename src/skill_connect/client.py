"""Python client: connection lifecycle, sessions and instance binding."""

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
from typing import TYPE_CHECKING, Any, NoReturn, Self

from . import _run, protocol
from ._runtime import normalize_code, process_alive
from .errors import (
    AmbiguousInstance,
    ClientClosed,
    InstanceAlreadyActive,
    InstanceGone,
    InstanceNotFound,
    ProtocolError,
    SessionGone,
    TransportError,
    WireError,
    exception_for,
)
from .instance import Instance
from .result import SessionInfo, _int_or_none, _session_from_registry
from .transport import LocalTransport, ParamikoTransport, SSHTransport, Transport
from .transport._target import validate_destination
from .transport.local import default_runtime_dir, list_instances
from .transport.ssh import _validate_server_alive

if TYPE_CHECKING:
    from .local_client import LocalClient
    from .remote_client import RemoteClient


class Client:
    """连接到一个 SSH 目标或本机 runtime。

    对外只提供 ``Client.local()`` / ``Client.by_ssh_alias()`` /
    ``Client.by_host()`` 三个构造入口，避免用户直接组合
    ssh_alias/host/local 这些互斥参数。远程 Client 创建时不建连，
    首次远程操作或 ``check_connection()`` 时建立唯一连接。
    """

    allow_multiple_instances = False

    def __init__(
        self,
        *,
        _ssh_alias: str | None = None,
        _host: str | None = None,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        server_alive_interval: int | None = None,
        server_alive_count_max: int | None = None,
        remote_command: str | None = None,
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
            raise TypeError(
                "construct a Client with Client.local(), "
                "Client.by_ssh_alias(ssh_alias, ...), or Client.by_host(host, ...)"
            )
        # 空字符串会被 ssh 当成合法目标，提前拒绝，避免生成 host = "" 的配置。
        if _ssh_alias == "":
            raise TypeError("ssh_alias must not be empty")
        if _host == "":
            raise TypeError("host must not be empty")
        if _ssh_alias is not None and _host is not None:
            raise TypeError("pass either ssh_alias= or host=, not both")
        if _local and (_ssh_alias is not None or _host is not None):
            raise TypeError("a local Client cannot take ssh_alias= or host=")
        if _ssh_alias is not None:
            validate_destination(_ssh_alias, field="ssh_alias")
        if _host is not None:
            validate_destination(_host, field="host")
        self.ssh_alias = _ssh_alias
        self.host = _host
        self.user = user
        self.password = password
        self.is_local = _local
        if not _local and _ssh_alias is None and _host is None and _transport is None:
            raise TypeError("a remote Client needs ssh_alias=... or host=...")
        self._key = key
        self._port = port
        self._ssh_options = list(ssh_options or ())
        # 提前校验探活参数，避免等到首次建立连接才报错。
        _validate_server_alive(server_alive_interval, server_alive_count_max)
        self._server_alive_interval = server_alive_interval
        self._server_alive_count_max = server_alive_count_max
        self._remote_command = remote_command
        self._known_hosts = known_hosts
        self._host_key_policy = host_key_policy
        self._runtime = default_runtime_dir() if runtime is None else local_path(runtime)
        self.inline = protocol.clamp_inline_budget(inline)
        self.chunk = protocol.clamp_chunk_size(chunk)
        self._ssh: Transport | None = None
        self._injected = _transport
        self._injected_ready = False
        self.server_version: str | None = None
        self._local: dict[str, LocalTransport] = {}
        self._local_lock = threading.RLock()
        self._instances: weakref.WeakSet[Instance] = weakref.WeakSet()
        self._instances_lock = threading.Lock()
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
        self._closed = False
        self._version_warned = False
        self.trace: Callable[[dict[str, Any]], None] | None = None

    @classmethod
    def local(
        cls,
        *,
        runtime: str | os.PathLike[str] | None = None,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> "LocalClient":
        """本机模式：直接访问同一台机器上的 Agent，不建立 SSH 连接。"""
        from .local_client import LocalClient

        return LocalClient(
            runtime=runtime,
            inline=inline,
            chunk=chunk,
        )

    @classmethod
    def by_ssh_alias(
        cls,
        ssh_alias: str,
        *,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        server_alive_interval: int | None = None,
        server_alive_count_max: int | None = None,
        remote_command: str | None = None,
        known_hosts: str | None = None,
        host_key_policy: str = "reject",
        inline: int | None = None,
        chunk: int | None = None,
    ) -> "RemoteClient":
        """按 ``~/.ssh/config`` 中的 Host 别名配置远程目标；构造时不建连。"""
        from .remote_client import RemoteClient

        return RemoteClient(
            ssh_alias=ssh_alias,
            user=user,
            password=password,
            key=key,
            port=port,
            ssh_options=ssh_options,
            server_alive_interval=server_alive_interval,
            server_alive_count_max=server_alive_count_max,
            remote_command=remote_command,
            known_hosts=known_hosts,
            host_key_policy=host_key_policy,
            inline=inline,
            chunk=chunk,
        )

    @classmethod
    def by_host(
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
        known_hosts: str | None = None,
        host_key_policy: str = "reject",
        inline: int | None = None,
        chunk: int | None = None,
    ) -> "RemoteClient":
        """按字面主机名或 IP 配置远程目标，不把它当 ssh 别名解析；构造时不建连。"""
        from .remote_client import RemoteClient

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
    ) -> "RemoteClient":
        """内部/测试用：注入已经建立的 transport，不再创建新连接。"""
        from .remote_client import RemoteClient

        return RemoteClient(
            _transport=transport,
            inline=inline,
            chunk=chunk,
        )

    # ---------- connection ----------

    def _make_remote_transport(self, connect_timeout: float = 10.0) -> Transport:
        """按当前配置建立一个远程 transport；每个连接对应一个 Bridge。"""

        destination = self.ssh_alias if self.ssh_alias is not None else self.host
        if destination is None:
            raise TransportError("a remote Client needs a destination")
        # ssh_alias 与 host 的差别只在 Paramiko：密码模式需要知道是否按 ssh config
        # 解析；系统 ssh 路径两者都原样作为 ssh 的 destination。
        if self.password:
            return ParamikoTransport(
                destination,
                ssh_alias=self.ssh_alias is not None,
                user=self.user,
                password=self.password,
                key=self._key,
                port=self._port,
                remote_command=self._remote_command,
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
            remote_command=self._remote_command,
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

    def _handshake(self, transport: Transport, timeout: float = 10.0) -> dict[str, Any]:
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
        if reply.get("type") != protocol.HELLO_ACK:
            raise TransportError(f"unexpected handshake reply: {reply.get('type')}")
        if int(reply.get("protocol", 0)) != protocol.PROTOCOL_VERSION:
            raise TransportError(
                f"protocol mismatch: client {protocol.PROTOCOL_VERSION}, "
                f"server {reply.get('protocol')}"
            )
        self._session_id = reply.get("session_id")
        self.server_version = reply.get("server_version") or reply.get("version")
        encoding = reply.get("encoding")
        self._server_encoding = encoding if isinstance(encoding, str) and encoding else None
        if (
            not self._version_warned
            and self.server_version
            and self.server_version != client_version
        ):
            self._version_warned = True
            warnings.warn(
                f"skill-connect version mismatch: client {client_version}, "
                f"server {self.server_version}; align both sides if behavior differs",
                RuntimeWarning,
                stacklevel=3,
            )
        return reply

    def _existing_connection(self) -> Transport | None:
        """只返回已经建立的连接，绝不触发首次建连。"""

        if self._ssh is not None:
            return self._ssh
        if self._injected is not None and self._injected_ready:
            return self._injected
        return None

    def _trace(self, frame: dict[str, Any]) -> None:
        if self.trace is not None:
            self.trace(frame)

    def _transport_for(self, code: str) -> Transport:
        """返回指定实例使用的 transport。"""

        if not self.is_local:
            return self._ensure_connected()
        key = normalize_code(code)
        with self._local_lock:
            transport = self._local.get(key)
            if transport is None:
                transport = LocalTransport(key, runtime=self._runtime)
                self._handshake(transport)
                self._local[key] = transport
            return transport

    def _transport_for_instance(self, instance: "Instance") -> Transport:
        transport = self._transport_for(instance.code)
        instance._transport_obj = transport
        instance._session_id = self._session_id
        return transport

    def _close_instance_transport(self, code: str, transport: Transport) -> None:
        with self._local_lock:
            if self._local.get(code) is transport:
                self._local.pop(code, None)
        transport.close()

    def _abandon_instance(self, instance: "Instance") -> None:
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

    def _detach_instance(self, instance: "Instance") -> None:
        """远程 Client 收到 Instance.close() 后的钩子；本机模式无操作。"""

    def _register_instance(self, instance: "Instance") -> None:
        with self._instances_lock:
            self._instances.add(instance)
        with self._bind_lock:
            self._active[instance.code] = instance

    def _instance_snapshot(self) -> list["Instance"]:
        with self._instances_lock:
            return list(self._instances)

    @property
    def active_instances(self) -> tuple["Instance", ...]:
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
        self._request_list(deadline=deadline)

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
        try:
            self._send_run_frame(transport, message)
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

    def _send_run_input(
        self,
        transport: Transport,
        request_id: str,
        data: bytes,
    ) -> None:
        chunk_size = max(protocol.MIN_CHUNK_SIZE, min(self.chunk, protocol.MAX_CHUNK_SIZE))
        for seq, offset in enumerate(range(0, len(data), chunk_size)):
            piece = data[offset : offset + chunk_size]
            frame = {
                "type": protocol.RUN_INPUT,
                "request_id": request_id,
                "seq": seq,
                "data": _run.encode_bytes(piece),
            }
            self._send_run_frame(transport, frame)

    def _send_run_frame(self, transport: Transport, message: dict[str, Any]) -> None:
        self._trace(message)
        try:
            transport.send(message)
        except (TransportError, WireError):
            self._on_transport_failure()
            raise

    def _wait_run_ready(
        self,
        replies: "queue.Queue[Any]",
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
            kind = message.get("type")
            if kind == protocol.RUN_READY:
                return
            if kind == protocol.ERROR:
                self._raise_run_error(message, request_id=request_id)
            raise ProtocolError(f"unexpected reply before RUN_INPUT: {kind}")

    def _collect_run_reply(
        self,
        replies: "queue.Queue[Any]",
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
            kind = message.get("type")
            if kind == protocol.ERROR:
                self._raise_run_error(message, request_id=request_id)
            if kind == protocol.RUN_RESULT:
                meta = self._parse_run_metadata(message, kind)
                try:
                    stdout = _run.decode_bytes(message.get("stdout"))
                    stderr = _run.decode_bytes(message.get("stderr"))
                except ValueError as exc:
                    raise ProtocolError(str(exc)) from exc
                return (
                    stdout,
                    stderr,
                    int(meta["returncode"]),
                    bool(meta["timed_out"]),
                    meta.get("encoding"),
                )
            if kind == protocol.RUN_BEGIN:
                metadata = self._parse_run_metadata(message, kind)
                out_chunks.clear()
                err_chunks.clear()
                next_seq = {"stdout": 0, "stderr": 0}
                chunk_count = 0
                continue
            if kind == protocol.RUN_CHUNK:
                if metadata is None:
                    raise ProtocolError("RUN_CHUNK received before RUN_BEGIN")
                stream = message.get("stream")
                if stream not in ("stdout", "stderr"):
                    raise ProtocolError(f"invalid RUN_CHUNK stream: {stream!r}")
                seq = message.get("seq")
                if isinstance(seq, bool) or not isinstance(seq, int) or seq != next_seq[stream]:
                    raise ProtocolError(f"RUN_CHUNK sequence mismatch for {stream}")
                try:
                    piece = _run.decode_bytes(message.get("data"))
                except ValueError as exc:
                    raise ProtocolError(str(exc)) from exc
                if stream == "stdout":
                    out_chunks.append(piece)
                else:
                    err_chunks.append(piece)
                next_seq[stream] += 1
                chunk_count += 1
                continue
            if kind == protocol.RUN_END:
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
        if kind == protocol.RUN_BEGIN:
            for key in ("stdout_size", "stderr_size"):
                value = message.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ProtocolError(f"RUN_BEGIN has invalid {key}")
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

        if self._closed:
            raise ClientClosed("client is closed")
        if self.is_local:
            sessions = [
                _session_from_registry(entry)
                for entry in list_instances(self._runtime)
                if _alive(entry)
            ]
        else:
            sessions = [_session_from_registry(item) for item in self._request_list()]
        for session in sessions:
            session._client = self
        return tuple(sessions)

    def instance(self, code: str | None = None, *, label: str | None = None) -> "Instance":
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
                    return existing
                # 先确认 code 真实存在，再检查单活跃实例限制。
                self._reject_other_active(key)
                return self._bind_session(matches[0])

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
                return existing
            self._reject_other_active(session.code)
            return self._bind_session(session)

    def _reject_other_active(self, code: str) -> None:
        if self.allow_multiple_instances or not self._active:
            return
        active = next(iter(self._active.values()))
        if active.code == code:
            return
        raise InstanceAlreadyActive(
            f"client already has active instance {active.code!r}; close it before binding {code!r}"
        )

    def _bind_session(self, session: SessionInfo) -> "Instance":
        return Instance(self, session.code, label=session.label)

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
        message: dict[str, Any],
        types: set[str],
        *,
        timeout: float,
        instance: "Instance | None" = None,
    ) -> dict[str, Any]:
        """发送一条请求并等待指定回复；先注册路由，避免应答早到被投进默认队列。"""

        request_id = str(message["request_id"])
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
        replies: "queue.Queue[Any]",
        request_id: str,
        types: set[str],
        *,
        timeout: float,
        instance: "Instance | None" = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"timed out waiting for {sorted(types)}")
            message = self._next_reply(replies, remaining, instance=instance)
            if message.get("type") == protocol.ERROR:
                error = message.get("error") or {}
                raise exception_for(
                    str(error.get("code", "SKILL_ERROR")),
                    str(error.get("message", "request failed")),
                    details=dict(error.get("details") or {}),
                    request_id=request_id,
                    retryable=bool(error.get("retryable", False)),
                )
            if message.get("type") in types:
                return message

    def _next_reply(
        self,
        replies: "queue.Queue[Any]",
        timeout: float | None,
        *,
        instance: "Instance | None" = None,
    ) -> dict[str, Any]:
        """从请求专属队列取一帧，并把超时/断开统一转成异常。"""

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

    def __enter__(self) -> Self:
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
    kind = details.get("kind")
    if kind == "ValueError":
        return ValueError(message)
    if kind == "TypeError":
        return TypeError(message)
    if kind == "IndexError":
        return IndexError(message)
    return OSError(message)


def local_path(value: str | os.PathLike[str]) -> Path:
    return Path(value)


def _version() -> str:
    from . import __version__

    return __version__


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
