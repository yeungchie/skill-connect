"""Live SKILL table view."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .._interfaces import InstanceLike
from ..errors import TableKeyNotConvertible
from ._common import _finalize_release, _ref_skill_expr, _skill_table_expr
from .list import ListLocation, SkillList
from .wire import Symbol, key_identity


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
            # 引用计数归零时批量归还远端槽位；显式 _release_now() 或 with table 会立即发送。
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

    def __skill_expr__(self) -> str:
        """Return a SKILL expression that resolves this live table."""

        if self._ref_id is None:
            return _skill_table_expr(self._to_entries())
        return _ref_skill_expr(self._ref_id)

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
        if self._ref_id is not None:
            # live table 的 [] 等价于 SKILL 的 table[key]：缺失时返回 table 默认值，
            # 不做存在性判断。无默认值的 table 缺键返回 Symbol("unbound")。
            value = self._live_op("table_read", (key,))
            if isinstance(value, SkillList):
                value._set_location(ListLocation.table(self._ref_id, key))
                value._set_parent(self)
            return value
        found, value = self._lookup(key)
        # 本地字面量在 SKILL 侧会建成无默认值的 table，缺键同样返回 unbound。
        return value if found else Symbol("unbound")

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
            if not self._live_op("table_del", (key,)):
                raise KeyError(key)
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

    def _refresh(self) -> SkillTable:
        return self

    def _release_now(self) -> None:
        ref_id = self._ref_id
        if ref_id is None:
            return
        finalizer = self._finalizer
        if finalizer is not None:
            finalizer.detach()
        self._finalizer = None
        assert self._instance is not None
        self._instance._release(ref_id, flush=True)

    def __enter__(self) -> SkillTable:
        return self

    def __exit__(self, *exc: object) -> None:
        self._release_now()

    def __repr__(self) -> str:
        if self._ref_id is None:
            return f"SkillTable({len(self._entries)} entries)"
        try:
            text = self._live_op("preview")
        except Exception:
            return "SkillTable(<unavailable>)"
        if not isinstance(text, str):
            return "SkillTable(<unavailable>)"
        if text == "nil":
            return "SkillTable()"
        return f"SkillTable({text})"
