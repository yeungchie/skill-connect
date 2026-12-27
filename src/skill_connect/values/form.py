"""Unevaluated SKILL forms used by macro and syntax-form calls."""

from __future__ import annotations

import re
from typing import Any

from ._common import DEFAULT_NAMESPACE, _skill_value_expr
from .wire import Symbol

_FORM_SYMBOL_RE = re.compile(r"^[A-Za-z_?*+\-/<>=~][A-Za-z0-9_?!*+\-/<>=~.:]*$")
_FORM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_?!*]*$")
_FORM_NAMESPACE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PRIMARY_ATOM_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_?!*]*|"
    r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|"
    r'"(?:[^"\\]|\\.)*"|'
    r"'[A-Za-z_][A-Za-z0-9_?!*]*)$"
)

_PREC_PRIMARY = 100
_PREC_POWER = 60
_PREC_UNARY = 55
_PREC_MUL = 50
_PREC_ADD = 40
_PREC_COMPARE = 30


class SkillForm:
    """An unevaluated SKILL form or expression.

    Forms are primarily produced by :meth:`FunctionCall.form`; ``SkillForm``
    directly wraps raw SKILL source for syntax that has no builder helper.
    Multiple source arguments are grouped with ``{...}`` and evaluate in order,
    returning the last value.
    """

    __slots__ = ("_source", "_precedence")

    def __init__(self, *sources: str) -> None:
        if not sources:
            raise TypeError("SkillForm requires at least one source")
        parts: list[str] = []
        for source in sources:
            if not isinstance(source, str):
                raise TypeError("SkillForm source must be a string")
            text = source.strip()
            if not text:
                raise ValueError("SkillForm source cannot be empty")
            parts.append(text)
        if len(parts) == 1:
            source_text = parts[0]
            precedence = _PREC_PRIMARY if _PRIMARY_ATOM_RE.fullmatch(source_text) else None
        else:
            source_text = "{" + " ".join(parts) + "}"
            precedence = _PREC_PRIMARY
        object.__setattr__(self, "_source", source_text)
        object.__setattr__(self, "_precedence", precedence)

    @classmethod
    def _composed(cls, source: str, precedence: int) -> SkillForm:
        form = cls(source)
        object.__setattr__(form, "_precedence", precedence)
        return form

    @property
    def source(self) -> str:
        return self._source

    def __skill_expr__(self) -> str:
        return self._source

    def __str__(self) -> str:
        return self._source

    def __repr__(self) -> str:
        return f"SkillForm({self._source!r})"

    def __bool__(self) -> bool:
        raise TypeError(
            "SkillForm is an unevaluated SKILL expression and has no Python truth value"
        )

    def __lt__(self, other: Any) -> SkillForm:
        return _binary(self, "<", other, _PREC_COMPARE)

    def __le__(self, other: Any) -> SkillForm:
        return _binary(self, "<=", other, _PREC_COMPARE)

    def __gt__(self, other: Any) -> SkillForm:
        return _binary(self, ">", other, _PREC_COMPARE)

    def __ge__(self, other: Any) -> SkillForm:
        return _binary(self, ">=", other, _PREC_COMPARE)

    def __add__(self, other: Any) -> SkillForm:
        return _binary(self, "+", other, _PREC_ADD)

    def __radd__(self, other: Any) -> SkillForm:
        return _binary(other, "+", self, _PREC_ADD)

    def __sub__(self, other: Any) -> SkillForm:
        return _binary(self, "-", other, _PREC_ADD)

    def __rsub__(self, other: Any) -> SkillForm:
        return _binary(other, "-", self, _PREC_ADD)

    def __mul__(self, other: Any) -> SkillForm:
        return _binary(self, "*", other, _PREC_MUL)

    def __rmul__(self, other: Any) -> SkillForm:
        return _binary(other, "*", self, _PREC_MUL)

    def __truediv__(self, other: Any) -> SkillForm:
        return _binary(self, "/", other, _PREC_MUL)

    def __rtruediv__(self, other: Any) -> SkillForm:
        return _binary(other, "/", self, _PREC_MUL)

    def __pow__(self, other: Any, modulo: Any = None) -> Any:
        if modulo is not None:
            return NotImplemented
        return _binary(self, "**", other, _PREC_POWER)

    def __rpow__(self, other: Any, modulo: Any = None) -> Any:
        if modulo is not None:
            return NotImplemented
        return _binary(other, "**", self, _PREC_POWER)

    def __neg__(self) -> SkillForm:
        return _unary("-", self)


def _operand_source(value: Any) -> tuple[str, int | None]:
    if isinstance(value, SkillForm):
        return value.source, value._precedence
    return _form_source(value), _PREC_PRIMARY


def _binary_operand(
    value: Any,
    parent_precedence: int,
    *,
    right: bool,
) -> str:
    text, precedence = _operand_source(value)
    if precedence == _PREC_PRIMARY:
        return text
    if precedence is None or parent_precedence == _PREC_POWER:
        return f"({text})"
    if precedence < parent_precedence:
        return f"({text})"
    if precedence == parent_precedence and (right or parent_precedence == _PREC_COMPARE):
        return f"({text})"
    return text


def _binary(left: Any, operator: str, right: Any, precedence: int) -> SkillForm:
    left_text = _binary_operand(left, precedence, right=False)
    right_text = _binary_operand(right, precedence, right=True)
    return SkillForm._composed(f"{left_text} {operator} {right_text}", precedence)


def _unary(operator: str, value: Any) -> SkillForm:
    text, precedence = _operand_source(value)
    if precedence != _PREC_PRIMARY:
        text = f"({text})"
    return SkillForm._composed(f"{operator}{text}", _PREC_UNARY)


def _form_symbol(value: Symbol) -> str:
    text = str(value)
    if not _FORM_SYMBOL_RE.fullmatch(text):
        raise ValueError(
            f"Symbol({text!r}) is not a valid bare SKILL form symbol; "
            "use SkillForm(...) for arbitrary raw syntax"
        )
    return text


def _form_source(value: Any) -> str:
    if isinstance(value, SkillForm):
        return value.source
    if isinstance(value, Symbol):
        return _form_symbol(value)
    return _skill_value_expr(value)


def build_call_form(
    namespace: str,
    name: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> SkillForm:
    """Build an unevaluated ``name(arg ...)`` SKILL form."""

    namespace = str(namespace) or DEFAULT_NAMESPACE
    if not _FORM_NAME_RE.fullmatch(str(name)):
        raise ValueError(f"invalid SKILL function name for a form: {name!r}")
    if namespace == DEFAULT_NAMESPACE:
        target = str(name)
    else:
        if not _FORM_NAMESPACE_RE.fullmatch(namespace):
            raise ValueError(f"invalid SKILL namespace for a form: {namespace!r}")
        target = f"{namespace}:::{name}"

    parts = [_form_source(value) for value in args]
    for key, value in kwargs.items():
        keyword = key if key.startswith("?") else "?" + key
        if not _FORM_SYMBOL_RE.fullmatch(keyword):
            raise ValueError(f"invalid SKILL keyword name for a form: {key!r}")
        parts.append(keyword)
        parts.append(_form_source(value))
    return SkillForm._composed(f"{target}({' '.join(parts)})", _PREC_PRIMARY)
