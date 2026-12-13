"""SKILL namespace and function/variable accessors."""

from typing import Any, Self

from .._interfaces import InstanceLike
from ..errors import NamespaceNotFound, UnboundVariable
from ._common import (
    DEFAULT_NAMESPACE,
    MISSING,
    _instance_guard,
    _name,
    _split_qualified,
)
from .dpl import DPLAccessor
from .list import ListLocation, SkillList
from .plist import PlistNamespace


class FunctionNamespace:
    """``inst.namespace().function``: exact SKILL names, no snake/camel conversion."""

    __slots__ = ("_instance", "_namespace")

    _instance: InstanceLike
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    def __getattr__(self, name: str) -> "_FunctionCall":
        if name.startswith("_"):
            raise AttributeError(name)
        return _FunctionCall(self._instance, name, namespace=self._namespace)

    def __getitem__(self, name: Any) -> "_FunctionCall":
        text = _name(name)
        namespace, bare = _split_qualified(text)
        return _FunctionCall(
            self._instance,
            bare,
            namespace=namespace or self._namespace,
        )

    def __repr__(self) -> str:
        if self._namespace:
            return f"<function namespace {self._namespace!r}>"
        return "<function namespace>"


class _FunctionCall:
    __slots__ = ("_instance", "_name", "_namespace")

    _instance: InstanceLike
    _name: str
    _namespace: str

    def __init__(self, instance: InstanceLike, name: str, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._instance._op(
            "call_func",
            name=self._name,
            namespace=self._namespace,
            args=args,
            kwargs=kwargs,
        )

    def __repr__(self) -> str:
        if self._namespace:
            qualified = f"{self._namespace}::{self._name}"
            return f"Function({qualified!r})"
        return f"Function({self._name!r})"


class VariableNamespace:
    """``inst.namespace().variable``: value bindings in one scope."""

    __slots__ = ("_instance", "_namespace")

    _instance: InstanceLike
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self._set(name, value)

    def __getitem__(self, name: Any) -> Any:
        text = _name(name)
        namespace, bare = _split_qualified(text)
        return self._get(bare, namespace=namespace or self._namespace)

    def __setitem__(self, name: Any, value: Any) -> None:
        text = _name(name)
        namespace, bare = _split_qualified(text)
        self._set(bare, value, namespace=namespace or self._namespace)

    def __delitem__(self, name: Any) -> None:
        if not self._is_bound(name):
            raise KeyError(name)
        self._unset(name)

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
            return
        del self[name]

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self._is_bound(name)

    def _get(
        self,
        name: Any,
        default: Any = MISSING,
        *,
        namespace: str | None = None,
    ) -> Any:
        text = _name(name)
        qualified_namespace, bare = _split_qualified(text)
        if qualified_namespace:
            namespace = qualified_namespace
            text = bare
        chosen_namespace = self._namespace if namespace is None else namespace
        try:
            value = self._instance._op(
                "get_var",
                name=text,
                namespace=chosen_namespace,
            )
        except UnboundVariable:
            if default is MISSING:
                raise
            return default
        if isinstance(value, SkillList):
            value._set_location(ListLocation.variable(chosen_namespace, text))
        return value

    def _set(
        self,
        name: Any,
        value: Any,
        *,
        namespace: str | None = None,
    ) -> Any:
        text = _name(name)
        qualified_namespace, bare = _split_qualified(text)
        if qualified_namespace:
            namespace = qualified_namespace
            text = bare
        return self._instance._op(
            "set_var",
            name=text,
            namespace=self._namespace if namespace is None else namespace,
            value=value,
        )

    def _unset(
        self,
        name: Any,
        *,
        namespace: str | None = None,
    ) -> Any:
        text = _name(name)
        qualified_namespace, bare = _split_qualified(text)
        if qualified_namespace:
            namespace = qualified_namespace
            text = bare
        return self._instance._op(
            "unset_var",
            name=text,
            namespace=self._namespace if namespace is None else namespace,
        )

    def _is_bound(self, name: Any) -> bool:
        text = _name(name)
        namespace, bare = _split_qualified(text)
        return bool(
            self._instance._op(
                "is_bound",
                name=bare,
                namespace=namespace or self._namespace,
            )
        )

    def __repr__(self) -> str:
        if self._namespace:
            return f"<variable namespace {self._namespace!r}>"
        return "<variable namespace>"


class SkillNamespace:
    """A SKILL namespace scope; the default namespace is ``IL``."""

    __slots__ = ("_instance", "_name", "_function", "_variable", "_plist", "_dpl")

    _instance: InstanceLike
    _name: str
    _function: FunctionNamespace
    _variable: VariableNamespace
    _plist: PlistNamespace
    _dpl: DPLAccessor

    def __init__(self, instance: InstanceLike, name: str) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_name", str(name) or DEFAULT_NAMESPACE)
        object.__setattr__(
            self,
            "_function",
            FunctionNamespace(instance, namespace=self._name),
        )
        object.__setattr__(
            self,
            "_variable",
            VariableNamespace(instance, namespace=self._name),
        )
        object.__setattr__(
            self,
            "_plist",
            PlistNamespace(instance, namespace=self._name),
        )
        object.__setattr__(
            self,
            "_dpl",
            DPLAccessor(instance, namespace=self._name),
        )

    @property
    def name(self) -> str:
        return self._name

    @property
    def instance(self) -> InstanceLike:
        """返回该命名空间所属的实例。"""
        return self._instance

    @property
    def function(self) -> FunctionNamespace:
        return self._function

    @property
    def func(self) -> FunctionNamespace:
        """``function`` 的短别名，方便在交互环境里少敲几个字符。"""
        return self._function

    @property
    def variable(self) -> VariableNamespace:
        return self._variable

    @property
    def var(self) -> VariableNamespace:
        """``variable`` 的短别名，与 ``func`` 保持一致的命名手感。"""
        return self._variable

    @property
    def plist(self) -> PlistNamespace:
        return self._plist

    @property
    def dpl(self) -> DPLAccessor:
        return self._dpl

    def _exists(self) -> bool:
        if self._name == DEFAULT_NAMESPACE:
            return True
        return bool(self._instance._op("namespace_get", name=self._name))

    def __repr__(self) -> str:
        if self._name == DEFAULT_NAMESPACE:
            return f"<default namespace {DEFAULT_NAMESPACE}>"
        return f"SkillNamespace({self._name!r})"


class NamespaceCollection:
    """``inst.namespace``: default/named namespace lookup with caching."""

    __slots__ = ("_instance", "_cache")

    _instance: InstanceLike
    _cache: dict[str, SkillNamespace]

    def __init__(self, instance: InstanceLike) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_cache", {})

    def _lookup(self, name: Any) -> SkillNamespace:
        key = DEFAULT_NAMESPACE if name is None else (str(name) or DEFAULT_NAMESPACE)
        with _instance_guard(self._instance):
            cache = object.__getattribute__(self, "_cache")
            found = cache.get(key)
            if found is not None:
                return found
            if key != DEFAULT_NAMESPACE and not self._instance._op("namespace_get", name=key):
                raise NamespaceNotFound(f"namespace not found: {key}")
            namespace = SkillNamespace(self._instance, key)
            cache[key] = namespace
            return namespace

    def _get(self, name: Any, default: Any = MISSING) -> SkillNamespace | Any:
        try:
            return self._lookup(name)
        except NamespaceNotFound:
            if default is MISSING:
                raise
            return default

    def _exists(self, name: Any) -> bool:
        key = DEFAULT_NAMESPACE if name is None else (str(name) or DEFAULT_NAMESPACE)
        if key == DEFAULT_NAMESPACE:
            return True
        with _instance_guard(self._instance):
            return bool(self._instance._op("namespace_get", name=key))

    def _refresh(self) -> Self:
        with _instance_guard(self._instance):
            object.__getattribute__(self, "_cache").clear()
        return self

    def __getattr__(self, name: str) -> SkillNamespace:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._lookup(name)
        except NamespaceNotFound as exc:
            raise AttributeError(str(exc)) from exc

    def __call__(self, name: Any = None) -> SkillNamespace:
        return self._lookup(name)

    def __getitem__(self, name: Any) -> SkillNamespace:
        return self._lookup(name)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self._exists(name)

    def __repr__(self) -> str:
        return "<namespace collection>"
