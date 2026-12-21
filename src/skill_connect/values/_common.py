"""Shared helpers for live SKILL value views."""

from __future__ import annotations

import contextlib
import weakref
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from .._interfaces import InstanceLike
from .wire import Symbol


def _finalize_release(owner: Any, instance: Any, ref_id: str) -> weakref.finalize | None:
    """为活引用注册释放回调；不支持弱引用的测试替身跳过。"""

    try:
        instance_ref = weakref.ref(instance)
    except TypeError:
        return None
    return weakref.finalize(owner, _release_ref, instance_ref, ref_id)


def _release_ref(instance_ref: weakref.ReferenceType[Any], ref_id: str) -> None:
    instance = instance_ref()
    if instance is None:
        return
    with contextlib.suppress(Exception):
        instance._release(ref_id)


MISSING = object()
DEFAULT_NAMESPACE = "IL"


def _instance_guard(instance: InstanceLike) -> AbstractContextManager[Any]:
    """Instance 有锁时使用它；测试替身没有锁时退化为空上下文。"""

    lock = getattr(instance, "_lock", None)
    return lock if lock is not None else nullcontext()


def _name(value: Any) -> str:
    if isinstance(value, str):
        return str(value)
    raise TypeError("name must be a string or Symbol")


def _as_symbol(value: Any) -> Symbol:
    return value if isinstance(value, Symbol) else Symbol(str(value))


def _bound_name(value: Any) -> str:
    """Return a name for a namespace-bound accessor; reject qualified names."""

    text = _name(value)
    if "::" in text:
        raise ValueError(
            f"qualified name {text!r} is not allowed; "
            "select the namespace via inst.namespace.<name> or inst.namespace[name]"
        )
    return text
