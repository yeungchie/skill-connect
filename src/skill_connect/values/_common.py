"""Shared helpers for live SKILL value views."""

from __future__ import annotations

import contextlib
import math
import re
import weakref
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from .._internal import jsoncodec
from .._internal.interfaces import InstanceLike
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


def _skill_string(value: str) -> str:
    """Quote a Python string as a SKILL string literal."""

    out = ['"']
    for char in value:
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


_SKILL_SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_?!*]*$")
_SKILL_NAMESPACE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _skill_symbol_expr(name: str) -> str:
    if _SKILL_SYMBOL_RE.fullmatch(name):
        return f"'{name}"
    return f"stringToSymbol({_skill_string(name)})"


def _qualified_symbol_expr(namespace: str, name: str) -> str:
    """Return a SKILL expression denoting a symbol in a namespace."""

    namespace = str(namespace) or DEFAULT_NAMESPACE
    if namespace == DEFAULT_NAMESPACE:
        return _skill_symbol_expr(name)
    if _SKILL_NAMESPACE_RE.fullmatch(namespace) and _SKILL_SYMBOL_RE.fullmatch(name):
        return f"'{namespace}:::{name}"
    return f"findSymbol({_skill_string(name)} ?namespace {_skill_string(namespace)})"


def _qualified_variable_expr(namespace: str, name: str) -> str:
    """Return a SKILL expression resolving a variable in a namespace."""

    namespace = str(namespace) or DEFAULT_NAMESPACE
    if _SKILL_NAMESPACE_RE.fullmatch(namespace) and _SKILL_SYMBOL_RE.fullmatch(name):
        return f"{namespace}:::{name}"
    return f"symeval(findSymbol({_skill_string(name)} ?namespace {_skill_string(namespace)}))"


def _skill_scalar_expr(value: Any) -> str | None:
    """Return a SKILL literal expression for supported scalar values."""

    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "t" if value else "nil"
    if isinstance(value, Symbol):
        return _skill_symbol_expr(str(value))
    if isinstance(value, str):
        return _skill_string(str(value))
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, float):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("skill_expr() cannot encode a non-finite float")
        return repr(number)
    return None


def _skill_value_expr(value: Any) -> str:
    """Return a SKILL expression for any value supported by ``to_wire``."""

    if isinstance(value, (list, tuple)):
        return _skill_list_expr(value)
    if isinstance(value, dict):
        return _skill_table_expr(value.items())
    hook = getattr(value, "__skill_expr__", None)
    if callable(hook):
        return str(hook())
    scalar = _skill_scalar_expr(value)
    if scalar is not None:
        return scalar
    raise TypeError(
        f"cannot convert {type(value).__name__} to a SKILL expression: "
        "expected a SKILL-convertible scalar, list/tuple, dict, or "
        "an object with __skill_expr__()"
    )


def _skill_list_expr(values: Any) -> str:
    items = " ".join(_skill_value_expr(value) for value in values)
    return f"list({items})"


def _skill_table_expr(entries: Any) -> str:
    pairs = " ".join(
        f"list({_skill_value_expr(key)} {_skill_value_expr(value)})" for key, value in entries
    )
    return f"ycSkillConnect::FormTable(list({pairs}))"


def _ref_skill_expr(ref_id: str) -> str:
    return f"ycSkillConnect::RefValue({_skill_string(ref_id)})"


def _location_skill_expr(location_wire: dict[str, Any]) -> str:
    payload = jsoncodec.dumps(location_wire, ensure_ascii=False, separators=(",", ":"))
    return f"ycSkillConnect::LocValue({_skill_string(payload)})"
