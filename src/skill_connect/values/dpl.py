"""DPL (property list) views."""

from collections.abc import Iterator
from typing import Any, Self

from .._interfaces import InstanceLike
from ..errors import DPLFormatError
from ._common import _as_symbol, _split_qualified
from .list import ListLocation, SkillList
from .wire import Symbol


class DPL:
    """Live DPL handle or a local ``list2dpl`` view."""

    __slots__ = ("_head_value", "_entries", "_instance", "_symbol", "_namespace")

    _head_value: Any
    _entries: list[tuple[Symbol, Any]]
    _instance: InstanceLike | None
    _symbol: str | None
    _namespace: str

    def __init__(
        self,
        head: Any = None,
        entries: list[tuple[Symbol, Any]] | None = None,
        *,
        instance: InstanceLike | None = None,
        symbol: str | None = None,
        namespace: str = "",
    ) -> None:
        object.__setattr__(self, "_head_value", head)
        object.__setattr__(self, "_entries", list(entries or []))
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_symbol", symbol)
        object.__setattr__(self, "_namespace", str(namespace))

    @classmethod
    def _open(
        cls,
        instance: InstanceLike,
        symbol: Any,
        namespace: str | None = None,
    ) -> Self:
        name = str(symbol)
        qualified_namespace, bare = _split_qualified(name)
        chosen_namespace = qualified_namespace if namespace is None else namespace
        chosen_namespace = chosen_namespace or ""
        instance._op("dpl_check", name=bare, namespace=chosen_namespace)
        return cls(
            instance=instance,
            symbol=bare,
            namespace=chosen_namespace,
        )

    @property
    def _live(self) -> bool:
        return self._symbol is not None

    def _live_op(self, op: str, args: tuple[Any, ...] = ()) -> Any:
        instance = self._instance
        symbol = self._symbol
        # _live 只保证 symbol 非空；这里显式收窄，同时让类型检查器看到实例非空。
        assert instance is not None and symbol is not None
        return instance._op(
            op,
            name=symbol,
            namespace=self._namespace,
            args=args,
        )

    @property
    def _head(self) -> Any:
        if self._live:
            return self._live_op("dpl_head")
        return self._head_value

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[Symbol(name)]

    def __getitem__(self, key: Any) -> Any:
        if self._live:
            found = self._live_op("dpl_get", (key,))
            if not isinstance(found, list) or len(found) != 2:
                return []
            return self._bind_value(found[1], key)
        wanted = str(key)
        for entry_key, value in self._entries:
            if str(entry_key) == wanted:
                return value
        return []

    def __setitem__(self, key: Any, value: Any) -> None:
        if self._live:
            self._live_op("dpl_set", (key, value))
            return
        wanted = str(key)
        for index, (entry_key, _) in enumerate(self._entries):
            if str(entry_key) == wanted:
                self._entries[index] = (entry_key, value)
                return
        self._entries.append((_as_symbol(key), value))

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self[Symbol(name)] = value

    def __delitem__(self, key: Any) -> None:
        if self._live:
            if key not in self:
                raise KeyError(key)
            self._live_op("dpl_del", (key,))
            return
        wanted = str(key)
        for index, (entry_key, _) in enumerate(self._entries):
            if str(entry_key) == wanted:
                del self._entries[index]
                return
        raise KeyError(key)

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
            return
        del self[Symbol(name)]

    def _get(self, key: Any, default: Any = None) -> Any:
        if self._live:
            found = self._live_op("dpl_get", (key,))
            if isinstance(found, list) and len(found) == 2 and found[0]:
                return self._bind_value(found[1], key)
            return default
        wanted = str(key)
        for entry_key, value in self._entries:
            if str(entry_key) == wanted:
                return value
        return default

    def _keys(self) -> list[Symbol]:
        if self._live:
            return list(self._live_op("dpl_keys") or [])
        return [key for key, _ in self._entries]

    def _values(self) -> list[Any]:
        return [value for _, value in self._items()]

    def _items(self) -> list[tuple[Symbol, Any]]:
        if self._live:
            raw = self._live_op("dpl_items") or []
            return [
                (item[0], self._bind_value(item[1], item[0]))
                for item in raw
                if isinstance(item, list) and len(item) == 2
            ]
        return list(self._entries)

    def _bind_value(self, value: Any, key: Any) -> Any:
        # DPL 属性里的列表写回该属性；本地字面量没有远端宿主。
        if isinstance(value, SkillList) and self._symbol is not None:
            value._set_location(ListLocation.dpl(self._namespace, self._symbol, key))
        return value

    def _to_list(self) -> list[Any]:
        if self._live:
            return list(self._live_op("dpl_list") or [])
        result = [self._head_value]
        for key, value in self._entries:
            result.extend([key, value])
        return result

    def __iter__(self) -> Iterator[Symbol]:
        return iter(self._keys())

    def __len__(self) -> int:
        if self._live:
            return int(self._live_op("dpl_len"))
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        if self._live:
            return bool(self._live_op("dpl_has", (key,)))
        return any(str(entry_key) == str(key) for entry_key in self._keys())

    def __repr__(self) -> str:
        if self._live:
            return f"DPL(variable={self._symbol!r})"
        return f"DPL(head={self._head_value!r}, {len(self._entries)} entries)"


class DPLAccessor:
    """Namespace-bound accessor for DPL variables."""

    __slots__ = ("_instance", "_namespace")

    _instance: InstanceLike
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace))

    def __call__(self, symbol: Any) -> DPL:
        return self._get(symbol)

    def _get(self, symbol: Any) -> DPL:
        text = str(symbol)
        qualified, bare = _split_qualified(text)
        # 显式限定名优先；否则用访问器绑定的 namespace。
        if qualified:
            return DPL._open(self._instance, text)
        return DPL._open(self._instance, bare, namespace=self._namespace)

    def __getattr__(self, name: str) -> DPL:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(Symbol(name))

    def __getitem__(self, name: Any) -> DPL:
        return self._get(name)

    def __repr__(self) -> str:
        return "<dpl accessor>"


def list2dpl(value: Any) -> DPL | None:
    """Build a local DPL view from ``(head key value ...)``."""

    if value is None:
        return None
    if not isinstance(value, list):
        raise DPLFormatError("DPL must be a list")
    if not value:
        return None
    if len(value) % 2 == 0:
        raise DPLFormatError("DPL must contain a head plus key/value pairs")
    entries: list[tuple[Symbol, Any]] = []
    for index in range(1, len(value), 2):
        key = value[index]
        if not isinstance(key, str):
            raise DPLFormatError(f"DPL key at index {index} is not a symbol or string")
        entries.append((_as_symbol(key), value[index + 1]))
    return DPL(value[0], entries)
