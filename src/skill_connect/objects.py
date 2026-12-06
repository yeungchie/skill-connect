"""Python views over live SKILL objects and symbol plists."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from typing import Any, Self

from ._interfaces import InstanceLike
from .errors import DPLFormatError, NamespaceNotFound, SkillError, UnboundVariable
from .refs import ListLocation, SkillList, Symbol, WireRef, _finalize_release

MISSING = object()


def _instance_guard(instance: InstanceLike) -> AbstractContextManager[Any]:
    """Instance 有锁时使用它；测试替身没有锁时退化为空上下文。"""

    lock = getattr(instance, "_lock", None)
    return lock if lock is not None else nullcontext()


def _name(value: Any) -> str:
    if isinstance(value, str):
        return str(value)
    raise TypeError("name must be a string or Symbol")


def _as_symbol(value: Any) -> Symbol:
    return value if isinstance(value, Symbol) else Symbol(str(value))


def _split_qualified(name: str) -> tuple[str, str]:
    """Split ``namespace::name`` / ``namespace:::name`` into its two parts."""

    for marker in (":::", "::"):
        if marker in name:
            namespace, _, bare = name.rpartition(marker)
            if namespace and bare:
                return namespace, bare
    return "", name


class SkillObject:
    """A live object held by the CIW.

    Public SKILL attributes are reached with ``obj.name`` or ``obj["name"]``;
    proxy operations live under ``obj.__skill__`` and ``obj.__db__`` so they
    never shadow an attribute with the same name.  ``funobj`` and ``symbol``
    references are callable with ``obj(...)``.
    """

    __slots__ = (
        "_instance",
        "_ref_id",
        "_kind",
        "_skill_class",
        "_repr",
        "_repr_live",
        "_skill",
        "_db",
        "_method_parent",
        "_method_name",
        "_finalizer",
        "__weakref__",
    )

    # 槽位只存在于实例上，__init__ 又用 object.__setattr__ 绕过本类的写入拦截；
    # 类级注解不产生类属性，既能和 __slots__ 共存，又能让类型检查器知道字段类型。
    _instance: InstanceLike
    _ref_id: str
    _kind: str
    _skill_class: str | None
    _repr: str
    _repr_live: bool
    _skill: "_SkillView"
    _db: "_DbView"
    _method_parent: Self | None
    _method_name: str | None
    _finalizer: Any

    def __init__(self, instance: InstanceLike, wire: WireRef) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_ref_id", wire.ref_id)
        object.__setattr__(self, "_kind", wire.kind)
        object.__setattr__(self, "_skill_class", wire.skill_class)
        object.__setattr__(self, "_repr", wire.repr)
        object.__setattr__(self, "_repr_live", wire.repr_live)
        object.__setattr__(self, "_skill", _SkillView(self))
        object.__setattr__(self, "_db", _DbView(self))
        object.__setattr__(self, "_method_parent", None)
        object.__setattr__(self, "_method_name", None)
        # 对象视图持有远端槽位；引用归零时按批归还，避免百万级对象逐条发消息。
        object.__setattr__(
            self,
            "_finalizer",
            _finalize_release(self, instance, wire.ref_id),
        )

    def release(self) -> None:
        """立即归还远端引用；之后继续使用会得到 REF_INVALID。"""

        finalizer = self._finalizer
        if finalizer is None:
            return
        object.__setattr__(self, "_finalizer", None)
        finalizer.detach()
        self._instance._release(self._ref_id, flush=True)

    def _remember_live(self, value: str) -> None:
        # 实时 printself 与快照不同，说明对象表示会随状态变化：更新回退快照并转为动态。
        if value != self._repr:
            object.__setattr__(self, "_repr", value)
            object.__setattr__(self, "_repr_live", True)

    @property
    def __skill__(self) -> "_SkillView":
        return self._skill

    @property
    def __db__(self) -> "_DbView":
        return self._db

    def _op(self, op: str, **kwargs: Any) -> Any:
        return self._instance._op(op, ref=self._ref_id, **kwargs)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._skill.get(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            raise AttributeError(f"{name!r} is reserved; use obj[{name!r}]")
        self._skill.set(name, value)

    def __getitem__(self, name: Any) -> Any:
        return self._skill.get(_name(name))

    def __setitem__(self, name: Any, value: Any) -> None:
        self._skill.set(_name(name), value)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self._method_parent is not None and self._method_name is not None:
            # 通过属性拿到的 funobj 优先走 obj->method(...)；
            # 这条路径只依赖已有的 call op，不要求服务端支持 funcall。
            return self._method_parent.__skill__.call(self._method_name, *args, **kwargs)
        if self._skill_class not in {"funobj", "symbol"}:
            raise TypeError(f"{self!r} is not callable")
        return self._op("funcall", args=args, kwargs=kwargs)

    def __iter__(self) -> Iterator[Symbol]:
        return iter(self._skill.attributes())

    def __len__(self) -> int:
        return len(self._skill.attributes())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self._skill.has(name)

    def __dir__(self) -> list[str]:
        # IPython 的 TAB 补全基于 dir()；把 SKILL 侧 ->? 的属性并进来。
        # queue=False：实例忙时立即放弃，不能让补全排进 job 队列卡住 REPL。
        names = set(object.__dir__(self))
        try:
            attributes = self._skill.attributes(queue=False, timeout=2.0)
        except Exception:
            # 实例忙、连接断开或对象不支持 ->? 时，至少保留 Python 自身成员。
            return sorted(names)
        # 下划线属性只能 obj["_a"] 访问，补全成 obj._a 会误导用户。
        names.update(str(item) for item in attributes if not str(item).startswith("_"))
        return sorted(names)

    def __repr__(self) -> str:
        label = self._skill_class or self._kind or "object"
        # $ref 创建时 %A 与 %N 相同，说明当前生效的是旧式表示，快照不会变化。
        if not self._repr_live:
            if self._repr:
                return f"<SkillObject {label}; {self._repr!r}>"
            return f"<SkillObject {label}>"
        # 动态对象优先取实时 printself；实例忙、断开或超时时退回 %A 快照。
        try:
            live = self.__skill__.printself(queue=False, timeout=1.0)
        except Exception:
            live = None
        if live:
            return f"<SkillObject {label}; {live!r}>"
        if self._repr:
            return f"<SkillObject {label}; {self._repr!r}*>"
        return f"<SkillObject {label}>"

    def __wire__(self) -> dict[str, Any]:
        return {"$ref": self._ref_id, "kind": self._kind, "type": self._skill_class}


class _SkillView:
    """``obj->`` accessors; none of these names can shadow a SKILL attribute."""

    __slots__ = ("_obj", "_names")

    _obj: SkillObject
    _names: list[Symbol] | None

    def __init__(self, obj: SkillObject) -> None:
        object.__setattr__(self, "_obj", obj)
        object.__setattr__(self, "_names", None)

    def attributes(self, *, queue: bool = True, timeout: float = 30.0) -> list[Symbol]:
        names = self._names
        if names is None:
            raw = self._obj._op("attrs", queue=queue, timeout=timeout) or []
            # 先落到局部变量再回写：object.__setattr__ 对类型检查器不可见，
            # 直接返回 self._names 会被当作仍可能为 None。
            names = [_as_symbol(item) for item in raw]
            object.__setattr__(self, "_names", names)
        return list(names)

    def keys(self) -> list[Symbol]:
        return self.attributes()

    def has(self, name: Any) -> bool:
        wanted = str(name)
        return any(str(item) == wanted for item in self.attributes())

    def get(self, name: Any) -> Any:
        text = str(name)
        value = self._obj._op("attr_get", name=text)
        if isinstance(value, SkillList):
            value._set_location(ListLocation.attr(self._obj._ref_id, text))
            value._set_parent(self._obj)
        if isinstance(value, SkillObject) and value._skill_class == "funobj":
            object.__setattr__(value, "_method_parent", self._obj)
            object.__setattr__(value, "_method_name", text)
        return value

    def set(self, name: Any, value: Any) -> Any:
        return self._obj._op("attr_set", name=str(name), value=value)

    def call(self, name: Any, *args: Any, **kwargs: Any) -> Any:
        return self._obj._op("call", name=str(name), args=args, kwargs=kwargs)

    def printself(self, *, queue: bool = False, timeout: float = 1.0) -> str | None:
        """Call SKILL ``printself`` now and refresh the snapshot if it changed."""

        value = self._obj._instance._op(
            "call_func",
            name="printself",
            args=(self._obj,),
            kwargs={},
            queue=queue,
            timeout=timeout,
            response_timeout=timeout + 1.0,
        )
        if isinstance(value, str):
            self._obj._remember_live(value)
            return value
        return None

    def attribute_pairs(self) -> list[tuple[Symbol, Any]]:
        raw = self._obj._op("items")
        if not raw:
            return []
        if (
            isinstance(raw, list)
            and raw
            and all(isinstance(item, list) and len(item) == 2 for item in raw)
        ):
            pairs = [(item[0], item[1]) for item in raw]
        else:
            flat = raw[0] if isinstance(raw, list) and len(raw) == 1 else raw
            if not isinstance(flat, list):
                return []
            pairs = [(flat[index], flat[index + 1]) for index in range(0, len(flat) - 1, 2)]
        result: list[tuple[Symbol, Any]] = []
        for key, value in pairs:
            if isinstance(value, SkillList):
                value._set_location(ListLocation.attr(self._obj._ref_id, str(key)))
                value._set_parent(self._obj)
            result.append((_as_symbol(key), value))
        return result

    def items(self) -> list[tuple[Symbol, Any]]:
        return self.attribute_pairs()

    def to_dict(self) -> dict[str, Any]:
        return {str(key): value for key, value in self.attribute_pairs()}

    def refresh(self) -> Self:
        object.__setattr__(self, "_names", None)
        return self

    def release(self) -> None:
        self._obj.release()

    def __repr__(self) -> str:
        label = self._obj._skill_class or self._obj._kind or "object"
        return f"<__skill__ {label}>"


class _DbView:
    """``obj~>`` accessors."""

    __slots__ = ("_obj",)

    _obj: SkillObject

    def __init__(self, obj: SkillObject) -> None:
        object.__setattr__(self, "_obj", obj)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            raise AttributeError(f"{name!r} is reserved")
        self._obj._op("db_set", name=name, value=value)

    def __getitem__(self, name: Any) -> Any:
        return self._get(_name(name))

    def _get(self, name: str) -> Any:
        value = self._obj._op("db_get", name=name)
        if isinstance(value, SkillList):
            value._set_location(ListLocation.attr(self._obj._ref_id, name, db=True))
            value._set_parent(self._obj)
        return value

    def __setitem__(self, name: Any, value: Any) -> None:
        self._obj._op("db_set", name=_name(name), value=value)

    def __repr__(self) -> str:
        label = self._obj._skill_class or self._obj._kind or "object"
        return f"<__db__ {label}>"


class FunctionNamespace:
    """``inst.namespace().function``: exact SKILL names, no snake/camel conversion."""

    __slots__ = ("_instance", "_cache", "_namespace")

    _instance: InstanceLike
    _cache: dict[str, list[Symbol]]
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_cache", {})
        object.__setattr__(self, "_namespace", str(namespace))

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

    def _names(self, pattern: str = "") -> list[Symbol]:
        if self._namespace:
            return []
        key = str(pattern)
        with _instance_guard(self._instance):
            cache = object.__getattribute__(self, "_cache")
            if key not in cache:
                try:
                    raw = self._instance._op("list_functions", name=key)
                except SkillError:
                    raw = []
                cache[key] = [_as_symbol(item) for item in (raw or [])]
            return list(cache[key])

    def _refresh(self) -> Self:
        with _instance_guard(self._instance):
            object.__getattribute__(self, "_cache").clear()
        return self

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
        object.__setattr__(self, "_namespace", str(namespace))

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

    __slots__ = ("_instance", "_cache", "_namespace")

    _instance: InstanceLike
    _cache: dict[str, list[Symbol]]
    _namespace: str

    def __init__(self, instance: InstanceLike, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_cache", {})
        object.__setattr__(self, "_namespace", str(namespace))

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

    def _names(self, pattern: str = "") -> list[Symbol]:
        if self._namespace:
            return []
        key = str(pattern)
        with _instance_guard(self._instance):
            cache = object.__getattribute__(self, "_cache")
            if key not in cache:
                try:
                    raw = self._instance._op("list_variables", name=key)
                except SkillError:
                    raw = []
                cache[key] = [_as_symbol(item) for item in (raw or [])]
            return list(cache[key])

    def _refresh(self) -> Self:
        with _instance_guard(self._instance):
            object.__getattribute__(self, "_cache").clear()
        return self

    def __repr__(self) -> str:
        if self._namespace:
            return f"<variable namespace {self._namespace!r}>"
        return "<variable namespace>"


class SkillPlist:
    """Live mapping over a symbol plist."""

    __slots__ = ("_instance", "_symbol", "_namespace")

    _instance: InstanceLike
    _symbol: str
    _namespace: str

    def __init__(self, instance: InstanceLike, symbol: str, namespace: str = "") -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_symbol", str(symbol))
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
        object.__setattr__(self, "_namespace", str(namespace))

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


class SkillNamespace:
    """A SKILL namespace scope; the empty name is the global scope."""

    __slots__ = ("_instance", "_name", "_function", "_variable", "_plist", "_dpl")

    _instance: InstanceLike
    _name: str
    _function: FunctionNamespace
    _variable: VariableNamespace
    _plist: PlistNamespace
    _dpl: DPLAccessor

    def __init__(self, instance: InstanceLike, name: str) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_name", str(name))
        object.__setattr__(
            self,
            "_function",
            FunctionNamespace(instance, namespace=name),
        )
        object.__setattr__(
            self,
            "_variable",
            VariableNamespace(instance, namespace=name),
        )
        object.__setattr__(
            self,
            "_plist",
            PlistNamespace(instance, namespace=name),
        )
        object.__setattr__(
            self,
            "_dpl",
            DPLAccessor(instance, namespace=name),
        )

    @property
    def name(self) -> str:
        return self._name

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
        if not self._name:
            return True
        return bool(self._instance._op("namespace_get", name=self._name))

    def __repr__(self) -> str:
        if not self._name:
            return "<global namespace>"
        return f"SkillNamespace({self._name!r})"


class NamespaceCollection:
    """``inst.namespace``: global/named namespace lookup with caching."""

    __slots__ = ("_instance", "_cache")

    _instance: InstanceLike
    _cache: dict[str, SkillNamespace]

    def __init__(self, instance: InstanceLike) -> None:
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_cache", {})

    def _lookup(self, name: Any) -> SkillNamespace:
        key = "" if name is None else str(name)
        with _instance_guard(self._instance):
            cache = object.__getattribute__(self, "_cache")
            found = cache.get(key)
            if found is not None:
                return found
            if key and not self._instance._op("namespace_get", name=key):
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
        key = "" if name is None else str(name)
        if not key:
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
