"""本机 Client：直接访问本机 runtime 中的 Agent。"""

import os

from .client import Client


class LocalClient(Client):
    """一个 LocalClient 可以同时绑定多个本地 Instance。"""

    allow_multiple_instances = True

    def __init__(
        self,
        *,
        runtime: str | os.PathLike[str] | None = None,
        inline: int | None = None,
        chunk: int | None = None,
        instance_concurrency: bool = False,
    ) -> None:
        super().__init__(
            _local=True,
            runtime=runtime,
            inline=inline,
            chunk=chunk,
            instance_concurrency=instance_concurrency,
        )
