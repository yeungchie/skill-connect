"""Python client for Cadence Virtuoso SKILL."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from .protocol import PROTOCOL_VERSION

if TYPE_CHECKING:
    from .client import Client
    from .diagnostics import Diagnosis, Screenshot, WindowInfo
    from .instance import Instance
    from .job import Job, JobStatus
    from .local_client import LocalClient
    from .remote_client import RemoteClient
    from .result import Result
    from .values import (
        DPL,
        NamespaceCollection,
        RemoteRef,
        SkillList,
        SkillListIter,
        SkillNamespace,
        SkillObject,
        SkillPlist,
        SkillTable,
        Symbol,
        skill_expr,
    )
    from .x11 import X11Session

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "PROTOCOL_VERSION",
    "Client",
    "Diagnosis",
    "LocalClient",
    "RemoteClient",
    "DPL",
    "Instance",
    "Job",
    "JobStatus",
    "NamespaceCollection",
    "RemoteRef",
    "Result",
    "Screenshot",
    "SkillNamespace",
    "SkillList",
    "SkillListIter",
    "SkillObject",
    "SkillPlist",
    "SkillTable",
    "Symbol",
    "skill_expr",
    "WindowInfo",
    "X11Session",
]


_LAZY_EXPORTS = {
    "Client": ".client",
    "Diagnosis": ".diagnostics",
    "LocalClient": ".local_client",
    "RemoteClient": ".remote_client",
    "Instance": ".instance",
    "Job": ".job",
    "JobStatus": ".job",
    "Result": ".result",
    "Screenshot": ".diagnostics",
    "DPL": ".values",
    "NamespaceCollection": ".values",
    "RemoteRef": ".values",
    "SkillNamespace": ".values",
    "SkillList": ".values",
    "SkillListIter": ".values",
    "SkillObject": ".values",
    "SkillPlist": ".values",
    "SkillTable": ".values",
    "Symbol": ".values",
    "skill_expr": ".values",
    "WindowInfo": ".diagnostics",
    "X11Session": ".x11",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    # 命中后写回模块字典：后续访问不再经过 __getattr__，也让交互补全能看到它。
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    # 惰性导出的名字还没进 globals()，靠 __all__ 补进 dir() 供 REPL 补全使用。
    return sorted(set(globals()) | set(__all__))
