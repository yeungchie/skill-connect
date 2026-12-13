"""Live SKILL list view and list location descriptors."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Self

from .._interfaces import InstanceLike
from ..errors import ListIndexError, ListValueError
from ._common import DEFAULT_NAMESPACE, _finalize_release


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
            return {
                "kind": "variable",
                "namespace": self.namespace or DEFAULT_NAMESPACE,
                "name": self.name,
            }
        if self.kind == "table":
            from ..convert import to_wire

            return {"kind": "table", "ref": self.table_ref, "key": to_wire(self.key)}
        if self.kind in {"plist", "dpl"}:
            from ..convert import to_wire

            return {
                "kind": self.kind,
                "namespace": self.namespace or DEFAULT_NAMESPACE,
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


class SkillList(Sequence[Any]):
    """A live SKILL list.

    The handle keeps a ``$ref`` slot and, when read through a variable, table
    key, or element index, a location used to resolve and write back the slot.
    Read-only derivations (slices, ``copy``, ``+``/``*``) return native Python
    lists; every mutation goes to the remote list.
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
        return iter(self.copy()[::-1])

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

    def copy(self) -> list[Any]:
        return list(self)

    # ---------- write ----------

    def __setitem__(self, index: Any, value: Any) -> None:
        length = len(self)
        if isinstance(index, slice):
            start, stop, step = index.indices(length)
            items = list(value)
            if step != 1 and len(items) != len(range(start, stop, step)):
                raise ValueError(
                    f"attempt to assign sequence of size {len(items)} "
                    f"to extended slice of size {len(range(start, stop, step))}"
                )
            final_length = length - max(0, stop - start) + len(items) if step == 1 else length
            if length > 0 and final_length == 0:
                raise ValueError(
                    "cannot empty a live SkillList in place; assign a new list instead"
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
            removed = len(range(start, stop, step))
            if length > 0 and length == removed:
                raise ValueError(
                    "cannot empty a live SkillList in place; assign a new list instead"
                )
            try:
                self._live_op("list_delslice", (start, stop, step))
            except (ListIndexError, ListValueError) as exc:
                self._raise_index(exc)
            return
        position = self._normalize_index(index, length)
        if length == 1:
            raise ValueError(
                "cannot remove the last element of a live SkillList in place; "
                "assign a new list instead"
            )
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
        if length == 1:
            raise ValueError(
                "cannot remove the last element of a live SkillList in place; "
                "assign a new list instead"
            )
        return self._live_op("list_pop", (position,))

    def remove(self, value: Any) -> None:
        length = len(self)
        position = self.index(value)
        if length == 1:
            raise ValueError(
                "cannot remove the last element of a live SkillList in place; "
                "assign a new list instead"
            )
        self._live_op("list_del", (position,))

    def reverse(self) -> None:
        self._live_op("list_reverse")

    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        items = self.copy()
        items.sort(key=key, reverse=reverse)
        length = len(self)
        self._live_op("list_setslice", (0, length, 1, items))

    # ---------- derived values ----------

    def __add__(self, other: Any) -> list[Any]:
        right = other.copy() if isinstance(other, SkillList) else list(other)
        return self.copy() + right

    def __radd__(self, other: Any) -> list[Any]:
        left = other.copy() if isinstance(other, SkillList) else list(other)
        return left + self.copy()

    def __mul__(self, count: int) -> list[Any]:
        return self.copy() * count

    def __rmul__(self, count: int) -> list[Any]:
        return self.copy() * count

    def __iadd__(self, other: Any) -> Self:
        self.extend(other)
        return self

    def __imul__(self, count: int) -> Self:
        items = self.copy() * count
        length = len(self)
        if length > 0 and not items:
            raise ValueError("cannot empty a live SkillList in place; assign a new list instead")
        self._live_op("list_setslice", (0, length, 1, items))
        return self

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SkillList):
            return self.copy() == other.copy()
        if isinstance(other, Sequence) and not isinstance(other, (str, bytes)):
            return self.copy() == list(other)
        return NotImplemented

    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    __hash__ = None

    def __repr__(self) -> str:
        return self._preview(0)

    def _preview(self, depth: int) -> str:
        try:
            # 多取一个元素用于判断是否还有后续，省掉一次 list_len 往返。
            items = self._live_op("list_slice", (0, _REPR_MAX_ITEMS + 1, 1)) or []
            more = len(items) > _REPR_MAX_ITEMS
            body = ", ".join(_preview(item, depth + 1) for item in items[:_REPR_MAX_ITEMS])
            suffix = ", ..." if more else ""
            return f"SkillList([{body}{suffix}])"
        except Exception:
            return "SkillList(<unavailable>)"


_REPR_MAX_ITEMS = 5
# 两层足够看清二维结构；嵌套再深就折叠，避免 repr 触发大量往返。
_REPR_MAX_DEPTH = 2


def _preview(value: Any, depth: int, limit: int = 60) -> str:
    if isinstance(value, SkillList):
        if depth >= _REPR_MAX_DEPTH:
            return "SkillList([...])"
        return value._preview(depth)
    text = repr(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
