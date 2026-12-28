"""Unevaluated SKILL forms used by macro and syntax-form calls."""

from __future__ import annotations

import re
from typing import Any, Iterator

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
_CALL_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_?!*]*(?:(?:::|->)[A-Za-z_][A-Za-z0-9_?!*]*)*$")

_PREC_PRIMARY = 100
_PREC_POWER = 60
_PREC_UNARY = 55
_PREC_MUL = 50
_PREC_ADD = 40
_PREC_SHIFT = 35
_PREC_COMPARE = 30
_PREC_BIT_AND = 26
_PREC_BIT_XOR = 25
_PREC_BIT_OR = 24


class SkillForm:
    """An unevaluated SKILL form or expression.

    Forms are primarily produced by :meth:`FunctionCall.form`; ``SkillForm``
    directly wraps raw SKILL source for syntax that has no builder helper.
    Multiple source arguments, or a single source containing multiple
    statements, are grouped with ``{...}`` and evaluate in order, returning
    the last value.

    Member access builds ``ycSkillConnect::FormGetAttr(value 'name)`` or
    ``ycSkillConnect::FormGetItem(value key)`` calls; the server resolves
    attribute/item access at runtime. Calling a form builds ``funcall(...)``.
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
            if _is_primary_source(source_text) or _is_balanced_group(
                source_text,
                "{",
                "}",
            ):
                precedence = _PREC_PRIMARY
            elif _is_balanced_group(source_text, "(", ")"):
                precedence = None
            else:
                source_text = _wrap_braced((source_text,))
                precedence = _PREC_PRIMARY
        else:
            source_text = _wrap_braced(parts)
            precedence = _PREC_PRIMARY
        object.__setattr__(self, "_source", source_text)
        object.__setattr__(self, "_precedence", precedence)

    @classmethod
    def _composed(
        cls,
        source: str,
        precedence: int,
    ) -> SkillForm:
        form = object.__new__(cls)
        object.__setattr__(form, "_source", source)
        object.__setattr__(form, "_precedence", precedence)
        return form

    def __skill_expr__(self) -> str:
        return self._source

    def __str__(self) -> str:
        return self._source

    def __repr__(self) -> str:
        return f"SkillForm({self._source!r})"

    def __getattr__(self, name: str) -> SkillForm:
        if name.startswith("_"):
            raise AttributeError(name)
        if not _FORM_SYMBOL_RE.fullmatch(name):
            raise AttributeError(f"{name!r} is not a valid SKILL member name")
        return _form_get_attr(self, Symbol(name))

    def __getitem__(self, key: Any) -> SkillForm:
        if isinstance(key, slice):
            return _form_get_slice(self, key)
        return _form_get_item(self, key)

    def __iter__(self) -> Iterator[Any]:
        raise TypeError("SkillForm is an unevaluated SKILL expression and is not iterable")

    def __call__(self, *args: Any, **kwargs: Any) -> SkillForm:
        parts = [_call_argument(arg) for arg in args]
        for key, value in kwargs.items():
            keyword = key if key.startswith("?") else "?" + key
            if not _FORM_SYMBOL_RE.fullmatch(keyword):
                raise ValueError(f"invalid SKILL keyword name: {key!r}")
            parts.append(keyword)
            parts.append(_call_argument(value))
        suffix = f" {' '.join(parts)}" if parts else ""
        return SkillForm._composed(
            f"funcall({_access_base(self)}{suffix})",
            _PREC_PRIMARY,
        )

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

    def __eq__(self, other: Any) -> SkillForm:
        return _binary(self, "==", other, _PREC_COMPARE)

    def __ne__(self, other: Any) -> SkillForm:
        return _binary(self, "!=", other, _PREC_COMPARE)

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

    def __mod__(self, other: Any) -> SkillForm:
        return _binary_call("FormModulo", self, other)

    def __rmod__(self, other: Any) -> SkillForm:
        return _binary_call("FormModulo", other, self)

    def __floordiv__(self, other: Any) -> SkillForm:
        return _binary_call("FormFloorDiv", self, other)

    def __rfloordiv__(self, other: Any) -> SkillForm:
        return _binary_call("FormFloorDiv", other, self)

    def __lshift__(self, other: Any) -> SkillForm:
        return _binary(self, "<<", other, _PREC_SHIFT)

    def __rlshift__(self, other: Any) -> SkillForm:
        return _binary(other, "<<", self, _PREC_SHIFT)

    def __rshift__(self, other: Any) -> SkillForm:
        return _binary(self, ">>", other, _PREC_SHIFT)

    def __rrshift__(self, other: Any) -> SkillForm:
        return _binary(other, ">>", self, _PREC_SHIFT)

    def __and__(self, other: Any) -> SkillForm:
        return _binary(self, "&", other, _PREC_BIT_AND)

    def __rand__(self, other: Any) -> SkillForm:
        return _binary(other, "&", self, _PREC_BIT_AND)

    def __xor__(self, other: Any) -> SkillForm:
        return _binary(self, "^", other, _PREC_BIT_XOR)

    def __rxor__(self, other: Any) -> SkillForm:
        return _binary(other, "^", self, _PREC_BIT_XOR)

    def __or__(self, other: Any) -> SkillForm:
        return _binary(self, "|", other, _PREC_BIT_OR)

    def __ror__(self, other: Any) -> SkillForm:
        return _binary(other, "|", self, _PREC_BIT_OR)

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

    def __pos__(self) -> SkillForm:
        return SkillForm._composed(
            f"ycSkillConnect::FormUnaryPlus({_access_base(self)})",
            _PREC_PRIMARY,
        )

    def __abs__(self) -> SkillForm:
        return SkillForm._composed(
            f"abs({_access_base(self)})",
            _PREC_PRIMARY,
        )

    def __floor__(self) -> SkillForm:
        return SkillForm._composed(
            f"floor({_access_base(self)})",
            _PREC_PRIMARY,
        )

    def __ceil__(self) -> SkillForm:
        return SkillForm._composed(
            f"ceiling({_access_base(self)})",
            _PREC_PRIMARY,
        )

    def __invert__(self) -> SkillForm:
        return _unary("~", self)


def _access_base(form: SkillForm) -> str:
    text = form.__skill_expr__()
    if form._precedence == _PREC_PRIMARY:
        return text
    return f"({text})"


def _is_primary_source(text: str) -> bool:
    if _PRIMARY_ATOM_RE.fullmatch(text):
        return True
    paren = text.find("(")
    if paren <= 0 or not _CALL_PREFIX_RE.fullmatch(text[:paren].rstrip()):
        return False
    return _is_balanced_call_tail(text, paren)


def _is_balanced_call_tail(text: str, start: int) -> bool:
    masked = _masked_source(text)[0]
    depth = 0
    for index in range(start, len(masked)):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index == len(masked) - 1
            if depth < 0:
                return False
    return False


def _is_balanced_group(text: str, opener: str, closer: str) -> bool:
    if not text.startswith(opener):
        return False
    masked = _masked_source(text)[0]
    depth = 0
    for index, char in enumerate(masked):
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index == len(masked) - 1
            if depth < 0:
                return False
    return False


def _wrap_braced(parts: tuple[str, ...]) -> str:
    has_comment = False
    ends_in_comment = False
    for part in parts:
        if ";" not in part and "/*" not in part:
            ends_in_comment = False
            continue
        _, part_has_comment, ends_in_comment = _masked_source(part)
        has_comment = has_comment or part_has_comment
    joiner = "\n" if has_comment else " "
    text = joiner.join(parts)
    if ends_in_comment:
        text += "\n"
    return "{" + text + "}"


def _masked_source(text: str) -> tuple[str, bool, bool]:
    out: list[str] = []
    has_line_comment = False
    in_line_comment = False
    in_block_comment = False
    in_string = False
    escaped = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
                out.append(char)
            else:
                out.append(" ")
            index += 1
            continue
        if in_block_comment:
            if char == "*" and index + 1 < length and text[index + 1] == "/":
                out.extend((" ", " "))
                index += 2
                in_block_comment = False
            else:
                out.append("\n" if char == "\n" else " ")
                index += 1
            continue
        if in_string:
            if escaped:
                escaped = False
                out.append(" ")
            elif char == "\\":
                escaped = True
                out.append(" ")
            elif char == '"':
                in_string = False
                out.append(" ")
            else:
                out.append("\n" if char == "\n" else " ")
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(" ")
        elif char == ";":
            has_line_comment = True
            in_line_comment = True
            out.append(" ")
        elif char == "/" and index + 1 < length and text[index + 1] == "*":
            in_block_comment = True
            out.extend((" ", " "))
            index += 2
            continue
        else:
            out.append(char)
        index += 1
    return "".join(out), has_line_comment, in_line_comment


def _form_get_attr(form: SkillForm, name: Any) -> SkillForm:
    return SkillForm._composed(
        f"ycSkillConnect::FormGetAttr({_access_base(form)} {_call_argument(name)})",
        _PREC_PRIMARY,
    )


def _form_get_item(form: SkillForm, key: Any) -> SkillForm:
    return SkillForm._composed(
        f"ycSkillConnect::FormGetItem({_access_base(form)} {_call_argument(key)})",
        _PREC_PRIMARY,
    )


def _form_get_slice(form: SkillForm, key: slice) -> SkillForm:
    parts = []
    for part in (key.start, key.stop, key.step):
        parts.append("nil" if part is None else _call_argument(part))
    return SkillForm._composed(
        f"ycSkillConnect::FormGetSlice({_access_base(form)} {' '.join(parts)})",
        _PREC_PRIMARY,
    )


def _call_argument(value: Any) -> str:
    if isinstance(value, SkillForm):
        return _access_base(value)
    return _skill_value_expr(value)


def _call_operand(value: Any) -> str:
    if isinstance(value, SkillForm):
        return _access_base(value)
    return _form_source(value)


def _binary_call(name: str, left: Any, right: Any) -> SkillForm:
    return SkillForm._composed(
        f"ycSkillConnect::{name}({_call_operand(left)} {_call_operand(right)})",
        _PREC_PRIMARY,
    )


def _operand_source(value: Any) -> tuple[str, int | None]:
    if isinstance(value, SkillForm):
        return value.__skill_expr__(), value._precedence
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
        return value.__skill_expr__()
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
