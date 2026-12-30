"""Python views over live SKILL objects."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .._internal.interfaces import InstanceLike
from ._common import _as_symbol, _finalize_release, _name, _ref_skill_expr
from .list import ListLocation, SkillList
from .wire import Symbol, WireRef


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
    _skill: _SkillView
    _db: _DbView
    _method_parent: SkillObject | None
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

    def _release_now(self) -> None:
        """立即归还远端引用；之后继续使用会得到 REF_INVALID。"""

        finalizer = self._finalizer
        if finalizer is None:
            return
        object.__setattr__(self, "_finalizer", None)
        finalizer.detach()
        self._instance._release(self._ref_id, flush=True)

    def __enter__(self) -> SkillObject:
        return self

    def __exit__(self, *exc: object) -> None:
        self._release_now()

    def _remember_live(self, value: str) -> None:
        # 实时 printself 与快照不同，说明对象表示会随状态变化：更新回退快照并转为动态。
        if value != self._repr:
            object.__setattr__(self, "_repr", value)
            object.__setattr__(self, "_repr_live", True)

    @property
    def __skill__(self) -> _SkillView:
        return self._skill

    @property
    def __db__(self) -> _DbView:
        return self._db

    def _op(self, op: str, **kwargs: Any) -> Any:
        return self._instance._op(op, ref=self._ref_id, **kwargs)

    def __skill_expr__(self) -> str:
        """Return a SKILL expression that resolves this live object."""

        return _ref_skill_expr(self._ref_id)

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

    def attributes(
        self,
        *,
        queue: bool = True,
        timeout: float | None = None,
    ) -> list[Symbol]:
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

    def refresh(self) -> _SkillView:
        object.__setattr__(self, "_names", None)
        return self

    def release(self) -> None:
        self._obj._release_now()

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
