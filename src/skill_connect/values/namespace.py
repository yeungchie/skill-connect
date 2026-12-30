"""SKILL namespace and function/variable accessors."""

from __future__ import annotations

import contextlib
import re
from typing import TYPE_CHECKING, Any

from .._internal.interfaces import InstanceLike
from ..errors import BusyError, NamespaceNotFound, ProtocolError, SkillTimeout, UnboundVariable
from ._common import (
    DEFAULT_NAMESPACE,
    MISSING,
    _bound_name,
    _instance_guard,
    _qualified_symbol_expr,
)
from .dpl import DPLAccessor
from .form import SkillForm, build_call_form
from .list import ListLocation, SkillList
from .plist import PlistNamespace

if TYPE_CHECKING:
    from ..client.instance import Instance


class _ReadOnlyAttribute:
    """只读属性描述符。

    IPython 的 guarded_eval 会拒绝 property 链式求值；普通描述符可正常访问，
    同时保持只读语义。
    """

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        object.__setattr__(self, "_name", name)

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self
        return getattr(instance, object.__getattribute__(self, "_name"))


def _readonly(name: str) -> Any:
    return _ReadOnlyAttribute(name)


class FunctionNamespace:
    """``inst.namespace().function``: exact SKILL names, no snake/camel conversion."""

    __slots__ = ("_instance", "_namespace", "_calls")

    _instance: InstanceLike
    _namespace: str
    _calls: dict[str, FunctionCall]

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)
        object.__setattr__(self, "_calls", {})

    def _call_locked(self, text: str) -> FunctionCall:
        calls = object.__getattribute__(self, "_calls")
        call = calls.get(text)
        if call is None:
            call = FunctionCall(self._instance, text, namespace=self._namespace)
            calls[text] = call
        return call

    def _call(self, name: Any) -> FunctionCall:
        text = _bound_name(name)
        with _instance_guard(self._instance):
            return self._call_locked(text)

    def _calls_for(self, names: list[str]) -> tuple[FunctionCall, ...]:
        with _instance_guard(self._instance):
            return tuple(self._call_locked(name) for name in names)

    def __getattr__(self, name: str) -> FunctionCall:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._call(name)

    def __getitem__(self, name: Any) -> FunctionCall:
        return self._call(name)

    def __dir__(self) -> list[str]:
        names = set(object.__dir__(self))
        if self._namespace == DEFAULT_NAMESPACE:
            loader = getattr(self._instance, "_load_official_functions", None)
            if loader is not None:
                with contextlib.suppress(Exception):
                    loader()
            names.update(getattr(self._instance, "_official_functions", ()) or ())
        return sorted(names)

    def __repr__(self) -> str:
        if self._namespace:
            return f"<function namespace {self._namespace!r}>"
        return "<function namespace>"


