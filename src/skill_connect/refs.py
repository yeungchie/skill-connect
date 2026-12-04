"""Read-only value views returned by the protocol."""

import contextlib
import weakref
from collections.abc import Iterator, MutableSequence, Sequence
from dataclasses import dataclass
from typing import Any, Self

from ._interfaces import InstanceLike
from .errors import ListIndexError, ListValueError, TableKeyNotConvertible


def _finalize_release(owner: Any, instance: Any, ref_id: str) -> "weakref.finalize | None":
    """为活引用注册释放回调；不支持弱引用的测试替身跳过。"""

    try:
        instance_ref = weakref.ref(instance)
    except TypeError:
        return None
    return weakref.finalize(owner, _release_ref, instance_ref, ref_id)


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

    def __new__(cls, value: Any, instance: InstanceLike) -> Self:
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

    __slots__ = ("_entries", "_instance", "_ref_id", "_finalizer", "__weakref__")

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
        finalizer = None
        if ref_id is not None and instance is not None:
            # 引用计数归零时批量归还远端槽位；显式 release() 会立即发送。
            finalizer = _finalize_release(self, instance, ref_id)
        self._finalizer = finalizer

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
            value = found[1]
            if isinstance(value, SkillList):
                value._set_location(ListLocation.table(self._ref_id, key))
                value._set_parent(self)
            return bool(found[0]), value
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
            items: list[tuple[Any, Any]] = []
            for item in raw:
                if not isinstance(item, list) or len(item) != 2:
                    continue
                key, value = item
                if isinstance(value, SkillList):
                    # table_items 是快照枚举，但列表值仍可写回原 key。
                    value._set_location(ListLocation.table(self._ref_id, key))
                    value._set_parent(self)
                items.append((key, value))
            return items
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

    def _refresh(self) -> Self:
        return self

    def _release(self) -> None:
        if self._ref_id is not None:
            assert self._instance is not None
            self._instance._release(self._ref_id)

    def release(self) -> None:
        ref_id = self._ref_id
        if ref_id is None:
            return
        finalizer = self._finalizer
        if finalizer is not None:
            finalizer.detach()
        self._finalizer = None
        assert self._instance is not None
        self._instance._release(ref_id, flush=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    def __repr__(self) -> str:
        if self._ref_id is not None:
            return "SkillTable(live)"
        return f"SkillTable({len(self._entries)} entries)"


def _release_ref(instance_ref: "weakref.ReferenceType[Any]", ref_id: str) -> None:
    instance = instance_ref()
    if instance is None:
        return
    with contextlib.suppress(Exception):
        instance._release(ref_id)


@dataclass(frozen=True)
class ListLocation:
    """A live list slot: variable, table key, or list index."""

    kind: str
    namespace: str = ""
    name: str = ""
    table_ref: str = ""
    key: Any = None
    parent: "ListLocation | None" = None
    parent_ref: str = ""
    index: int = 0

    @classmethod
    def variable(cls, namespace: str, name: str) -> "ListLocation":
        return cls(kind="variable", namespace=namespace, name=name)

    @classmethod
    def table(cls, table_ref: str, key: Any) -> "ListLocation":
        return cls(kind="table", table_ref=table_ref, key=key)

    @classmethod
    def plist(cls, namespace: str, symbol: str, key: Any) -> "ListLocation":
        return cls(kind="plist", namespace=namespace, name=symbol, key=key)

    @classmethod
    def dpl(cls, namespace: str, symbol: str, key: Any) -> "ListLocation":
        return cls(kind="dpl", namespace=namespace, name=symbol, key=key)

    @classmethod
    def attr(cls, ref: str, name: str, *, db: bool = False) -> "ListLocation":
        return cls(kind="db" if db else "attr", table_ref=ref, name=name)

    @classmethod
    def at_index(cls, parent: "SkillList", index: int) -> "ListLocation":
        if parent._location is not None:
            return cls(kind="index", parent=parent._location, index=index)
        return cls(kind="index", parent_ref=parent._ref_id or "", index=index)

    def to_wire(self) -> dict[str, Any]:
        if self.kind == "variable":
            return {"kind": "variable", "namespace": self.namespace, "name": self.name}
        if self.kind == "table":
            from .convert import to_wire

            return {"kind": "table", "ref": self.table_ref, "key": to_wire(self.key)}
        if self.kind in {"plist", "dpl"}:
            from .convert import to_wire

            return {
                "kind": self.kind,
                "namespace": self.namespace,
                "name": self.name,
                "key": to_wire(self.key),
            }
        if self.kind in {"attr", "db"}:
            return {"kind": self.kind, "ref": self.table_ref, "name": self.name}
        payload: dict[str, Any] = {"kind": "index", "index": self.index}
        if self.parent is not None:
            payload["parent"] = self.parent.to_wire()
        else:
            payload["ref"] = self.parent_ref
        return payload


class SkillList(MutableSequence[Any]):
    """A live SKILL list.

    The handle keeps a ``$ref`` slot and, when read through a variable, table
    key, or element index, a location used to resolve and write back the slot.
    Read-only derivations (slices, ``copy``, ``to_list``, ``+``/``*``) return
    native Python lists; every mutation goes to the remote list.
    """

    __slots__ = (
        "_instance",
        "_ref_id",
        "_location",
        "_parent",
        "_finalizer",
        "__weakref__",
    )

    _instance: InstanceLike
    _ref_id: str | None
    _location: ListLocation | None
    _parent: Any

    def __init__(
        self,
        instance: InstanceLike,
        *,
        ref_id: str | None = None,
        location: ListLocation | None = None,
    ) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_ref_id", ref_id)
        object.__setattr__(self, "_location", location)
        object.__setattr__(self, "_parent", None)
        finalizer = None
        if ref_id is not None:
            finalizer = _finalize_release(self, instance, ref_id)
        object.__setattr__(self, "_finalizer", finalizer)

    # ---------- internals ----------

    def _live_op(
        self,
        op: str,
        args: Sequence[Any] = (),
        *,
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        return self._instance._op(
            op,
            ref=self._ref_id or "",
            loc=self._location.to_wire() if self._location is not None else None,
            args=args,
            timeout=timeout,
            response_timeout=response_timeout,
        )

    def _set_location(self, location: ListLocation) -> Self:
        object.__setattr__(self, "_location", location)
        return self

    def _set_parent(self, parent: Any) -> Self:
        # 子列表持有父对象，防止父 ref 先被回收导致嵌套位置失效。
        object.__setattr__(self, "_parent", parent)
        return self

    def __wire__(self) -> dict[str, Any]:
        if self._location is not None:
            return {"$loc": self._location.to_wire()}
        return {
            "$ref": self._ref_id,
            "kind": "list",
            "type": "list",
            "repr": "",
            "repr_live": True,
        }

    def release(self) -> None:
        ref_id = self._ref_id
        if ref_id is None:
            return
        finalizer = self._finalizer
        if finalizer is not None:
            finalizer.detach()
        object.__setattr__(self, "_finalizer", None)
        self._instance._release(ref_id, flush=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    @staticmethod
    def _raise_index(exc: Exception) -> None:
        raise IndexError(str(exc)) from exc

    @staticmethod
    def _raise_value(exc: Exception) -> None:
        raise ValueError(str(exc)) from exc

    # ---------- read ----------

    def __len__(self) -> int:
        return int(self._live_op("list_len"))

    def __bool__(self) -> bool:
        return len(self) > 0

    def _normalize_index(self, index: int, length: int) -> int:
        if not isinstance(index, int):
            raise TypeError("list indices must be integers")
        if index < 0:
            index += length
        if index < 0 or index >= length:
            raise IndexError("list index out of range")
        return index

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            length = len(self)
            start, stop, step = index.indices(length)
            if start == stop:
                return []
            return self._live_op("list_slice", (start, stop, step)) or []
        length = len(self)
        position = self._normalize_index(index, length)
        try:
            value = self._live_op("list_get", (position,))
        except ListIndexError as exc:
            self._raise_index(exc)
        if isinstance(value, SkillList):
            value._set_location(ListLocation.at_index(self, position))
            value._set_parent(self)
        return value

    def __iter__(self) -> Iterator[Any]:
        length = len(self)
        cursor = 0
        window = 256
        while cursor < length:
            chunk = (
                self._live_op(
                    "list_slice",
                    (cursor, min(cursor + window, length), 1),
                )
                or []
            )
            if not chunk:
                return
            for offset, value in enumerate(chunk):
                if isinstance(value, SkillList):
                    value._set_location(ListLocation.at_index(self, cursor + offset))
                    value._set_parent(self)
                yield value
            cursor += len(chunk)

    def __reversed__(self) -> Iterator[Any]:
        return iter(self.to_list()[::-1])

    def __contains__(self, value: object) -> bool:
        return bool(self._live_op("list_contains", (value,)))

    def index(self, value: Any, start: int = 0, stop: int | None = None) -> int:
        length = len(self)
        if start < 0:
            start = max(0, length + start)
        if stop is None:
            stop = length
        elif stop < 0:
            stop = max(0, length + stop)
        result = int(self._live_op("list_index", (start, stop, value)))
        if result < 0:
            raise ValueError(f"{value!r} is not in list")
        return result

    def count(self, value: Any) -> int:
        return int(self._live_op("list_count", (value,)))

    def to_list(self) -> list[Any]:
        return [value for value in self]

    def copy(self) -> list[Any]:
        return self.to_list()

    # ---------- write ----------

    def __setitem__(self, index: Any, value: Any) -> None:
        length = len(self)
        if isinstance(index, slice):
            start, stop, step = index.indices(length)
            items = value.to_list() if isinstance(value, SkillList) else list(value)
            if step != 1 and len(items) != len(range(start, stop, step)):
                raise ValueError(
                    f"attempt to assign sequence of size {len(items)} "
                    f"to extended slice of size {len(range(start, stop, step))}"
                )
            try:
                self._live_op("list_setslice", (start, stop, step, items))
            except ListValueError as exc:
                self._raise_value(exc)
            return
        position = self._normalize_index(index, length)
        try:
            self._live_op("list_set", (position, value))
        except ListIndexError as exc:
            self._raise_index(exc)

    def __delitem__(self, index: Any) -> None:
        length = len(self)
        if isinstance(index, slice):
            start, stop, step = index.indices(length)
            if start == stop:
                return
            try:
                self._live_op("list_delslice", (start, stop, step))
            except (ListIndexError, ListValueError) as exc:
                self._raise_index(exc)
            return
        position = self._normalize_index(index, length)
        try:
            self._live_op("list_del", (position,))
        except ListIndexError as exc:
            self._raise_index(exc)

    def insert(self, index: int, value: Any) -> None:
        length = len(self)
        if index < 0:
            index = max(0, length + index)
        elif index > length:
            index = length
        self._live_op("list_insert", (index, value))

    def append(self, value: Any) -> None:
        self._live_op("list_append", (value,))

    def extend(self, values: Any) -> None:
        if isinstance(values, SkillList):
            self._live_op("list_extend", (values,))
            return
        self._live_op("list_extend", (list(values),))

    def pop(self, index: int = -1) -> Any:
        length = len(self)
        if length == 0:
            raise IndexError("pop from empty list")
        position = self._normalize_index(index, length)
        return self._live_op("list_pop", (position,))

    def remove(self, value: Any) -> None:
        position = self.index(value)
        self._live_op("list_del", (position,))

    def clear(self) -> None:
        self._live_op("list_clear")

    def reverse(self) -> None:
        self._live_op("list_reverse")

    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        items = self.to_list()
        items.sort(key=key, reverse=reverse)
        length = len(self)
        self._live_op("list_setslice", (0, length, 1, items))

    # ---------- derived values ----------

    def __add__(self, other: Any) -> list[Any]:
        right = other.to_list() if isinstance(other, SkillList) else list(other)
        return self.to_list() + right

    def __radd__(self, other: Any) -> list[Any]:
        left = other.to_list() if isinstance(other, SkillList) else list(other)
        return left + self.to_list()

    def __mul__(self, count: int) -> list[Any]:
        return self.to_list() * count

    def __rmul__(self, count: int) -> list[Any]:
        return self.to_list() * count

    def __iadd__(self, other: Any) -> Self:
        self.extend(other)
        return self

    def __imul__(self, count: int) -> Self:
        items = self.to_list() * count
        length = len(self)
        self._live_op("list_setslice", (0, length, 1, items))
        return self

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SkillList):
            return self.to_list() == other.to_list()
        if isinstance(other, Sequence) and not isinstance(other, (str, bytes)):
            return self.to_list() == list(other)
        return NotImplemented

    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    __hash__ = None

    def __repr__(self) -> str:
        try:
            length = len(self)
            if length == 0:
                return "SkillList([])"
            items = self._live_op("list_slice", (0, min(length, 5), 1)) or []
            body = ", ".join(_preview(item) for item in items)
            suffix = ", ..." if length > len(items) else ""
            return f"SkillList([{body}{suffix}])"
        except Exception:
            return "SkillList(<unavailable>)"


def _preview(value: Any, limit: int = 60) -> str:
    if isinstance(value, SkillList):
        return "SkillList([...])"
    text = repr(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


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
