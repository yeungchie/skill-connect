"""Read-only value views returned by the protocol."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ._interfaces import InstanceLike
from .errors import TableKeyNotConvertible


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

    def __new__(cls, value: Any, instance: InstanceLike) -> "BoundSymbol":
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


class SkillTable:
    """A live SKILL table mapping, or a local literal for Python→SKILL.

    Tables returned by the server hold a ``$ref`` and read/write through table
    operations. ``SkillTable([(key, value), ...])`` creates a local literal that
    is converted into a new SKILL table when passed back. The ``instance`` and
    ``ref_id`` keywords are used by the protocol layer to bind a live table;
    user code should only pass ``entries``.

    Keys are matched by exact Python type and value on local tables: ``1``,
    ``1.0``, ``True``, ``Symbol("1")`` and ``"1"`` do not collide.
    Attribute access uses a symbol key (``table.a`` is ``table[Symbol("a")]``);
    string keys are reached with ``table["a"]``.
    """

    __slots__ = ("_entries", "_instance", "_ref_id")

    def __init__(
        self,
        entries: list[tuple[Any, Any]] | None = None,
        *,
        instance: InstanceLike | None = None,
        ref_id: str | None = None,
    ) -> None:
        self._entries = [] if entries is None else list(entries)
        self._instance = instance
        self._ref_id = ref_id

    @property
    def _reference(self) -> str | None:
        return self._ref_id

    @property
    def _live(self) -> bool:
        return self._ref_id is not None

    def _live_op(self, op: str, args: tuple[Any, ...] = ()) -> Any:
        assert self._ref_id is not None
        assert self._instance is not None
        return self._instance._op(op, ref=self._ref_id, args=args)

    def _lookup(self, key: Any) -> tuple[bool, Any]:
        if self._ref_id is not None:
            found = self._live_op("table_get", (key,))
            if not isinstance(found, list) or len(found) != 2:
                return False, []
            return bool(found[0]), found[1]
        identity = key_identity(key)
        for candidate, value in self._entries:
            if key_identity(candidate) == identity:
                return True, value
        return False, []

    def __getitem__(self, key: Any) -> Any:
        return self._lookup(key)[1]

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[Symbol(name)]

    def __setitem__(self, key: Any, value: Any) -> None:
        if self._ref_id is not None:
            self._live_op("table_set", (key, value))
            return
        identity = key_identity(key)
        for index, (candidate, _) in enumerate(self._entries):
            if key_identity(candidate) == identity:
                self._entries[index] = (candidate, value)
                return
        self._entries.append((key, value))

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self[Symbol(name)] = value

    def __delitem__(self, key: Any) -> None:
        if self._ref_id is not None:
            if not self._live_op("table_has", (key,)):
                raise KeyError(key)
            self._live_op("table_del", (key,))
            return
        identity = key_identity(key)
        for index, (candidate, _) in enumerate(self._entries):
            if key_identity(candidate) == identity:
                del self._entries[index]
                return
        raise KeyError(key)

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
            return
        del self[Symbol(name)]

    def __iter__(self) -> Iterator[Any]:
        if self._ref_id is not None:
            return iter(self._keys())
        return (key for key, _ in self._entries)

    def __len__(self) -> int:
        if self._ref_id is not None:
            return int(self._live_op("table_len"))
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        if self._ref_id is not None:
            return bool(self._live_op("table_has", (key,)))
        identity = key_identity(key)
        return any(key_identity(candidate) == identity for candidate, _ in self._entries)

    def _get(self, key: Any, default: Any = None) -> Any:
        found, value = self._lookup(key)
        return value if found else default

    def _keys(self) -> list[Any]:
        if self._ref_id is not None:
            return list(self._live_op("table_keys") or [])
        return [key for key, _ in self._entries]

    def _values(self) -> list[Any]:
        return [value for _, value in self._items()]

    def _items(self) -> list[tuple[Any, Any]]:
        if self._ref_id is not None:
            raw = self._live_op("table_items") or []
            return [(item[0], item[1]) for item in raw if isinstance(item, list) and len(item) == 2]
        return list(self._entries)

    def _to_entries(self) -> list[tuple[Any, Any]]:
        return self._items()

    def _to_dict(self) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        for key, value in self._items():
            try:
                hash(key)
            except TypeError as exc:
                raise TableKeyNotConvertible(f"unhashable table key: {key!r}") from exc
            if key in result:
                raise TableKeyNotConvertible(f"table keys collide in a dict: {key!r}")
            result[key] = value
        return result

    def _refresh(self) -> "SkillTable":
        return self

    def _release(self) -> None:
        if self._ref_id is not None:
            assert self._instance is not None
            self._instance._release(self._ref_id)

    def __repr__(self) -> str:
        if self._ref_id is not None:
            return "SkillTable(live)"
        return f"SkillTable({len(self._entries)} entries)"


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
