"""Live SKILL list view and list location descriptors."""

from __future__ import annotations

import operator
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Sequence

from .._interfaces import InstanceLike
from ..errors import ListIndexError, ListValueError, ProtocolError
from ._common import DEFAULT_NAMESPACE, _finalize_release

_DEFAULT_ITER_PAGE_SIZE = 1


def _index_int(value: Any, message: str = "list indices must be integers") -> int:
    try:
        return int(operator.index(value))
    except TypeError as exc:
        raise TypeError(message) from exc


def _slice_args(index: slice) -> tuple[int | None, int | None, int]:
    start = (
        None
        if index.start is None
        else _index_int(index.start, "slice indices must be integers or None")
    )
    stop = (
        None
        if index.stop is None
        else _index_int(index.stop, "slice indices must be integers or None")
    )
    step = 1 if index.step is None else _index_int(index.step, "slice step must be an integer")
    if step == 0:
        raise ValueError("slice step cannot be zero")
    return start, stop, step


@dataclass(frozen=True)
class ListLocation:
    """A live list slot: variable, table key, or list index."""

    kind: str
    namespace: str = ""
    name: str = ""
    table_ref: str = ""
    key: Any = None
    parent: ListLocation | None = None
    parent_ref: str = ""
    index: int = 0

    @classmethod
    def variable(cls, namespace: str, name: str) -> ListLocation:
        return cls(kind="variable", namespace=namespace, name=name)

    @classmethod
    def table(cls, table_ref: str, key: Any) -> ListLocation:
        return cls(kind="table", table_ref=table_ref, key=key)

    @classmethod
    def plist(cls, namespace: str, symbol: str, key: Any) -> ListLocation:
        return cls(kind="plist", namespace=namespace, name=symbol, key=key)

    @classmethod
    def dpl(cls, namespace: str, symbol: str, key: Any) -> ListLocation:
        return cls(kind="dpl", namespace=namespace, name=symbol, key=key)

    @classmethod
    def attr(cls, ref: str, name: str, *, db: bool = False) -> ListLocation:
        return cls(kind="db" if db else "attr", table_ref=ref, name=name)

    @classmethod
    def at_index(cls, parent: SkillList, index: int) -> ListLocation:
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
        timeout: float | None = None,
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

    def _set_location(self, location: ListLocation) -> SkillList:
        object.__setattr__(self, "_location", location)
        return self

    def _set_parent(self, parent: Any) -> SkillList:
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

    def __enter__(self) -> SkillList:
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

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            start, stop, step = _slice_args(index)
            if start is not None and stop is not None and start == stop:
                return []
            return self._live_op("list_slice", (start, stop, step)) or []
        position = _index_int(index)
        try:
            value = self._live_op("list_get", (position,))
        except ListIndexError as exc:
            self._raise_index(exc)
        if isinstance(value, SkillList):
            # 负下标要归一成当时的具体位置；位置描述里保存 -1 会随父列表长度变化。
            if position < 0:
                position += len(self)
            value._set_location(ListLocation.at_index(self, position))
            value._set_parent(self)
        return value

    def __iter__(self) -> Iterator[Any]:
        return SkillListIter(self)

    def __reversed__(self) -> Iterator[Any]:
        return iter(self.copy()[::-1])

    def __contains__(self, value: object) -> bool:
        return bool(self._live_op("list_contains", (value,)))

    def index(self, value: Any, start: int = 0, stop: int | None = None) -> int:
        start_value = _index_int(start)
        stop_value = None if stop is None else _index_int(stop)
        result = int(self._live_op("list_index", (start_value, stop_value, value)))
        if result < 0:
            raise ValueError(f"{value!r} is not in list")
        return result

    def count(self, value: Any) -> int:
        return int(self._live_op("list_count", (value,)))

    def copy(self) -> list[Any]:
        items = self._live_op("list_slice", (None, None, 1)) or []
        for position, value in enumerate(items):
            if isinstance(value, SkillList):
                value._set_location(ListLocation.at_index(self, position))
                value._set_parent(self)
        return items

    # ---------- write ----------

    def __setitem__(self, index: Any, value: Any) -> None:
        if isinstance(index, slice):
            start, stop, step = _slice_args(index)
            items = value.copy() if isinstance(value, SkillList) else list(value)
            try:
                self._live_op("list_setslice", (start, stop, step, items))
            except ListValueError as exc:
                self._raise_value(exc)
            return
        position = _index_int(index)
        try:
            self._live_op("list_set", (position, value))
        except ListIndexError as exc:
            self._raise_index(exc)

    def __delitem__(self, index: Any) -> None:
        if isinstance(index, slice):
            start, stop, step = _slice_args(index)
            if start is not None and stop is not None and start == stop:
                return
            try:
                self._live_op("list_delslice", (start, stop, step))
            except ListIndexError as exc:
                self._raise_index(exc)
            except ListValueError as exc:
                self._raise_value(exc)
            return
        position = _index_int(index)
        try:
            self._live_op("list_del", (position,))
        except ListIndexError as exc:
            self._raise_index(exc)
        except ListValueError as exc:
            self._raise_value(exc)

    def insert(self, index: int, value: Any) -> None:
        self._live_op("list_insert", (_index_int(index), value))

    def append(self, value: Any) -> None:
        self._live_op("list_append", (value,))

    def extend(self, values: Any) -> None:
        if isinstance(values, SkillList):
            self._live_op("list_extend", (values,))
            return
        self._live_op("list_extend", (list(values),))

    def pop(self, index: int = -1) -> Any:
        position = _index_int(index)
        try:
            return self._live_op("list_pop", (position,))
        except ListIndexError as exc:
            self._raise_index(exc)
        except ListValueError as exc:
            self._raise_value(exc)

    def remove(self, value: Any) -> None:
        try:
            position = int(self._live_op("list_remove", (value,)))
        except ListValueError as exc:
            self._raise_value(exc)
        if position < 0:
            raise ValueError(f"{value!r} is not in list")

    def reverse(self) -> None:
        self._live_op("list_reverse")

    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        items = self.copy()
        if not items:
            return
        items.sort(key=key, reverse=reverse)
        try:
            self._live_op("list_setslice", (None, None, 1, items))
        except ListValueError as exc:
            self._raise_value(exc)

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

    def __iadd__(self, other: Any) -> SkillList:
        self.extend(other)
        return self

    def __imul__(self, count: int) -> SkillList:
        items = self.copy() * count
        try:
            self._live_op("list_setslice", (None, None, 1, items))
        except ListValueError as exc:
            self._raise_value(exc)
        return self

    def __eq__(self, other: object) -> bool:
        if self is other:
            return True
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
        try:
            text = self._live_op("preview")
        except Exception:
            return "SkillList(<unavailable>)"
        if not isinstance(text, str):
            return "SkillList(<unavailable>)"
        # 空列表在 SKILL 里是 nil，这里用 Python 空容器的习惯写法避免与“包着空 list”混淆。
        if text == "nil":
            return "SkillList()"
        return f"SkillList{text}"


