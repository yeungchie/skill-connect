"""Live SKILL list view and list location descriptors."""

from __future__ import annotations

import operator
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Sequence

from .._internal.interfaces import InstanceLike
from ..errors import ListIndexError, ListValueError, ProtocolError
from ._common import (
    DEFAULT_NAMESPACE,
    _finalize_release,
    _location_skill_expr,
    _ref_skill_expr,
)

_AUTO_FIRST_PAGE_ITEMS = 64
_AUTO_FIRST_PAGE_BYTES = 8 * 1024
_AUTO_MAX_ITEMS = 8192
_NAMESPACE_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VARIABLE_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_?!*]*$")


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
    Read-only derivations (slices, ``to_list``, ``+``/``*``) return native outer
    Python lists; ``to_list(deep=True)`` also materializes nested SKILL lists
    up to the server depth limit.
    Every mutation goes to the remote list.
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

    def __skill_expr__(self) -> str:
        """Return a SKILL expression that resolves this live list."""

        location = self._location
        if location is not None:
            if location.kind == "variable":
                namespace = location.namespace or DEFAULT_NAMESPACE
                if _NAMESPACE_PATH_RE.fullmatch(namespace) and _VARIABLE_PATH_RE.fullmatch(
                    location.name
                ):
                    return f"{namespace}:::{location.name}"
            return _location_skill_expr(location.to_wire())
        if self._ref_id is None:
            raise ValueError("SkillList is not a live reference")
        return _ref_skill_expr(self._ref_id)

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
        return iter(self.to_list()[::-1])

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

    def to_list(self, deep: bool = False) -> list[Any]:
        """Return a native outer list; ``deep=True`` materializes nested lists."""
        if not isinstance(deep, bool):
            raise TypeError("deep must be a bool")
        if deep:
            return self._live_op("list_deep_copy") or []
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
            items = value.to_list() if isinstance(value, SkillList) else list(value)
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
        items = self.to_list()
        if not items:
            return
        items.sort(key=key, reverse=reverse)
        try:
            self._live_op("list_setslice", (None, None, 1, items))
        except ListValueError as exc:
            self._raise_value(exc)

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

    def __iadd__(self, other: Any) -> SkillList:
        self.extend(other)
        return self

    def __imul__(self, count: int) -> SkillList:
        items = self.to_list() * count
        try:
            self._live_op("list_setslice", (None, None, 1, items))
        except ListValueError as exc:
            self._raise_value(exc)
        return self

    def __eq__(self, other: object) -> bool:
        if self is other:
            return True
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
            text = self._live_op("preview")
        except Exception:
            return "SkillList(<unavailable>)"
        if not isinstance(text, str):
            return "SkillList(<unavailable>)"
        # 空列表在 SKILL 里是 nil，这里用 Python 空容器的习惯写法避免与“包着空 list”混淆。
        if text == "nil":
            return "SkillList()"
        return f"SkillList{text}"


def SkillListIter(
    skill_list: SkillList,
    page_size: int | None = None,
    *,
    deep: bool = False,
) -> Iterator[Any]:
    """用远端列表游标迭代 ``SkillList``。

    ``page_size=None`` 使用服务端按字节预算动态分页；显式整数按固定条数取。
    默认页内元素保持原类型（嵌套列表仍是 ``SkillList``）；``deep=True`` 时
    页内嵌套列表递归转成原生 Python list。
    """
    if not isinstance(skill_list, SkillList):
        raise TypeError("SkillListIter requires a SkillList")
    if not isinstance(deep, bool):
        raise TypeError("deep must be a bool")
    auto = page_size is None
    fixed_page_size = 0
    if page_size is not None:
        fixed_page_size = _index_int(page_size, "page_size must be an integer")
        if fixed_page_size < 1:
            raise ValueError("page_size must be at least 1")

    def generate() -> Iterator[Any]:
        # 远端游标只保留下一次要读取的 cons 指针，客户端只缓存当前页。
        ref_id = skill_list._live_op("list_iter_begin")
        if not isinstance(ref_id, str):
            raise ProtocolError("server returned an invalid list iterator reference")
        position = 0
        first = True
        try:
            while True:
                if auto:
                    op = "list_iter_next_page_deep" if deep else "list_iter_next_page"
                    if first:
                        args: tuple[Any, ...] = (
                            _AUTO_FIRST_PAGE_ITEMS,
                            _AUTO_FIRST_PAGE_BYTES,
                        )
                        first = False
                    else:
                        args = (_AUTO_MAX_ITEMS, 0)
                    result = skill_list._instance._op(op, ref=ref_id, args=args)
                    if not isinstance(result, list) or len(result) != 2:
                        raise ProtocolError("server returned an invalid list page")
                    page, more = result
                    items = list(page or ())
                    done = not bool(more)
                else:
                    op = "list_iter_next_deep" if deep else "list_iter_next"
                    result = skill_list._instance._op(
                        op,
                        ref=ref_id,
                        args=(fixed_page_size,),
                    )
                    if not isinstance(result, list) or len(result) != 2:
                        raise ProtocolError("server returned an invalid list page")
                    page, more = result
                    items = list(page or ())
                    done = not bool(more)
                if not items and done:
                    return
                base = position
                position += len(items)
                for offset, value in enumerate(items):
                    if isinstance(value, SkillList):
                        value._set_location(ListLocation.at_index(skill_list, base + offset))
                        value._set_parent(skill_list)
                    yield value
                if done:
                    return
        finally:
            skill_list._instance._release(ref_id, flush=True)

    return generate()
