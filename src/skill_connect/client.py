"""Python client: Client, Instance and Result."""

import contextlib
import json
import os
import queue
import secrets
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from . import protocol
from .convert import from_wire, to_wire
from .errors import (
    AmbiguousInstance,
    ArgTooLarge,
    BusyError,
    ClientClosed,
    InstanceAlreadyActive,
    InstanceGone,
    InstanceNotFound,
    ProtocolError,
    SessionGone,
    SkillConnectError,
    SkillError,
    SkillEvalError,
    SkillTimeout,
    TransportError,
    UncertainError,
    WireError,
    exception_for,
)
from .transport import LocalTransport, ParamikoTransport, SSHTransport, Transport
from .transport.local import default_runtime_dir, list_instances, normalize_code
from .values import (
    DPL,
    BoundSymbol,
    NamespaceCollection,
    SkillList,
    SkillNamespace,
    SkillObject,
    SkillPlist,
    SkillTable,
    Symbol,
    WireRef,
    XferRef,
    list2dpl,
)

if TYPE_CHECKING:
    from .local_client import LocalClient
    from .remote_client import RemoteClient


@dataclass
class ErrorInfo:
    code: str
    message: str
    repr: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    retryable: bool = False


@dataclass
class Result:
    status: str
    value: Any = None
    error: ErrorInfo | None = None
    request_id: str | None = None
    instance: str | None = None
    queue_ms: int = 0
    exec_ms: int = 0
    transfer_ms: int = 0
    duration_ms: int = 0
    executed: bool = False
    retryable: bool = False
    chunked: bool = False

    @property
    def ok(self) -> bool:
        return self.status == protocol.STATUS_OK

    def raise_for_status(self) -> Self:
        if self.ok:
            return self
        if self.status == protocol.STATUS_BUSY:
            raise BusyError(self.error.message if self.error else "instance is busy")
        if self.status == protocol.STATUS_TIMEOUT:
            raise SkillTimeout(self.error.message if self.error else "execution timed out")
        if self.status == protocol.STATUS_UNCERTAIN:
            raise UncertainError(
                self.error.message if self.error else "result is uncertain",
                request_id=self.request_id,
            )
        if self.error is not None:
            raise exception_for(
                self.error.code,
                self.error.message,
                details=self.error.details,
                request_id=self.request_id,
                retryable=self.error.retryable,
            )
        raise SkillEvalError("SKILL execution failed")


@dataclass
class SessionInfo:
    code: str
    label: str = ""
    pid: int | None = None
    workdir: str = ""
    hostname: str = ""
    agent_alive: bool = True
    ciw_alive: bool = True
    last_seen: float | None = None
    agent_version: str = ""
    # sessions() 返回时绑定所属 Client，用于直接取得实例句柄；
    # 参与比较会破坏两处独立查询的相等性，repr 里也不展示实现细节。
    _client: "Client | None" = field(default=None, repr=False, compare=False)

    def instance(self) -> "Instance":
        """返回该会话对应的实例；等价于 ``client.instance(session.code)``。"""

        if self._client is None:
            raise TypeError("session is not bound to a client")
        return self._client.instance(self.code)


@dataclass
class BusyStatus:
    state: str
    queue_depth: int = 0
    running_request: str | None = None
    waited_ms: int = 0


def wrap_code(code: str) -> str:
    return f"progn(\n{code}\n)"


