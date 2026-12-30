"""Wire-level value wrappers shared by the client and converters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .._internal.interfaces import InstanceLike


class Symbol(str):
    """A SKILL symbol.

    ``Symbol("foo")`` and ``"foo"`` are different keys and different values.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return f"Symbol({str(self)!r})"


class BoundSymbol(Symbol):
    """A server-returned symbol bound to an instance, so it can be called."""

    __slots__ = ("_instance",)

    _instance: InstanceLike

    def __new__(cls, value: Any, instance: InstanceLike) -> BoundSymbol:
        symbol = super().__new__(cls, str(value))
        symbol._instance = instance
        return symbol

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._instance._op(
            "funcall",
            value=Symbol(str(self)),
            args=args,
            kwargs=kwargs,
        )


def key_identity(value: Any) -> tuple[type, Any]:
    # BoundSymbol 与 Symbol 当作同一种 table key；普通字符串仍是不同类型。
    if isinstance(value, Symbol):
        return (Symbol, str(value))
    return (type(value), value)


@dataclass(frozen=True)
class Opaque:
    """A SKILL value that has no direct Python representation."""

    repr: str
    skill_class: str | None = None


@dataclass(frozen=True)
class WireRef:
    """A ``$ref`` envelope before it is bound to an instance."""

    ref_id: str
    kind: str = "other"
    skill_class: str | None = None
    repr: str = ""
    repr_live: bool = True


@dataclass(frozen=True)
class XferRef:
    """A ``$xfer`` placeholder that must be fetched from the server."""

    xfer_id: str
    kind: str = "list"
    total: int | None = None
