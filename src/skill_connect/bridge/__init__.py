"""Server-side Bridge package."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import AgentLink, Bridge, main, process_alive, process_start_ticks

__all__ = [
    "AgentLink",
    "Bridge",
    "main",
    "process_alive",
    "process_start_ticks",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    module = importlib.import_module(".core", __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