class Client:
    """连接到一个 SSH 目标或本机 runtime。

    对外只提供 ``Client.local()`` / ``Client.by_alias()`` /
    ``Client.by_hostname()`` 三个构造入口，避免用户直接组合
    alias/hostname/local 这些互斥参数。
    """

    allow_multiple_instances = False

    def __init__(
        self,
        *,
        _alias: str | None = None,
        _hostname: str | None = None,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        remote_command: str | None = None,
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
                "Client.by_alias(alias, ...), or Client.by_hostname(hostname, ...)"
            )
        # 空字符串会被 ssh 当成合法目标，提前拒绝，避免生成 hostname = "" 的配置。
        if _alias == "":
            raise TypeError("alias must not be empty")
        if _hostname == "":
            raise TypeError("hostname must not be empty")
        if _alias is not None and _hostname is not None:
            raise TypeError("pass either alias= or hostname=, not both")
        if _local and (_alias is not None or _hostname is not None):
            raise TypeError("a local Client cannot take alias= or hostname=")
        self.alias = _alias
        self.hostname = _hostname
        self.user = user
        self.password = password
        self.is_local = _local
        if not _local and _alias is None and _hostname is None and _transport is None:
            raise TypeError("a remote Client needs alias=... or hostname=...")
        self._key = key
        self._port = port
        self._ssh_options = list(ssh_options or ())
        self._remote_command = remote_command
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
        # 首次建立连接的互斥：并发 _remote() 只能创建一条 SSH。
        self._remote_lock = threading.Lock()
        # 资源清理只做一次；失败路径可能先置 _closed，close() 仍需完成清理。
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        # 当前活跃的 Instance，按 code 索引；remote 模式最多一个，local 可多个。
        self._active: dict[str, Instance] = {}
        self._session_id: str | None = None
        self._closed = False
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
    def by_alias(
        cls,
        alias: str,
        *,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        remote_command: str | None = None,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> "RemoteClient":
        """按 ``~/.ssh/config`` 中的 Host 别名连接。"""
        from .remote_client import RemoteClient

        return RemoteClient(
            alias=alias,
            user=user,
            password=password,
            key=key,
            port=port,
            ssh_options=ssh_options,
            remote_command=remote_command,
            inline=inline,
            chunk=chunk,
        )

    @classmethod
    def by_hostname(
        cls,
        hostname: str,
        *,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        remote_command: str | None = None,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> "RemoteClient":
        """按字面主机名或 IP 连接，不把它当 ssh 别名解析。"""
        from .remote_client import RemoteClient

        return RemoteClient(
            hostname=hostname,
            user=user,
            password=password,
            key=key,
            port=port,
            ssh_options=ssh_options,
            remote_command=remote_command,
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

    def _make_remote_transport(self) -> Transport:
        """按当前配置建立一个远程 transport；每个连接对应一个 Bridge。"""

        destination = self.alias if self.alias is not None else self.hostname
        if destination is None:
            raise TransportError("a remote Client needs a destination")
        # alias 与 hostname 的差别只在 Paramiko：密码模式需要知道是否按 ssh config
        # 解析；系统 ssh 路径两者都原样作为 ssh 的 destination。
        if self.password:
            return ParamikoTransport(
                destination,
                alias=self.alias is not None,
                user=self.user,
                password=self.password,
                key=self._key,
                port=self._port,
                remote_command=self._remote_command,
            )
        return SSHTransport(
            destination,
            user=self.user,
            port=self._port,
            key=self._key,
            ssh_options=self._ssh_options,
            remote_command=self._remote_command,
        )

    def _remote(self) -> Transport:
        if self._closed:
            raise ClientClosed("client is closed")
        # 并发首次调用只允许建立一条连接；握手期间也持锁，避免两条 SSH 互相覆盖。
        with self._remote_lock:
            if self._closed:
                raise ClientClosed("client is closed")
            if self._injected is not None:
                if not self._injected_ready:
                    self._handshake(self._injected)
                    self._injected_ready = True
                return self._injected
            if self._ssh is not None:
                return self._ssh
            transport = self._make_remote_transport()
            try:
                self._handshake(transport)
            except Exception:
                transport.close()
                raise
            self._ssh = transport
            return transport

    def _control_transport(self) -> Transport:
        """sessions() 使用的连接；远程 Client 只有一条 SSH。"""

        return self._remote()

    def _handshake(self, transport: Transport) -> dict[str, Any]:
        hello = {
            "type": protocol.HELLO,
            "protocol": protocol.PROTOCOL_VERSION,
            "client_version": _version(),
            "max_frame": protocol.DEFAULT_MAX_FRAME,
            "inline": self.inline,
            "chunk": self.chunk,
        }
        self._trace(hello)
        transport.send(hello)
        reply = transport.recv(timeout=10.0)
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
        return reply

    def _trace(self, frame: dict[str, Any]) -> None:
        if self.trace is not None:
            self.trace(frame)

    def _transport_for(self, code: str) -> Transport:
        """返回指定实例使用的 transport。"""

        if not self.is_local:
            return self._remote()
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

    def active_instances(self) -> tuple["Instance", ...]:
        """返回当前活跃 Instance 的不可变快照。"""

        with self._bind_lock:
            return tuple(instance for instance in self._active.values() if not instance._closed)

    # ---------- reference release ----------

    _RELEASE_BATCH_SIZE = 256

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

    def sessions(self) -> list[SessionInfo]:
        if self._closed:
            raise ClientClosed("client is closed")
        if self.is_local:
            sessions = [
                _session_from_registry(entry)
                for entry in list_instances(self._runtime)
                if _alive(entry)
            ]
        else:
            transport = self._control_transport()
            request_id = protocol.new_request_id()
            reply = self._roundtrip(
                transport,
                {"type": protocol.LIST, "request_id": request_id},
                {protocol.LIST_RESULT},
                timeout=10.0,
            )
            sessions = [_session_from_registry(item) for item in reply.get("instances", [])]
        for session in sessions:
            session._client = self
        return sessions

    def instance(self, code: str | None = None, *, label: str | None = None) -> "Instance":
        if code is None and label is None:
            raise TypeError("instance() needs code or label")

        with self._bind_lock:
            if self._closed:
                raise ClientClosed("client is closed")

            if code is not None:
                key = normalize_code(code)
                existing = self._active.get(key)
                sessions = self.sessions()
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

            sessions = self.sessions()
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
        timeout: float,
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
            injected, self._injected = self._injected, None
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


class Instance:
    def __init__(self, client: Client, code: str, label: str | None = None) -> None:
        self.client = client
        self.code = normalize_code(code)
        self.display = protocol.display_code(self.code)
        self.label = label
        # 同一 Instance 的请求、上传与 namespace 缓存共用这把可重入锁。
        self._lock = threading.RLock()
        self._closed = False
        self._transport_obj: Transport | None = None
        self._session_id: str | None = None
        self._releases: list[str] = []
        self._release_lock = threading.Lock()
        self._namespace = NamespaceCollection(self)
        client._register_instance(self)

    @property
    def namespace(self) -> NamespaceCollection:
        return self._namespace

    @property
    def session_id(self) -> str | None:
        """该 Instance 数据连接的会话 ID；尚未连接时为 None。"""

        return self._session_id

    def _ensure_open(self) -> None:
        if self._closed or self.client._closed:
            raise SessionGone("instance is closed")

    def _transport(self) -> Transport:
        self._ensure_open()
        if self._transport_obj is not None:
            return self._transport_obj
        return self.client._transport_for_instance(self)

    def _send(self, transport: Transport, message: dict[str, Any]) -> None:
        try:
            transport.send(message)
        except (TransportError, WireError) as exc:
            if self._closed or self.client._closed:
                raise SessionGone("instance is closed") from exc
            if self.client.is_local:
                # 本地实例的 socket 断了只影响它自己；其它实例仍可继续使用。
                self.client._abandon_instance(self)
            else:
                self.client._on_transport_failure()
            raise

    def _release(self, ref_id: str, *, flush: bool = False) -> None:
        """把引用 ID 排入本 Instance 的队列，攒批后发送。"""

        with self._release_lock:
            if self._closed or self.client._closed:
                return
            self._releases.append(ref_id)
            if not flush and len(self._releases) < Client._RELEASE_BATCH_SIZE:
                return
            batch = self._releases[:]
            self._releases.clear()
        self._flush_release_batch(batch)

    def flush_releases(self) -> None:
        with self._release_lock:
            if self._closed or self.client._closed or not self._releases:
                return
            batch = self._releases[:]
            self._releases.clear()
        self._flush_release_batch(batch)

    def _flush_release_batch(self, ref_ids: list[str]) -> None:
        if not ref_ids:
            return
        transport = self._transport_obj
        if transport is None:
            # 还没建立连接就说明服务端没有该会话的引用，直接丢弃即可。
            return
        # 引用释放不能阻塞在另一个线程的请求上；拿不到锁就留待下一次请求前冲刷。
        if not self._lock.acquire(blocking=False):
            with self._release_lock:
                self._releases[0:0] = ref_ids
            return
        try:
            frame = {
                "type": protocol.RELEASE_BATCH,
                "instance": self.display,
                "ref_ids": ref_ids,
            }
            self.client._trace(frame)
            transport.send(frame)
        except Exception:
            # 断连、解释器退出或 transport 已关闭时无需补救：
            # 会话结束时服务端会通过 RELEASE_SESSION 统一回收。
            pass
        finally:
            self._lock.release()

    def exec(
        self,
        code: str,
        *,
        timeout: float = 30.0,
        queue: bool = True,
        wrap: bool = True,
    ) -> Result:
        request_id = protocol.new_request_id()
        payload = wrap_code(code) if wrap else code
        return self._request(
            {
                "type": protocol.EXEC,
                "request_id": request_id,
                "instance": self.display,
                "code": payload,
                "expr": code,
                "wrap": False,
                "timeout": float(timeout),
                "queue": bool(queue),
            },
            timeout=timeout + 60.0,
        )

    def busy(self, timeout: float = 1.0) -> BusyStatus:
        with self._lock:
            self._ensure_open()
            request_id = protocol.new_request_id()
            self.flush_releases()
            transport = self._transport()
            frame = {
                "type": protocol.BUSY,
                "request_id": request_id,
                "instance": self.display,
                "timeout": float(timeout),
            }
            message = self.client._roundtrip(
                transport,
                frame,
                {protocol.BUSY},
                timeout=timeout + 5.0,
                instance=self,
            )
            return BusyStatus(
                state=str(message.get("state", "unknown")),
                queue_depth=int(message.get("queue_depth", 0)),
                running_request=message.get("running_request"),
                waited_ms=int(message.get("waited_ms", 0)),
            )

    def query(self, request_id: str) -> Result:
        return self._request(
            {
                "type": protocol.QUERY,
                "request_id": request_id,
                "instance": self.display,
            },
            timeout=15.0,
        )

    # ---------- streaming and structured operations ----------

    def _request(self, message: dict[str, Any], *, timeout: float) -> Result:
        with self._lock:
            self._ensure_open()
            return self._request_locked(message, timeout=timeout)

    def _request_locked(self, message: dict[str, Any], *, timeout: float) -> Result:
        request_id = str(message.get("request_id") or protocol.new_request_id())
        message["request_id"] = request_id
        # 先送出积压的引用释放，保证服务端槽位在本次请求前尽快回收。
        self.flush_releases()
        transport = self._transport()
        replies = transport.expect(request_id)
        try:
            self.client._trace(message)
            self._send(transport, message)
            deadline = time.monotonic() + timeout
            stream: _StreamAssembler | None = None
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportError(f"timed out waiting for {request_id}")
                reply = self.client._next_reply(replies, remaining, instance=self)
                self.client._trace(reply)
                kind = reply.get("type")
                if kind == protocol.RES_DATA:
                    result = _result_from_message(reply, self.display)
                    result.value = _bind(result.value, self)
                    return result
                if kind in {protocol.ERROR, protocol.BUSY}:
                    result = _result_from_message(reply, self.display)
                    if result.error is not None and result.error.code == "INSTANCE_GONE":
                        # 服务端已确认实例失联；自动摘除，避免阻塞后续绑定。
                        self.client._abandon_instance(self)
                    return result
                if kind == protocol.RES_BEGIN:
                    stream = _StreamAssembler(
                        str(reply.get("kind", "list")),
                        _int_or_none(reply.get("total")),
                    )
                    continue
                if kind == protocol.RES_CHUNK:
                    if stream is None:
                        stream = _StreamAssembler("list", None)
                    stream.add(reply.get("data") or {})
                    continue
                if kind == protocol.RES_END:
                    value = stream.finish() if stream is not None else None
                    return Result(
                        status=str(reply.get("status", protocol.STATUS_OK)),
                        value=_bind(value, self),
                        request_id=request_id,
                        instance=self.display,
                        queue_ms=int(reply.get("queue_ms", 0)),
                        exec_ms=int(reply.get("exec_ms", 0)),
                        transfer_ms=int(reply.get("transfer_ms", 0)),
                        duration_ms=int(reply.get("duration_ms", 0)),
                        executed=bool(reply.get("executed", True)),
                        chunked=bool(reply.get("chunked", False)) or stream is not None,
                    )
        finally:
            transport.release(request_id)

    def _op(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        with self._lock:
            self._ensure_open()
            return self._op_locked(
                op,
                name=name,
                ref=ref,
                loc=loc,
                namespace=namespace,
                args=args,
                kwargs=kwargs,
                value=value,
                queue=queue,
                timeout=timeout,
                response_timeout=response_timeout,
            )

    def _op_locked(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        wire_args = [self._maybe_upload(item) for item in args]
        kw_wire: list[list[Any]] = []
        for key, item in (kwargs or {}).items():
            keyword = key if key.startswith("?") else "?" + key
            kw_wire.append([keyword, self._maybe_upload(item)])
        message = {
            "type": protocol.OP,
            "request_id": protocol.new_request_id(),
            "instance": self.display,
            "op": op,
            "name": name,
            "args": wire_args,
            "kwargs": {"$t": "table", "v": kw_wire},
            # queue=False 供 REPL 补全等“拿不到就放弃”的场景；普通调用仍默认排队。
            "timeout": float(timeout),
            "queue": bool(queue),
        }
        if ref:
            message["ref"] = ref
        if loc is not None:
            message["loc"] = loc
        if namespace:
            message["namespace"] = namespace
        if value is not None:
            message["value"] = self._maybe_upload(value)
        result = self._request(
            message,
            timeout=(
                response_timeout
                if response_timeout is not None
                else timeout + (60.0 if queue else 5.0)
            ),
        )
        self._raise_unsupported_op(result, op)
        result.raise_for_status()
        return result.value

    def _raise_unsupported_op(self, result: Result, op: str) -> None:
        """给旧服务端的 ``unsupported OP`` 补上 OP 名和修复步骤。

        旧版 SKILL 资产只回 ``unsupported OP``，用户看不到是哪个 OP。
        服务端升级后已经会带上 OP 名；这里专门兜住旧服务端，确保客户端
        至少把本次请求的 op 打出来。
        """

        error = result.error
        if error is None or error.code != "PROTOCOL_ERROR":
            return
        if error.message.strip() != "unsupported OP":
            return
        raise ProtocolError(
            f"server rejected OP {op!r} on instance {self.display}: "
            f"{error.message}. The loaded SKILL assets are older than this client; "
            "run `skill-connect-server install` from the matching checkout, then in CIW call "
            "`ycSkillConnect::Stop()`, reload the bootstrap, and `Start()`.",
            details={**error.details, "op": op},
            request_id=result.request_id,
        )

    def _maybe_upload(self, value: Any) -> Any:
        wire = to_wire(value)
        uploadable = isinstance(wire, (list, str)) or (
            isinstance(wire, dict) and wire.get("$t") == "table"
        )
        if not uploadable:
            return wire
        if self._wire_size(wire) <= self.client.inline:
            return wire
        prepared = self._prepare_arg(wire)
        if self._wire_size(prepared) <= self.client.inline:
            return prepared
        return self._upload_arg(prepared)

    @staticmethod
    def _wire_size(wire: Any) -> int:
        return len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")))

    def _prepare_arg(self, wire: Any, *, nested: bool = False) -> Any:
        if isinstance(wire, str):
            if nested and self._wire_size(wire) + 32 > self.client.chunk - 1024:
                return self._upload_arg(wire)
            return wire
        if isinstance(wire, list):
            prepared: Any = [self._prepare_arg(item, nested=True) for item in wire]
        elif isinstance(wire, dict) and wire.get("$t") == "table":
            prepared = {
                "$t": "table",
                "v": [
                    [
                        self._prepare_arg(key, nested=True),
                        self._prepare_arg(item, nested=True),
                    ]
                    for key, item in wire.get("v", [])
                ],
            }
        else:
            return wire
        if self._wire_size(prepared) + 32 > self.client.chunk - 1024:
            return self._upload_arg(prepared)
        return prepared

    def _upload_arg(self, wire: Any) -> dict[str, Any]:
        if isinstance(wire, list):
            kind, total = "list", len(wire)
        elif isinstance(wire, str):
            kind, total = "string", len(wire)
        elif isinstance(wire, dict) and wire.get("$t") == "table":
            kind, total = "table", len(wire.get("v", []))
        else:
            raise SkillConnectError("argument is too large to upload")
        arg_id = "a_" + secrets.token_hex(8)
        transport = self._transport()
        # 上传应答只带 arg_id（不带 request_id），按 arg_id 单独收帧。
        replies = transport.expect(arg_id)
        try:
            begin = {
                "type": protocol.ARG_BEGIN,
                "instance": self.display,
                "arg_id": arg_id,
                "kind": kind,
                "total": total,
            }
            self.client._trace(begin)
            self._send(transport, begin)
            for seq, chunk in enumerate(_arg_chunks(kind, wire, self.client.chunk)):
                frame = {
                    "type": protocol.ARG_CHUNK,
                    "instance": self.display,
                    "arg_id": arg_id,
                    "seq": seq,
                    "data": chunk,
                }
                self.client._trace(frame)
                self._send(transport, frame)
                self._wait_arg(arg_id, seq, replies)
            end = {
                "type": protocol.ARG_END,
                "instance": self.display,
                "arg_id": arg_id,
            }
            self.client._trace(end)
            self._send(transport, end)
            self._wait_arg(arg_id, -1, replies)
        finally:
            transport.release(arg_id)
        return {"$arg": arg_id, "kind": kind}

    def _wait_arg(self, arg_id: str, seq: int, replies: "queue.Queue[Any]") -> None:
        deadline = time.monotonic() + 30.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"timed out waiting for argument {arg_id}")
            reply = self.client._next_reply(replies, remaining, instance=self)
            self.client._trace(reply)
            if (
                reply.get("type") == protocol.ARG_ACK
                and reply.get("arg_id") == arg_id
                and (seq < 0 or int(reply.get("seq", seq)) == seq)
            ):
                return
            if reply.get("type") == protocol.ERROR and reply.get("request_id") == arg_id:
                raise exception_for(
                    str((reply.get("error") or {}).get("code", "ARG_ERROR")),
                    str((reply.get("error") or {}).get("message", "argument upload failed")),
                )

    def _fetch_xfer(self, reference: XferRef) -> Any:
        result = self._request(
            {
                "type": protocol.XFER_GET,
                "request_id": protocol.new_request_id(),
                "instance": self.display,
                "xfer_id": reference.xfer_id,
                "kind": reference.kind,
                "total": reference.total if reference.total is not None else "-",
            },
            timeout=120.0,
        )
        result.raise_for_status()
        return result.value

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """释放该 Instance 独占的数据连接与待释放引用。

        远程模式下连接由 Client 共享，这里只清理本地状态；本地模式下每个
        Instance 拥有自己的 Agent socket，关闭会让该连接上的在途请求失败。
        """

        if self._closed:
            return
        # 关闭前尽量送出待释放引用；若另一线程正占用数据锁则留给会话回收。
        with contextlib.suppress(Exception):
            self.flush_releases()
        self._closed = True
        transport = self._transport_obj
        self._transport_obj = None
        with self.client._bind_lock:
            if self.client._active.get(self.code) is self:
                self.client._active.pop(self.code, None)
            # 在绑定锁内发送 DETACH：保证它先于同 code 的重新绑定到达 Bridge，
            # 否则迟到的 DETACH 会误删新建立的 AgentLink。
            if transport is not None and not self.client.is_local and not self.client._closed:
                self.client._detach_instance(self)
        if transport is not None and self.client.is_local:
            self.client._close_instance_transport(self.code, transport)
        with self._release_lock:
            self._releases.clear()


class _StreamAssembler:
    def __init__(self, kind: str, total: int | None) -> None:
        self.kind = kind
        self.total = total
        self.items: list[Any] = []
        self.parts: list[str] = []
        self.entries: list[tuple[Any, Any]] = []
        self.chunks = 0

    def add(self, data: dict[str, Any]) -> None:
        self.chunks += 1
        if self.kind == "string":
            self.parts.append(str(data.get("text", "")))
            return
        if self.kind == "table":
            for pair in data.get("entries", []):
                if isinstance(pair, list) and len(pair) == 2:
                    self.entries.append((from_wire(pair[0]), from_wire(pair[1])))
            return
        for item in data.get("items", []):
            self.items.append(from_wire(item))

    def finish(self) -> Any:
        if self.kind == "string":
            return "".join(self.parts)
        if self.kind == "table":
            return SkillTable(self.entries)
        return self.items


def _bind(value: Any, instance: Instance) -> Any:
    if isinstance(value, Symbol) and not isinstance(value, BoundSymbol):
        # 服务端返回的 symbol 绑定到实例后可以像函数名一样调用。
        return BoundSymbol(value, instance)
    if isinstance(value, WireRef):
        if value.kind == "table":
            return SkillTable(instance=instance, ref_id=value.ref_id)
        if value.kind == "list":
            return SkillList(instance, ref_id=value.ref_id)
        return SkillObject(instance, value)
    if isinstance(value, XferRef):
        return instance._fetch_xfer(value)
    if isinstance(value, list):
        return [_bind(item, instance) for item in value]
    if isinstance(value, SkillTable):
        if value._live:
            return value
        return SkillTable(
            [(_bind(key, instance), _bind(item, instance)) for key, item in value._to_entries()]
        )
    return value


def _arg_chunks(kind: str, wire: Any, chunk_size: int) -> Iterator[dict[str, Any]]:
    limit = chunk_size - 1024
    if kind == "string":
        pos = 0
        while pos < len(wire):
            take = min(max(1, limit // 2), len(wire) - pos)
            while take > 1:
                if (
                    len(
                        json.dumps(
                            {"text": wire[pos : pos + take]},
                            ensure_ascii=False,
                        )
                    )
                    <= limit
                ):
                    break
                take //= 2
            yield {"text": wire[pos : pos + take]}
            pos += take
        return
    if kind == "list":
        items = list(wire)
        buffer: list[Any] = []
        size = 16
        for item in items:
            piece = len(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
            if piece + 32 > limit:
                raise ArgTooLarge("one list item is too large to upload")
            if buffer and size + piece + 1 > limit:
                yield {"items": buffer}
                buffer = []
                size = 16
            buffer.append(item)
            size += piece + 1
        if buffer:
            yield {"items": buffer}
        return
    entries = list(wire.get("v", []))
    buffer = []
    size = 16
    for pair in entries:
        piece = len(json.dumps(pair, ensure_ascii=False, separators=(",", ":")))
        if piece + 32 > limit:
            raise ArgTooLarge("one table entry is too large to upload")
        if buffer and size + piece + 1 > limit:
            yield {"entries": buffer}
            buffer = []
            size = 16
        buffer.append(pair)
        size += piece + 1
    if buffer:
        yield {"entries": buffer}


def _result_from_message(message: dict[str, Any], instance: str) -> Result:
    kind = message.get("type")
    status = str(message.get("status", protocol.STATUS_ERROR))
    if kind == protocol.BUSY:
        return Result(
            status=protocol.STATUS_BUSY,
            request_id=message.get("request_id"),
            instance=instance,
            error=ErrorInfo(code="BUSY", message="instance is busy"),
        )
    if kind == protocol.RES_DATA:
        return Result(
            status=protocol.STATUS_OK,
            value=from_wire(message.get("value")),
            request_id=message.get("request_id"),
            instance=instance,
            queue_ms=int(message.get("queue_ms", 0)),
            exec_ms=int(message.get("exec_ms", 0)),
            transfer_ms=int(message.get("transfer_ms", 0)),
            duration_ms=int(message.get("duration_ms", 0)),
            executed=bool(message.get("executed", True)),
        )
    if kind == protocol.RES_END:
        return Result(
            status=status,
            request_id=message.get("request_id"),
            instance=instance,
            queue_ms=int(message.get("queue_ms", 0)),
            exec_ms=int(message.get("exec_ms", 0)),
            transfer_ms=int(message.get("transfer_ms", 0)),
            duration_ms=int(message.get("duration_ms", 0)),
            executed=bool(message.get("executed", True)),
            chunked=bool(message.get("chunked", False)),
        )
    raw = message.get("error") or {}
    info = ErrorInfo(
        code=str(raw.get("code", "SKILL_ERROR")),
        message=str(raw.get("message", "SKILL execution failed")),
        repr=str(raw.get("repr", "")),
        details=dict(raw.get("details") or {}),
        request_id=message.get("request_id"),
        retryable=bool(raw.get("retryable", False)),
    )
    return Result(
        status=status,
        error=info,
        request_id=message.get("request_id"),
        instance=instance,
        queue_ms=int(message.get("queue_ms", 0)),
        exec_ms=int(message.get("exec_ms", 0)),
        transfer_ms=int(message.get("transfer_ms", 0)),
        duration_ms=int(message.get("duration_ms", 0)),
        executed=bool(message.get("executed", False)),
        retryable=info.retryable,
    )


def _session_from_registry(entry: dict[str, Any]) -> SessionInfo:
    code = normalize_code(str(entry.get("instance_id") or entry.get("code") or ""))
    return SessionInfo(
        code=code,
        label=str(entry.get("label", "")),
        pid=_int_or_none(entry.get("pid")),
        workdir=str(entry.get("workdir", "")),
        hostname=str(entry.get("hostname", "")),
        agent_alive=bool(entry.get("agent_alive", True)),
        ciw_alive=bool(entry.get("ciw_alive", True)),
        last_seen=entry.get("start_time"),
        agent_version=str(entry.get("agent_version", "")),
    )


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _alive(entry: dict[str, Any]) -> bool:
    pid = _int_or_none(entry.get("pid"))
    ciw_pid = _int_or_none(entry.get("ciw_pid"))
    if pid is None or ciw_pid is None:
        return False
    if os.name == "nt":
        import ctypes

        for candidate in (pid, ciw_pid):
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, 0, candidate)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
        os.kill(ciw_pid, 0)
    except OSError:
        return False
    return True


def local_path(value: str | os.PathLike[str]) -> Path:
    return Path(value)


def _version() -> str:
    from . import __version__

    return __version__


RemoteRef = SkillObject


__all__ = [
    "BusyStatus",
    "Client",
    "DPL",
    "ErrorInfo",
    "Instance",
    "NamespaceCollection",
    "RemoteRef",
    "Result",
    "SessionInfo",
    "SkillConnectError",
    "SkillError",
    "SkillNamespace",
    "SkillObject",
    "SkillPlist",
    "SkillTable",
    "Symbol",
    "list2dpl",
    "wrap_code",
]