class FunctionCall:
    __slots__ = ("_instance", "_name", "_namespace", "_doc")

    _instance: InstanceLike
    _name: str
    _namespace: str
    _doc: Any

    def __init__(self, instance: InstanceLike, name: str, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_namespace", str(namespace) or DEFAULT_NAMESPACE)
        object.__setattr__(self, "_doc", MISSING)

    @property
    def __doc__(self) -> str | None:
        """按需查询 cdsFinder 文档；忙或超时不缓存，下次访问重试。"""

        try:
            return self.document()
        except (BusyError, SkillTimeout):
            return None

    def document(self, *, timeout: float = 10.0) -> str | None:
        """Return cdsFinder documentation, raising when the query is unavailable.

        ``None`` means the query succeeded and confirmed there is no
        documentation. A successful result is cached; busy/timeout failures
        propagate and are not cached.
        """

        with _instance_guard(self._instance):
            cached = self._doc
            if cached is not MISSING:
                return cached
            text = self._instance._op(
                "function_help",
                name=self._name,
                namespace=self._namespace,
                queue=False,
                timeout=timeout,
            )
            doc = (text.strip() or None) if isinstance(text, str) else None
            self._doc = doc
            return doc

    def help(self) -> str | None:
        """Return the cached cdsFinder documentation for this function."""

        return self.__doc__

    def describe(self) -> str | None:
        """Return the captured SKILL ``describe`` output for this function."""

        with _instance_guard(self._instance):
            text = self._instance._op(
                "function_describe",
                name=self._name,
                namespace=self._namespace,
                queue=False,
                timeout=10.0,
            )
        return (text.strip() or None) if isinstance(text, str) else None

    def arglist(self) -> tuple[Any, ...]:
        """Return the SKILL argument list for this function."""

        with _instance_guard(self._instance):
            value = self._instance._op(
                "function_arglist",
                name=self._name,
                namespace=self._namespace,
                queue=False,
                timeout=10.0,
            )
        if not isinstance(value, (list, tuple)):
            raise ProtocolError("server returned an invalid argument list")
        return tuple(value)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if any(isinstance(arg, SkillForm) for arg in args) or any(
            isinstance(value, SkillForm) for value in kwargs.values()
        ):
            form = self.form(*args, **kwargs)
            return self._instance._op("call_form", form=form.__skill_expr__())
        return self._instance._op(
            "call_func",
            name=self._name,
            namespace=self._namespace,
            args=args,
            kwargs=kwargs,
        )

    def form(self, *args: Any, **kwargs: Any) -> SkillForm:
        """Build an unevaluated SKILL call form without executing it."""

        return build_call_form(self._namespace, self._name, args, kwargs)

    def __skill_expr__(self) -> str:
        """Return a SKILL expression denoting this function symbol."""

        return _qualified_symbol_expr(self._namespace, self._name)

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
        return self._get(name)

    def __setitem__(self, name: Any, value: Any) -> None:
        self._set(name, value)

    def __delitem__(self, name: Any) -> None:
        try:
            self._unset(name)
        except UnboundVariable as exc:
            raise KeyError(name) from exc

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
    ) -> Any:
        text = _bound_name(name)
        try:
            value = self._instance._op(
                "get_var",
                name=text,
                namespace=self._namespace,
            )
        except UnboundVariable:
            if default is MISSING:
                raise
            return default
        if isinstance(value, SkillList):
            value._set_location(ListLocation.variable(self._namespace, text))
        return value

    def _set(
        self,
        name: Any,
        value: Any,
    ) -> Any:
        text = _bound_name(name)
        return self._instance._op(
            "set_var",
            name=text,
            namespace=self._namespace,
            value=value,
        )

    def _unset(
        self,
        name: Any,
    ) -> Any:
        text = _bound_name(name)
        return self._instance._op(
            "unset_var",
            name=text,
            namespace=self._namespace,
        )

    def _is_bound(self, name: Any) -> bool:
        text = _bound_name(name)
        return bool(
            self._instance._op(
                "is_bound",
                name=text,
                namespace=self._namespace,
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

    name: str = _readonly("_name")
    instance: Instance = _readonly("_instance")
    function: FunctionNamespace = _readonly("_function")
    func: FunctionNamespace = _readonly("_function")
    variable: VariableNamespace = _readonly("_variable")
    var: VariableNamespace = _readonly("_variable")
    plist: PlistNamespace = _readonly("_plist")
    dpl: DPLAccessor = _readonly("_dpl")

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

    def _exists(self) -> bool:
        if self._name == DEFAULT_NAMESPACE:
            return True
        return bool(self._instance._op("namespace_get", name=self._name))

    def search_functions(self, pattern: str = "") -> tuple[FunctionCall, ...]:
        """Search the cached official IL function names with a regular expression."""

        if self._name != DEFAULT_NAMESPACE:
            raise ValueError("search_functions is only available in the default IL namespace")
        if not isinstance(pattern, str):
            raise TypeError("pattern must be a string")
        regex = re.compile(pattern)
        loader = getattr(self._instance, "_load_official_functions", None)
        if callable(loader):
            names = loader() or ()
        else:
            names = getattr(self._instance, "_official_functions", None) or ()
        matches = sorted({name for name in names if regex.search(name)})
        return self._function._calls_for(matches)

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
