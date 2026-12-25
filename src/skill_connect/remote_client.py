"""远程 Client：通过一条 SSH/Bridge 访问服务端实例。"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from typing import Any

from . import protocol
from .client import Client
from .errors import TransportError, WireError


class RemoteClient(Client):
    """一个 RemoteClient 同时最多绑定一个活跃 Instance。"""

    allow_multiple_instances = False

    def __init__(
        self,
        *,
        host: str | None = None,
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
        _transport: Any | None = None,
    ) -> None:
        super().__init__(
            _host=host,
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
            _local=False,
            _transport=_transport,
        )

    def _detach_instance(self, instance: Any) -> None:
        """通知 Bridge 丢弃该实例的 AgentLink，不关闭整条 SSH。"""

        transport = self._existing_connection()
        if transport is None or self._closed:
            return
        frame = {
            "type": protocol.DETACH,
            "instance": instance.display,
        }
        # 与其它请求一致走 trace，便于客户端侧观察 DETACH 是否发出。
        self._trace(frame)
        # 连接已断时 DETACH 无法送达，服务端会随会话结束统一回收；
        # close() 不应因此抛异常或中断后续清理。
        with contextlib.suppress(TransportError, WireError):
            transport.send(frame)
