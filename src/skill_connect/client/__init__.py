"""Client-side public types."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Client
    from .diagnostics import Diagnosis, Screenshot, WindowInfo
    from .instance import Instance
    from .job import Job, JobStatus
    from .local import LocalClient
    from .remote import RemoteClient
    from .result import BusyStatus, ErrorInfo, Result, SessionInfo
    from .x11 import X11Session

__all__ = [
    "Client",
    "Diagnosis",
    "LocalClient",
    "RemoteClient",
    "Instance",
    "Job",
    "JobStatus",
    "Result",
    "BusyStatus",
    "ErrorInfo",
    "SessionInfo",
    "Screenshot",
    "WindowInfo",
    "X11Session",
]


_LAZY_EXPORTS = {
    "Client": ".core",
    "Diagnosis": ".diagnostics",
    "LocalClient": ".local",
    "RemoteClient": ".remote",
    "Instance": ".instance",
    "Job": ".job",
    "JobStatus": ".job",
    "Result": ".result",
    "BusyStatus": ".result",
    "ErrorInfo": ".result",
    "SessionInfo": ".result",
    "Screenshot": ".diagnostics",
    "WindowInfo": ".diagnostics",
    "X11Session": ".x11",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
