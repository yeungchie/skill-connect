"""Live symbol plist views."""

from collections.abc import Iterator
from typing import Any, Self

from .._interfaces import InstanceLike
from ._common import DEFAULT_NAMESPACE, _as_symbol, _split_qualified
from .list import ListLocation, SkillList
from .wire import Symbol


class SkillPlist:
    """Live mapping over a symbol plist."""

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
    ) -> Self:
        name = str(symbol)
        qualified_namespace, bare = _split_qualified(name)
        chosen_namespace = qualified_namespace if namespace is None else namespace
        chosen_namespace = chosen_namespace or DEFAULT_NAMESPACE
        return cls(
            instance,
            bare if chosen_namespace else name,
            namespace=chosen_namespace,
        )

    def _fetch(self) -> list[tuple[Symbol, Any]]:
        if self._namespace:
            raw = self._instance._op(
                "plist_get",
                name=self._symbol,
                namespace=self._namespace,
            )
        else:
            raw = self._instance._op("plist_get", value=Symbol(self._symbol))
        if not raw:
            return []
        entries = [(_as_symbol(raw[index]), raw[index + 1]) for index in range(0, len(raw) - 1, 2)]
        for key, value in entries:
            if isinstance(value, SkillList):
                # plist 属性里的列表也写回原属性，而不是只改临时 holder。
                value._set_location(ListLocation.plist(self._namespace, self._symbol, key))
        return entries

    def _refresh(self) -> Self:
        return self

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self[name] = value

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
            return
        del self[name]

    def __getitem__(self, key: Any) -> Any:
        wanted = str(key)
        for entry_key, value in self._fetch():
            if str(entry_key) == wanted:
                return value
        return []

    def __setitem__(self, key: Any, value: Any) -> None:
        self._instance._op(
            "plist_set",
            name=self._symbol,
            namespace=self._namespace,
            args=[key, value],
        )

    def __delitem__(self, key: Any) -> None:
        if key not in self:
            raise KeyError(key)
        self._instance._op(
            "plist_del",
            name=self._symbol,
            namespace=self._namespace,
            args=[key],
        )

    def _get(self, key: Any, default: Any = None) -> Any:
        wanted = str(key)
        for entry_key, value in self._fetch():
            if str(entry_key) == wanted:
                return value
        return default

    def _keys(self) -> list[Symbol]:
        return [key for key, _ in self._fetch()]

    def _values(self) -> list[Any]:
        return [value for _, value in self._fetch()]

    def _items(self) -> list[tuple[Symbol, Any]]:
        return self._fetch()

    def _to_entries(self) -> list[tuple[Symbol, Any]]:
        return self._fetch()

    def _to_dict(self) -> dict[str, Any]:
        return {str(key): value for key, value in self._fetch()}

    def __iter__(self) -> Iterator[Symbol]:
        return iter(self._keys())

    def __len__(self) -> int:
        return len(self._fetch())

    def __contains__(self, key: object) -> bool:
        return any(str(entry_key) == str(key) for entry_key in self._keys())

    def __repr__(self) -> str:
        name = f"{self._namespace}::{self._symbol}" if self._namespace else self._symbol
        return f"SkillPlist({name!r})"


class PlistNamespace:
    """Namespace-bound plist accessor: ``ns.plist.a`` and ``ns.plist(Symbol("a"))``."""

    __slots__ = ("_instance", "_namespace")

    _instance: InstanceLike
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    def __call__(self, symbol: Any) -> SkillPlist:
        return self._get(symbol)

    def _get(self, symbol: Any) -> SkillPlist:
        text = str(symbol)
        qualified, bare = _split_qualified(text)
        # 显式限定名优先；否则用访问器绑定的 namespace。
        if qualified:
            return SkillPlist._open(self._instance, text)
        return SkillPlist._open(self._instance, bare, namespace=self._namespace)

    def __getattr__(self, name: str) -> SkillPlist:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(Symbol(name))

    def __getitem__(self, name: Any) -> SkillPlist:
        return self._get(name)

    def __repr__(self) -> str:
        return "<plist namespace>"
