"""本机 Client：直接访问本机 runtime 中的 Agent。"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from .client import Client
from .errors import SkillConnectError

if TYPE_CHECKING:
    from .instance import Instance

_CURRENT_CODE_ENV = "SKILL_CONNECT_CURRENT_CODE"
_CURRENT_LABEL_ENV = "SKILL_CONNECT_CURRENT_LABEL"


class LocalClient(Client):
    """一个 LocalClient 可以同时绑定多个本地 Instance。"""

    allow_multiple_instances = True

    def __init__(
        self,
        *,
        runtime: str | os.PathLike[str] | None = None,
        inline: int | None = None,
        chunk: int | None = None,
    ) -> None:
        super().__init__(
            _local=True,
            runtime=runtime,
            inline=inline,
            chunk=chunk,
        )

    def current(
        self,
        *,
        lazy_init: bool = False,
        timeout: float | None = None,
    ) -> Instance:
        """在 RunPython/RunPythonCode 中返回当前 CIW 对应的 Instance。"""

        code = os.environ.get(_CURRENT_CODE_ENV, "")
        label = os.environ.get(_CURRENT_LABEL_ENV, "")
        if not code and not label:
            raise SkillConnectError(
                "current() is only available inside ycSkillConnect::RunPython "
                "or ycSkillConnect::RunPythonCode with an active agent"
            )
        if code:
            return self.instance(code, lazy_init=lazy_init, timeout=timeout)
        return self.instance(label=label, lazy_init=lazy_init, timeout=timeout)
