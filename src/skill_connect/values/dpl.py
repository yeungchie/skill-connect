"""DPL (property list) views."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .._internal.interfaces import InstanceLike
from ._common import DEFAULT_NAMESPACE, _bound_name, _qualified_variable_expr
from .list import ListLocation, SkillList
from .wire import Symbol


class DPL:
    """Live handle to a SKILL DPL variable."""

    __slots__ = ("_instance", "_symbol", "_namespace")

    _instance: InstanceLike
    _symbol: str
    _namespace: str

    def __init__(self, instance: InstanceLike, symbol: str, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_symbol", str(symbol))
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    @classmethod
    def _open(
        cls,
        instance: InstanceLike,
        symbol: Any,
        namespace: str | None = None,
    ) -> DPL:
        name = _bound_name(symbol)
        chosen_namespace = namespace if namespace is not None else DEFAULT_NAMESPACE
        chosen_namespace = chosen_namespace or DEFAULT_NAMESPACE
        instance._op("dpl_check", name=name, namespace=chosen_namespace)
        return cls(instance, name, namespace=chosen_namespace)

    def _live_op(self, op: str, args: tuple[Any, ...] = ()) -> Any:
        return self._instance._op(
            op,
            name=self._symbol,
            namespace=self._namespace,
            args=args,
        )

    def __skill_expr__(self) -> str:
        """Return a SKILL expression resolving this DPL variable slot."""

        return _qualified_variable_expr(self._namespace, self._symbol)

    @property
    def _head(self) -> Any:
        return self._live_op("dpl_head")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[Symbol(name)]

    def __getitem__(self, key: Any) -> Any:
        found = self._live_op("dpl_get", (key,))
        if not isinstance(found, list) or len(found) != 2:
            return []
        return self._bind_value(found[1], key)

    def __setitem__(self, key: Any, value: Any) -> None:
        self._live_op("dpl_set", (key, value))

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self[Symbol(name)] = value

    def __delitem__(self, key: Any) -> None:
        if not self._live_op("dpl_del", (key,)):
            raise KeyError(key)

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
            return
        del self[Symbol(name)]

    def _get(self, key: Any, default: Any = None) -> Any:
        found = self._live_op("dpl_get", (key,))
        if isinstance(found, list) and len(found) == 2 and found[0]:
            return self._bind_value(found[1], key)
        return default

    def _keys(self) -> list[Symbol]:
        return list(self._live_op("dpl_keys") or [])

    def _values(self) -> list[Any]:
        return [value for _, value in self._items()]

    def _items(self) -> list[tuple[Symbol, Any]]:
        raw = self._live_op("dpl_items") or []
        return [
            (item[0], self._bind_value(item[1], item[0]))
            for item in raw
            if isinstance(item, list) and len(item) == 2
        ]

    def _bind_value(self, value: Any, key: Any) -> Any:
        # DPL 属性里的列表写回该属性。
        if isinstance(value, SkillList):
            value._set_location(ListLocation.dpl(self._namespace, self._symbol, key))
        return value

    def _to_list(self) -> list[Any]:
        return list(self._live_op("dpl_list") or [])

    def __iter__(self) -> Iterator[Symbol]:
        return iter(self._keys())

    def __len__(self) -> int:
        return int(self._live_op("dpl_len"))

    def __contains__(self, key: object) -> bool:
        return bool(self._live_op("dpl_has", (key,)))

    def __repr__(self) -> str:
        return f"DPL(variable={self._symbol!r})"


class DPLAccessor:
    """Namespace-bound accessor for DPL variables."""

    __slots__ = ("_instance", "_namespace")

    _instance: InstanceLike
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    def __call__(self, symbol: Any) -> DPL:
        return self._get(symbol)

    def _get(self, symbol: Any) -> DPL:
        return DPL._open(self._instance, symbol, namespace=self._namespace)

    def __getattr__(self, name: str) -> DPL:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(Symbol(name))

    def __getitem__(self, name: Any) -> DPL:
        return self._get(name)

    def __repr__(self) -> str:
        return "<dpl accessor>"