def SkillListIter(skill_list: SkillList, page_size: int = _DEFAULT_ITER_PAGE_SIZE) -> Iterator[Any]:
    """用远端列表游标迭代 ``SkillList``，可自定义每页取回元素数。

    默认页大小为 1，与内置 ``iter(skill_list)`` 一致：每次 ``next`` 只取一个
    元素，因此迭代期间对尚未读取元素的远端修改可以立即看到。增大 ``page_size``
    可减少远端往返次数，但已取回页内的元素是快照，不会反映后续远端修改。
    """
    if not isinstance(skill_list, SkillList):
        raise TypeError("SkillListIter requires a SkillList")
    page_size = _index_int(page_size, "page_size must be an integer")
    if page_size < 1:
        raise ValueError("page_size must be at least 1")

    def generate() -> Iterator[Any]:
        # 远端游标只保留下一次要读取的 cons 指针，客户端只缓存当前页。
        ref_id = skill_list._live_op("list_iter_begin")
        if not isinstance(ref_id, str):
            raise ProtocolError("server returned an invalid list iterator reference")
        position = 0
        try:
            while True:
                page = skill_list._instance._op(
                    "list_iter_next",
                    ref=ref_id,
                    args=(page_size,),
                )
                items = list(page or ())
                if not items:
                    return
                base = position
                position += len(items)
                for offset, value in enumerate(items):
                    if isinstance(value, SkillList):
                        value._set_location(ListLocation.at_index(skill_list, base + offset))
                        value._set_parent(skill_list)
                    yield value
                if len(items) < page_size:
                    return
        finally:
            skill_list._instance._release(ref_id, flush=True)

    return generate()
