"""TOML 读取后端：Python 3.11+ 使用标准库，3.8–3.10 回退到 tomli。"""

from __future__ import annotations

import importlib
import sys
from typing import Any, BinaryIO

if sys.version_info >= (3, 11):
    _toml: Any = importlib.import_module("tomllib")
else:
    try:
        _toml = importlib.import_module("tomli")
    except ModuleNotFoundError as exc:
        if exc.name != "tomli":
            raise
        raise ModuleNotFoundError(
            "skill-connect on Python 3.8-3.10 requires 'tomli'; "
            f"install it with: {sys.executable} -m pip install tomli",
            name="tomli",
        ) from None

TOMLDecodeError = _toml.TOMLDecodeError


def load(handle: BinaryIO) -> dict[str, Any]:
    return _toml.load(handle)


def loads(text: str) -> dict[str, Any]:
    return _toml.loads(text)
