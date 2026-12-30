"""Server-side installer and launcher package."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .cli import build_parser, install, load_line, main, status

__all__ = [
    "build_parser",
    "install",
    "load_line",
    "main",
    "status",
]


_LAZY_EXPORTS = {
    "build_parser": ".cli",
    "install": ".cli",
    "load_line": ".cli",
    "main": ".cli",
    "status": ".cli",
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
