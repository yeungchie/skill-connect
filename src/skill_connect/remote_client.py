"""远程 Client：通过一条 SSH/Bridge 访问服务端实例。"""

from collections.abc import Sequence
from typing import Any

from .client import Client


class RemoteClient(Client):
    """一个 RemoteClient 同时最多绑定一个活跃 Instance。"""

    allow_multiple_instances = False

    def __init__(
        self,
        *,
        alias: str | None = None,
        hostname: str | None = None,
        user: str | None = None,
        password: str | None = None,
        key: str | None = None,
        port: int | None = None,
        ssh_options: Sequence[str] | None = None,
        remote_command: str | None = None,
        inline: int | None = None,
        chunk: int | None = None,
        instance_concurrency: bool = False,
        _transport: Any | None = None,
    ) -> None:
        super().__init__(
            _alias=alias,
            _hostname=hostname,
            user=user,
            password=password,
            key=key,
            port=port,
            ssh_options=ssh_options,
            remote_command=remote_command,
            inline=inline,
            chunk=chunk,
            instance_concurrency=instance_concurrency,
            _local=False,
            _transport=_transport,
        )
