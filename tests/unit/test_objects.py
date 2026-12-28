import inspect
import math
import re

import pytest

from skill_connect.errors import (
    BusyError,
    DPLFormatError,
    NamespaceNotFound,
    ProtocolError,
    SessionGone,
    SkillError,
    SkillTimeout,
    TransportError,
    UnboundVariable,
)
from skill_connect.values import (
    DPL,
    BoundSymbol,
    DPLAccessor,
    FunctionCall,
    FunctionNamespace,
    ListLocation,
    NamespaceCollection,
    PlistNamespace,
    SkillForm,
    SkillList,
    SkillNamespace,
    SkillObject,
    SkillPlist,
    SkillTable,
    Symbol,
    VariableNamespace,
    WireRef,
    key_identity,
    skill_expr,
)


def _dpl_key(value):
    return value if isinstance(value, Symbol) else Symbol(str(value))


class FakeInstance:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.attrs: dict[str, object] = {
            "cellName": "top",
            "_a": 1,
            "attributes": "attr-value",
        }
        self.variables = {"x": 3}
        self.tables: dict[str, dict] = {}
        self.table_defaults: dict[str, object] = {}
        self.previews: dict[str, str] = {}
        self.dpls: dict[str, list] = {}
        self.plist = [Symbol("y"), 20, Symbol("x"), 10]
        self.released: str | None = None
        self.fail_printself = False
        self.printself_value = "fake printself"
        self.help_docs: dict[str, str] = {}
        self.describe_docs: dict[str, str] = {}
        self.arglists: dict[str, object] = {}
        self.help_errors: list[Exception | None] = []

    def _op(self, op: str, **kwargs):
        self.calls.append((op, kwargs))
        namespace = kwargs.get("namespace", "")
        if op == "attr_get":
            return self.attrs.get(kwargs["name"], [])
        if op == "attr_set":
            self.attrs[kwargs["name"]] = kwargs["value"]
            return True
        if op == "attrs":
            return [Symbol(name) for name in self.attrs]
        if op == "items":
            return [[Symbol("cellName"), "top", Symbol("_a"), 1]]
        if op == "db_get":
            return "db:" + kwargs["name"]
        if op == "db_set":
            return True
        if op == "call":
            return ("call", kwargs["name"], kwargs["args"])
        if op == "function_help":
            if self.help_errors:
                error = self.help_errors.pop(0)
                if error is not None:
                    raise error
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            return self.help_docs.get(key, "")
        if op == "function_describe":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            return self.describe_docs.get(key, "")
        if op == "function_arglist":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            return self.arglists.get(key, [])
        if op == "call_func":
            if kwargs["name"] == "printself":
                if self.fail_printself:
                    raise SkillError("printself failed")
                return self.printself_value
            name = kwargs["name"]
            if namespace and namespace != "IL":
                name = f"{namespace}::{name}"
            return ("func", name, kwargs["args"], kwargs["kwargs"])
        if op == "call_form":
            return ("form", kwargs["form"])
        if op == "funcall":
            target = kwargs.get("value")
            if target is None:
                target = kwargs.get("ref", "")
            return ("funcall", str(target), kwargs["args"], kwargs["kwargs"])
        if op == "namespace_get":
            return kwargs["name"] in {"IL", "ycGeom", "ycJson"}
        if op == "get_var":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            if key not in self.variables:
                raise UnboundVariable("unbound")
            return self.variables[key]
        if op == "set_var":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            self.variables[key] = kwargs["value"]
            return True
        if op == "unset_var":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            if key not in self.variables:
                raise UnboundVariable("unbound")
            self.variables.pop(key)
            return True
        if op == "is_bound":
            key = (
                f"{namespace}::{kwargs['name']}"
                if namespace and namespace != "IL"
                else kwargs["name"]
            )
            return key in self.variables
        if op == "plist_get":
            return self.plist
        if op == "plist_set":
            key, value = kwargs["args"]
            wanted = str(key)
            for index in range(0, len(self.plist) - 1, 2):
                if str(self.plist[index]) == wanted:
                    self.plist[index + 1] = value
                    return True
            self.plist.extend([Symbol(wanted), value])
            return True
        if op == "plist_del":
            wanted = str(kwargs["args"][0])
            for index in range(0, len(self.plist) - 1, 2):
                if str(self.plist[index]) == wanted:
                    del self.plist[index : index + 2]
                    return True
            return False
        if op.startswith("dpl_"):
            name = kwargs.get("name", "")
            value = self.dpls.get(name)
            if op == "dpl_check":
                if value is None:
                    raise UnboundVariable("unbound")
                if not isinstance(value, list) or len(value) % 2 == 0:
                    raise DPLFormatError("not a DPL")
                return True
            if value is None or not isinstance(value, list) or len(value) % 2 == 0:
                raise DPLFormatError("not a DPL")
            args = kwargs.get("args", ())
            if op == "dpl_get":
                for index in range(1, len(value) - 1, 2):
                    if value[index] == args[0]:
                        return [True, value[index + 1]]
                return []
            if op == "dpl_set":
                key, new_value = args
                key = _dpl_key(key)
                for index in range(1, len(value) - 1, 2):
                    if value[index] == key:
                        value[index + 1] = new_value
                        return True
                value[1:1] = [key, new_value]
                return True
            if op == "dpl_del":
                key = _dpl_key(args[0])
                for index in range(1, len(value) - 1, 2):
                    if value[index] == key:
                        del value[index : index + 2]
                        return True
                return False
            if op == "dpl_has":
                key = _dpl_key(args[0])
                return any(value[index] == key for index in range(1, len(value) - 1, 2))
            if op == "dpl_len":
                return (len(value) - 1) // 2
            if op == "dpl_keys":
                return list(value[1::2])
            if op == "dpl_items":
                return [[value[index], value[index + 1]] for index in range(1, len(value) - 1, 2)]
            if op == "dpl_head":
                return value[0]
            if op == "dpl_list":
                return list(value)
        if op == "preview":
            return self.previews.get(kwargs.get("ref", ""), "nil")
        if op.startswith("table_"):
            table = self.tables[kwargs["ref"]]
            args = kwargs.get("args", ())
            if op == "table_get":
                key = args[0]
                return [True, table[key]] if key in table else []
            if op == "table_read":
                return table.get(args[0], self.table_defaults.get(kwargs["ref"], []))
            if op == "table_set":
                table[args[0]] = args[1]
                return True
            if op == "table_del":
                if args[0] not in table:
                    return False
                table.pop(args[0])
                return True
            if op == "table_has":
                return args[0] in table
            if op == "table_len":
                return len(table)
            if op == "table_keys":
                return list(table)
            if op == "table_items":
                return [[key, value] for key, value in table.items()]
        raise AssertionError(op)

    def _release(self, ref_id: str, *, flush: bool = False) -> None:
        self.released = ref_id


def _object(instance: FakeInstance) -> SkillObject:
    return SkillObject(instance, WireRef("r_1", "db", "dbObject"))


def test_skill_object_dot_and_index_are_equivalent() -> None:
    instance = FakeInstance()
    obj = _object(instance)
    assert obj.cellName == "top"
    assert obj["cellName"] == "top"
    obj.cellName = "new"
    assert instance.attrs["cellName"] == "new"
    obj["cellName"] = "newer"
    assert instance.attrs["cellName"] == "newer"


def test_skill_object_reserved_names_and_skill_named_attributes() -> None:
    instance = FakeInstance()
    obj = _object(instance)
    assert obj["_a"] == 1
    with pytest.raises(AttributeError):
        assert obj._a is not None
    assert obj.attributes == "attr-value"
    assert obj["attributes"] == "attr-value"


def test_skill_object_dir_lists_remote_attributes() -> None:
    instance = FakeInstance()
    obj = _object(instance)

    names = dir(obj)

    assert "cellName" in names
    assert "attributes" in names
    assert "_a" not in names
    assert "__skill__" in names
    assert [op for op, _ in instance.calls].count("attrs") == 1
    dir(obj)
    assert [op for op, _ in instance.calls].count("attrs") == 1


def test_skill_object_dir_survives_attribute_lookup_failure() -> None:
    instance = FakeInstance()
    obj = _object(instance)

    def fail_attrs(op: str, **kwargs):
        if op == "attrs":
            raise RuntimeError("instance is busy")
        return FakeInstance._op(instance, op, **kwargs)

    instance._op = fail_attrs
    assert "__skill__" in dir(obj)


def test_skill_object_proxy_operations() -> None:
    instance = FakeInstance()
    obj = _object(instance)
    assert repr(obj) == "<SkillObject dbObject; 'fake printself'>"
    assert "r_1" not in repr(obj.__skill__)
    assert "r_1" not in repr(obj.__db__)
    assert obj.__skill__.attributes() == [
        Symbol("cellName"),
        Symbol("_a"),
        Symbol("attributes"),
    ]
    assert obj.__skill__.has("cellName") is True
    assert obj.__skill__.has("missing") is False
    assert obj.__skill__.get("_a") == 1
    assert obj.__skill__.set("_a", 9) is True
    assert instance.attrs["_a"] == 9
    assert obj.__skill__.call("distanceTo", obj, 2) == ("call", "distanceTo", (obj, 2))
    assert obj.__skill__.printself() == "fake printself"
    assert obj.__skill__.items() == [(Symbol("cellName"), "top"), (Symbol("_a"), 1)]
    assert obj.__skill__.to_dict() == {"cellName": "top", "_a": 1}
    assert len(obj) == 3
    assert list(obj) == [Symbol("cellName"), Symbol("_a"), Symbol("attributes")]
    assert "cellName" in obj
    assert obj.__db__.lpp == "db:lpp"
    obj.__db__.lpp = "x"
    assert instance.calls[-1][0] == "db_set"
    obj.__skill__.release()
    assert instance.released == "r_1"


def test_skill_object_funobj_is_callable() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "other", "funobj", "funobj@0x1"))

    assert obj() == ("funcall", "r_1", (), {})
    assert obj(1, flag=True) == ("funcall", "r_1", (1,), {"flag": True})


def test_funobj_from_attribute_uses_parent_call() -> None:
    instance = FakeInstance()
    obj = _object(instance)
    method = SkillObject(instance, WireRef("r_2", "other", "funobj", "funobj@0x2"))
    instance.attrs["name"] = method

    assert obj.name() == ("call", "name", ())
    assert instance.calls[-1][0] == "call"
    assert instance.calls[-1][1]["ref"] == "r_1"


def test_skill_object_repr_uses_live_printself() -> None:
    instance = FakeInstance()
    obj = SkillObject(
        instance,
        WireRef("r_1", "other", "ycPathLib::Path", 'ycPathLib::Path("xxx")'),
    )

    assert repr(obj) == "<SkillObject ycPathLib::Path; 'fake printself'>"


def test_skill_object_repr_marks_snapshot_fallback() -> None:
    instance = FakeInstance()
    instance.fail_printself = True
    obj = SkillObject(
        instance,
        WireRef("r_1", "other", "ycPathLib::Path", 'ycPathLib::Path("xxx")'),
    )

    assert repr(obj) == "<SkillObject ycPathLib::Path; 'ycPathLib::Path(\"xxx\")'*>"


def test_skill_object_repr_static_snapshot_skips_remote_call() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "db", "dbObject", "db:0x1", False))

    assert repr(obj) == "<SkillObject dbObject; 'db:0x1'>"
    assert not any(op == "call_func" for op, _ in instance.calls)


def test_skill_object_repr_refreshes_snapshot_after_change() -> None:
    instance = FakeInstance()
    obj = SkillObject(
        instance,
        WireRef("r_1", "other", "ycPathLib::Path", 'ycPathLib::Path("old")'),
    )

    instance.printself_value = 'ycPathLib::Path("new")'
    assert repr(obj) == "<SkillObject ycPathLib::Path; 'ycPathLib::Path(\"new\")'>"

    # 实时调用失败后应回退到刚刷新过的快照，而不是创建时的旧值。
    instance.fail_printself = True
    assert repr(obj) == "<SkillObject ycPathLib::Path; 'ycPathLib::Path(\"new\")'*>"


def test_skill_object_printself_promotes_static_object() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "db", "dbObject", "db:0x1", False))

    instance.printself_value = "db:0x2"
    assert obj.__skill__.printself() == "db:0x2"
    assert repr(obj) == "<SkillObject dbObject; 'db:0x2'>"
    assert sum(1 for op, _ in instance.calls if op == "call_func") == 2


def test_skill_object_printself_same_value_keeps_static() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "db", "dbObject", "db:0x1", False))

    instance.printself_value = "db:0x1"
    assert obj.__skill__.printself() == "db:0x1"
    assert repr(obj) == "<SkillObject dbObject; 'db:0x1'>"
    assert sum(1 for op, _ in instance.calls if op == "call_func") == 1


def test_skill_object_skill_expr() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_7", "db", "dbObject", "db:0x1", False))

    assert skill_expr(obj) == 'ycSkillConnect::RefValue("r_7")'
    assert instance.calls == []


def test_skill_object_non_callable_raises() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "other", "dbObject", "db:0x1"))

    with pytest.raises(TypeError, match="not callable"):
        obj()


def test_bound_symbol_is_callable() -> None:
    instance = FakeInstance()
    symbol = BoundSymbol("plus", instance)

    assert symbol(1, 2) == ("funcall", "plus", (1, 2), {})
    assert symbol(1, b=2) == ("funcall", "plus", (1,), {"b": 2})


def test_bound_symbol_keeps_symbol_key_identity() -> None:
    instance = FakeInstance()
    assert key_identity(BoundSymbol("a", instance)) == key_identity(Symbol("a"))
    assert key_identity(Symbol("a")) != key_identity("a")


def test_function_namespace_preserves_names_and_kwargs() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance)
    assert functions.foo(1, bar=2) == ("func", "foo", (1,), {"bar": 2})
    assert functions["foo-bar"](3) == ("func", "foo-bar", (3,), {})
    assert functions.names() == ("func", "names", (), {})
    assert functions.list(Symbol("y")) == ("func", "list", (Symbol("y"),), {})
    assert hasattr(functions, "_names") is False
    assert hasattr(functions, "_refresh") is False
    with pytest.raises(AttributeError):
        assert functions._private is not None


def test_function_call_skill_expr() -> None:
    instance = FakeInstance()
    assert skill_expr(FunctionNamespace(instance).getVersion) == "'getVersion"
    assert skill_expr(FunctionNamespace(instance, "ycGeom").Point) == "'ycGeom:::Point"
    assert instance.calls == []


def test_function_call_form_builds_unevaluated_form() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance)

    form = functions.printf.form("%s\n", SkillForm("x"))
    assert isinstance(form, SkillForm)
    assert skill_expr(form) == 'printf("%s\\n" x)'
    assert instance.calls == []

    nested = functions.plus.form(form, 1)
    assert skill_expr(nested) == 'plus(printf("%s\\n" x) 1)'

    keyword = functions.dbCreateRect.form(
        SkillForm("cv"),
        SkillForm("layer"),
        SkillForm("purpose"),
        SkillForm("box"),
        flag=True,
    )
    assert skill_expr(keyword) == "dbCreateRect(cv layer purpose box ?flag t)"

    namespaced = FunctionNamespace(instance, "ycGeom").Point.form(1, 2)
    assert skill_expr(namespaced) == "ycGeom:::Point(1 2)"

    literal = functions.printf.form(
        "%A",
        [1, [2, 3], Symbol("y")],
        (4, 5),
    )
    assert skill_expr(literal) == 'printf("%A" list(1 list(2 3) \'y) list(4 5))'

    table = functions.printf.form(
        "%A",
        {"k": 1},
        SkillTable([(Symbol("s"), True)]),
    )
    assert skill_expr(table) == (
        'printf("%A" ycSkillConnect::FormTable(list(list("k" 1))) '
        "ycSkillConnect::FormTable(list(list('s t))))"
    )


def test_function_call_form_accepts_all_skill_convertible_values() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance)
    values = (
        None,
        True,
        False,
        42,
        3.5,
        "text",
        Symbol("sym"),
        SkillList(instance, location=ListLocation.variable("IL", "items")),
        SkillTable(instance=instance, ref_id="t_live"),
        SkillTable([(Symbol("local"), 1)]),
        SkillObject(instance, WireRef("r_obj", "db", "dbObject", "db:0x1", False)),
        DPL(instance, "cfg"),
        SkillPlist(instance, "props"),
        functions.plus,
        SkillForm("(raw form)"),
        [1, (2, 3), {"nested": False}],
        (4, 5),
        {"key": [6, 7]},
    )

    form = functions.printf.form("%A", *values)
    assert skill_expr(form) == (
        'printf("%A" nil t nil 42 3.5 "text" sym '
        "IL:::items "
        'ycSkillConnect::RefValue("t_live") '
        "ycSkillConnect::FormTable(list(list('local 1))) "
        'ycSkillConnect::RefValue("r_obj") '
        "IL:::cfg "
        "plist('props) "
        "'plus "
        "(raw form) "
        'list(1 list(2 3) ycSkillConnect::FormTable(list(list("nested" nil)))) '
        "list(4 5) "
        'ycSkillConnect::FormTable(list(list("key" list(6 7)))))'
    )


def test_skill_expr_handles_empty_and_nested_containers() -> None:
    assert skill_expr([]) == "list()"
    assert skill_expr(()) == "list()"
    assert skill_expr({}) == "ycSkillConnect::FormTable(list())"
    assert skill_expr({"a": [{"b": None}], "c": ()}) == (
        'ycSkillConnect::FormTable(list(list("a" list('
        'ycSkillConnect::FormTable(list(list("b" nil))))) '
        'list("c" list())))'
    )


def test_function_call_with_form_switches_to_call_form() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance)
    items = SkillList(
        instance,
        location=ListLocation.variable("IL", "items"),
    )

    x = SkillForm("x")
    result = functions.foreach(Symbol("mapcar"), x, items, x + 1)
    assert result == ("form", "foreach(mapcar x IL:::items x + 1)")
    assert instance.calls[-1][0] == "call_form"

    result = functions.foreach(Symbol("mapcar"), x, [1, 2, 3], x + 1)
    assert result == ("form", "foreach(mapcar x list(1 2 3) x + 1)")


def test_function_call_form_rejects_invalid_symbol_token() -> None:
    functions = FunctionNamespace(FakeInstance())
    with pytest.raises(ValueError, match="bare SKILL form symbol"):
        functions.printf.form(Symbol("a b"))


def test_dpl_and_plist_skill_expr() -> None:
    instance = FakeInstance()
    assert skill_expr(DPL(instance, "x")) == "IL:::x"
    assert skill_expr(DPL(instance, "x", "ycGeom")) == "ycGeom:::x"
    assert skill_expr(SkillPlist(instance, "cfg")) == "plist('cfg)"
    assert skill_expr(SkillPlist(instance, "cfg", "ycGeom")) == "plist('ycGeom:::cfg)"


def test_skill_form_validation() -> None:
    with pytest.raises(TypeError):
        SkillForm(1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        SkillForm()
    with pytest.raises(TypeError):
        SkillForm("x", 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        SkillForm("   ")
    with pytest.raises(ValueError):
        SkillForm("x", "  ")
    assert skill_expr(SkillForm("  (plus x 1)  ")) == "(plus x 1)"


def test_skill_form_member_mapping_uses_runtime_getter() -> None:
    x = SkillForm("x")
    assert skill_expr(x.name) == "ycSkillConnect::FormGetAttr(x 'name)"
    assert skill_expr(x["name"]) == 'ycSkillConnect::FormGetItem(x "name")'
    assert skill_expr(x[Symbol("name")]) == "ycSkillConnect::FormGetItem(x 'name)"
    assert skill_expr(x[1]) == "ycSkillConnect::FormGetItem(x 1)"
    assert skill_expr(x[SkillForm("key")]) == "ycSkillConnect::FormGetItem(x key)"
    assert skill_expr(x.name + 1) == "ycSkillConnect::FormGetAttr(x 'name) + 1"
    assert skill_expr(x.child.value) == (
        "ycSkillConnect::FormGetAttr(ycSkillConnect::FormGetAttr(x 'child) 'value)"
    )
    assert skill_expr(x[1:3]) == "ycSkillConnect::FormGetSlice(x 1 3 nil)"
    assert skill_expr(x[1:]) == "ycSkillConnect::FormGetSlice(x 1 nil nil)"
    assert skill_expr(x[:3]) == "ycSkillConnect::FormGetSlice(x nil 3 nil)"
    assert skill_expr(x[::2]) == "ycSkillConnect::FormGetSlice(x nil nil 2)"
    assert skill_expr(x[::-1]) == "ycSkillConnect::FormGetSlice(x nil nil -1)"
    assert skill_expr(x[1:5:2]) == "ycSkillConnect::FormGetSlice(x 1 5 2)"
    assert skill_expr(x.items) == "ycSkillConnect::FormGetAttr(x 'items)"
    assert skill_expr(x.source) == "ycSkillConnect::FormGetAttr(x 'source)"
    assert skill_expr(x["_internal"]) == ('ycSkillConnect::FormGetItem(x "_internal")')
    with pytest.raises(AttributeError):
        _ = x._internal
    with pytest.raises(AttributeError):
        getattr(x, "a b")


def test_skill_form_call_uses_funcall() -> None:
    assert skill_expr(SkillForm("f")(1, Symbol("a"))) == "funcall(f 1 'a)"
    x = SkillForm("x")
    assert skill_expr(x.method(1, 2)) == ("funcall(ycSkillConnect::FormGetAttr(x 'method) 1 2)")
    assert skill_expr(x.method(flag=True, label="a")) == (
        'funcall(ycSkillConnect::FormGetAttr(x \'method) ?flag t ?label "a")'
    )
    assert skill_expr(x.method(Symbol("value"))) == (
        "funcall(ycSkillConnect::FormGetAttr(x 'method) 'value)"
    )
    assert skill_expr(x.format()) == ("funcall(ycSkillConnect::FormGetAttr(x 'format))")
    assert skill_expr(x["method"](1)) == ('funcall(ycSkillConnect::FormGetItem(x "method") 1)')


def test_skill_form_multiple_sources_group_in_braces() -> None:
    assert skill_expr(SkillForm("x")) == "x"
    grouped = SkillForm("x = 1", " x + 2 ")
    assert skill_expr(grouped) == "{x = 1 x + 2}"
    assert skill_expr(grouped > 2) == "{x = 1 x + 2} > 2"
    assert skill_expr(SkillForm("a", "b", "c")) == "{a b c}"
    assert skill_expr(SkillForm("x = 1\nx + 2")) == "{x = 1\nx + 2}"
    assert skill_expr(SkillForm("x = 1 x + 2")) == "{x = 1 x + 2}"
    assert skill_expr(SkillForm("x + 1")) == "{x + 1}"
    assert skill_expr(SkillForm("x + 1") * 2) == "{x + 1} * 2"
    assert skill_expr(-SkillForm("x + 3")) == "-{x + 3}"
    assert skill_expr(SkillForm("{x = 1 x + 2}")) == "{x = 1 x + 2}"
    assert skill_expr(SkillForm("(x + 1)")) == "(x + 1)"
    assert skill_expr(SkillForm("list(1 2)")) == "list(1 2)"
    assert skill_expr(SkillForm("f(1) g(2)")) == "{f(1) g(2)}"
    assert skill_expr(SkillForm("x = 1 ; note")) == "{x = 1 ; note\n}"
    assert skill_expr(SkillForm("x = 1 ; note", "x + 2")) == "{x = 1 ; note\nx + 2}"
    assert skill_expr(SkillForm('"a;b"')) == '"a;b"'
    assert skill_expr(SkillForm("1 + 2 /* ; */")) == "{1 + 2 /* ; */}"
    assert skill_expr(SkillForm('1 + 2 /* " */ ; note')) == ('{1 + 2 /* " */ ; note\n}')
    assert skill_expr(SkillForm("f(1 /* ) */)")) == "f(1 /* ) */)"
    assert skill_expr(SkillForm("(1 /* ) */ + 2)")) == "(1 /* ) */ + 2)"

    functions = FunctionNamespace(FakeInstance())
    assert skill_expr(functions.when.form(grouped, 1)) == "when({x = 1 x + 2} 1)"


def test_skill_form_operator_composition() -> None:
    x = SkillForm("x")
    y = SkillForm("y")

    assert skill_expr(x > 2) == "x > 2"
    assert skill_expr(x >= 2) == "x >= 2"
    assert skill_expr(x < 2) == "x < 2"
    assert skill_expr(x <= 2) == "x <= 2"
    assert skill_expr(x == 2) == "x == 2"
    assert skill_expr(x != 2) == "x != 2"
    assert skill_expr(x + 1) == "x + 1"
    assert skill_expr(x - 1) == "x - 1"
    assert skill_expr(x * 2) == "x * 2"
    assert skill_expr(x / 2) == "x / 2"
    assert skill_expr(x**2) == "x ** 2"
    assert skill_expr(-x) == "-x"
    assert skill_expr(x % 3) == "ycSkillConnect::FormModulo(x 3)"
    assert skill_expr(x // 3) == "ycSkillConnect::FormFloorDiv(x 3)"
    assert skill_expr(+x) == "ycSkillConnect::FormUnaryPlus(x)"
    assert skill_expr(x & 3) == "x & 3"
    assert skill_expr(x | 3) == "x | 3"
    assert skill_expr(x ^ 3) == "x ^ 3"
    assert skill_expr(x << 1) == "x << 1"
    assert skill_expr(x >> 1) == "x >> 1"
    assert skill_expr(~x) == "~x"

    assert skill_expr(2 + x) == "2 + x"
    assert skill_expr(2 - x) == "2 - x"
    assert skill_expr(2 * x) == "2 * x"
    assert skill_expr(2 / x) == "2 / x"
    assert skill_expr(2**x) == "2 ** x"
    assert skill_expr(2 % x) == "ycSkillConnect::FormModulo(2 x)"
    assert skill_expr(2 // x) == "ycSkillConnect::FormFloorDiv(2 x)"
    assert skill_expr(2 & x) == "2 & x"
    assert skill_expr(2 | x) == "2 | x"
    assert skill_expr(2 ^ x) == "2 ^ x"
    assert skill_expr(2 << x) == "2 << x"
    assert skill_expr(2 >> x) == "2 >> x"
    two = 2
    assert skill_expr(two < x) == "x > 2"
    assert skill_expr(two == x) == "x == 2"
    assert skill_expr(two != x) == "x != 2"

    assert skill_expr(x + y * 2) == "x + y * 2"
    assert skill_expr((x + y) * 2) == "(x + y) * 2"
    assert skill_expr(x + (y + 1)) == "x + (y + 1)"
    assert skill_expr((x + 1) + 2) == "x + 1 + 2"
    assert skill_expr(x - (y - 1)) == "x - (y - 1)"
    assert skill_expr(x / (y * 2)) == "x / (y * 2)"
    assert skill_expr(x**y**2) == "x ** (y ** 2)"
    assert skill_expr((x**y) ** 2) == "(x ** y) ** 2"
    assert skill_expr(-(x**2)) == "-(x ** 2)"
    assert skill_expr((-x) ** 2) == "(-x) ** 2"
    assert skill_expr(x + 1 > 2) == "x + 1 > 2"
    assert skill_expr((x > 2) > y) == "(x > 2) > y"
    assert skill_expr(SkillForm("a + b") * 2) == "{a + b} * 2"
    assert skill_expr(x | y & 2) == "x | y & 2"
    assert skill_expr((x | y) & 2) == "(x | y) & 2"
    assert skill_expr(x ^ y & 2) == "x ^ y & 2"
    assert skill_expr((x ^ y) & 2) == "(x ^ y) & 2"
    assert skill_expr(x & y < 2) == "(x & y) < 2"
    assert skill_expr(x & (y < 2)) == "x & y < 2"
    assert skill_expr(x << y + 2) == "x << y + 2"
    assert skill_expr((x << y) + 2) == "(x << y) + 2"
    assert skill_expr(x << y << 2) == "x << y << 2"
    assert skill_expr(x << (y << 2)) == "x << (y << 2)"
    assert skill_expr(~(x**2)) == "~(x ** 2)"
    assert skill_expr((~x) ** 2) == "(~x) ** 2"
    assert skill_expr((x + 1) % 2) == "ycSkillConnect::FormModulo((x + 1) 2)"
    assert skill_expr((x + 1) // 2) == "ycSkillConnect::FormFloorDiv((x + 1) 2)"
    assert skill_expr(x % (y + 1)) == "ycSkillConnect::FormModulo(x (y + 1))"
    assert skill_expr(x // (y + 1)) == "ycSkillConnect::FormFloorDiv(x (y + 1))"
    assert skill_expr(x % y % 2) == (
        "ycSkillConnect::FormModulo(ycSkillConnect::FormModulo(x y) 2)"
    )
    assert skill_expr((x % 2) + 1) == "ycSkillConnect::FormModulo(x 2) + 1"
    assert skill_expr(x + (y % 2)) == "x + ycSkillConnect::FormModulo(y 2)"
    assert skill_expr(+(x + 1)) == "ycSkillConnect::FormUnaryPlus((x + 1))"
    assert skill_expr(+x * 2) == "ycSkillConnect::FormUnaryPlus(x) * 2"
    assert skill_expr(x[1:3][0]) == (
        "ycSkillConnect::FormGetItem(ycSkillConnect::FormGetSlice(x 1 3 nil) 0)"
    )
    assert skill_expr(x[1:3] + 1) == "ycSkillConnect::FormGetSlice(x 1 3 nil) + 1"
    assert skill_expr(x[SkillForm("lo") : SkillForm("hi") : SkillForm("step")]) == (
        "ycSkillConnect::FormGetSlice(x lo hi step)"
    )
    assert skill_expr(x == y) == "x == y"
    assert skill_expr(x != y) == "x != y"
    assert skill_expr(x + 1 == y * 2) == "x + 1 == y * 2"
    assert skill_expr(x & 2 == 0) == "(x & 2) == 0"
    assert skill_expr(x == (y & 2)) == "x == (y & 2)"
    assert skill_expr(x == (y == 2)) == "x == (y == 2)"
    assert skill_expr(x % 2 == 0) == "ycSkillConnect::FormModulo(x 2) == 0"
    assert skill_expr(SkillForm("list(1 2)") == [1, 2]) == "list(1 2) == list(1 2)"
    assert skill_expr(SkillForm("plus(1 2)") + 3) == "plus(1 2) + 3"
    assert skill_expr(SkillForm('printf("a b")') == 1) == 'printf("a b") == 1'
    assert skill_expr(SkillForm("x->method(1)") == 2) == "x->method(1) == 2"
    assert skill_expr(SkillForm("list(1 2) + 1") * 2) == "{list(1 2) + 1} * 2"

    functions = FunctionNamespace(FakeInstance())
    call = functions.plus.form(SkillForm("x"), 1)
    assert skill_expr(call * 2) == "plus(x 1) * 2"
    assert skill_expr(x > SkillForm("limit")) == "x > limit"
    assert skill_expr(x + "a") == 'x + "a"'


def test_skill_form_operator_boundaries() -> None:
    form = SkillForm("x")
    with pytest.raises(TypeError, match="no Python truth value"):
        bool(form)
    assert not hasattr(SkillForm, "and_")
    assert not hasattr(SkillForm, "or_")
    assert not hasattr(SkillForm, "not_")
    assert skill_expr(form == 2) == "x == 2"
    assert skill_expr(form != 2) == "x != 2"
    with pytest.raises(TypeError, match="no Python truth value"):
        bool(form == 2)
    with pytest.raises(TypeError, match="not iterable"):
        iter(form)
    with pytest.raises(TypeError, match="not iterable"):
        list(form)
    assert skill_expr(+form) == "ycSkillConnect::FormUnaryPlus(x)"


def test_skill_form_unary_function_methods() -> None:
    form = SkillForm("x")
    assert skill_expr(abs(form)) == "abs(x)"
    assert skill_expr(abs(form + 1)) == "abs((x + 1))"
    assert skill_expr(math.floor(form)) == "floor(x)"
    assert skill_expr(math.ceil(form)) == "ceiling(x)"


def test_skill_form_augmented_assignment() -> None:
    x = SkillForm("x")
    y = SkillForm("y")

    value = x
    value += y
    assert skill_expr(value) == "x + y"
    value = x
    value -= y
    assert skill_expr(value) == "x - y"
    value = x
    value *= y
    assert skill_expr(value) == "x * y"
    value = x
    value /= y
    assert skill_expr(value) == "x / y"
    value = x
    value //= y
    assert skill_expr(value) == "ycSkillConnect::FormFloorDiv(x y)"
    value = x
    value %= y
    assert skill_expr(value) == "ycSkillConnect::FormModulo(x y)"
    value = x
    value **= y
    assert skill_expr(value) == "x ** y"
    value = x
    value &= y
    assert skill_expr(value) == "x & y"
    value = x
    value |= y
    assert skill_expr(value) == "x | y"
    value = x
    value ^= y
    assert skill_expr(value) == "x ^ y"
    value = x
    value >>= y
    assert skill_expr(value) == "x >> y"
    value = x
    value <<= y
    assert skill_expr(value) == "x << y"


def test_function_namespace_reuses_calls_per_namespace() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance)
    other = FunctionNamespace(instance, "ycGeom")

    assert functions.foo is functions.foo
    assert functions.foo is functions["foo"]
    assert other.foo is other["foo"]
    assert functions.foo is not other.foo
    assert not any(op == "function_help" for op, _ in instance.calls)


def test_function_doc_fetches_and_caches_remote_help() -> None:
    instance = FakeInstance()
    instance.help_docs["dbCreateRect"] = "  Draws a rectangle.\n"
    functions = FunctionNamespace(instance)

    call = functions.dbCreateRect
    assert call.help() == "Draws a rectangle."
    assert call.__doc__ == "Draws a rectangle."
    assert call.__doc__ == "Draws a rectangle."
    assert inspect.getdoc(call) == "Draws a rectangle."
    assert repr(call) == "Function('IL::dbCreateRect')"
    help_calls = [(op, kwargs) for op, kwargs in instance.calls if op == "function_help"]
    assert len(help_calls) == 1
    assert help_calls[0][1]["namespace"] == "IL"
    assert help_calls[0][1]["queue"] is False
    assert help_calls[0][1]["timeout"] == 10.0


def test_function_doc_caches_confirmed_missing_docs() -> None:
    instance = FakeInstance()
    instance.help_docs["blank"] = " \n\t"
    functions = FunctionNamespace(instance)

    assert functions.blank.__doc__ is None
    assert functions.blank.help() is None
    assert functions.blank.__doc__ is None
    assert functions.missing.__doc__ is None
    assert functions.missing.__doc__ is None
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 2


def test_function_doc_retries_after_busy_or_timeout() -> None:
    instance = FakeInstance()
    instance.help_docs["later"] = "Available later"
    instance.help_errors[:] = [BusyError("busy"), SkillTimeout("timeout")]
    call = FunctionNamespace(instance).later

    assert call.__doc__ is None
    assert call.__doc__ is None
    assert call.__doc__ == "Available later"
    assert call.__doc__ == "Available later"
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 3


def test_function_document_is_strict_and_caches_success() -> None:
    instance = FakeInstance()
    instance.help_docs["dbCreateRect"] = "  Draws a rectangle.\n"
    call = FunctionNamespace(instance).dbCreateRect

    assert call.document() == "Draws a rectangle."
    assert call.document() == "Draws a rectangle."
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 1


def test_function_document_raises_busy_and_timeout_without_caching() -> None:
    instance = FakeInstance()
    instance.help_docs["later"] = "Available later"
    instance.help_errors[:] = [BusyError("busy"), SkillTimeout("timeout")]
    call = FunctionNamespace(instance).later

    with pytest.raises(BusyError):
        call.document()
    with pytest.raises(SkillTimeout):
        call.document()
    assert call.document() == "Available later"
    assert call.document() == "Available later"
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 3


def test_function_document_returns_none_only_for_confirmed_missing_doc() -> None:
    instance = FakeInstance()
    instance.help_docs["blank"] = " \n\t"
    functions = FunctionNamespace(instance)

    assert functions.blank.document() is None
    assert functions.missing.document() is None
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 2


def test_function_describe_and_arglist() -> None:
    instance = FakeInstance()
    instance.describe_docs["dbCreateRect"] = (
        "  Symbol dbCreateRect has a function definition.\n"
        'Its argument list is (g_general g_general "gg")\n'
    )
    instance.arglists["dbCreateRect"] = [
        Symbol("t_string"),
        Symbol("S_stringSymbol"),
        "tS",
    ]
    functions = FunctionNamespace(instance)

    call = functions.dbCreateRect
    assert call.describe() == (
        "Symbol dbCreateRect has a function definition.\n"
        'Its argument list is (g_general g_general "gg")'
    )
    arglist_result = call.arglist()
    assert arglist_result == (Symbol("t_string"), Symbol("S_stringSymbol"), "tS")
    assert isinstance(arglist_result, tuple)
    assert functions.blank.describe() is None
    assert functions.blank.arglist() == ()

    describe_calls = [
        (op, kwargs)
        for op, kwargs in instance.calls
        if op == "function_describe" and kwargs["name"] == "dbCreateRect"
    ]
    assert len(describe_calls) == 1
    assert describe_calls[0][1] == {
        "name": "dbCreateRect",
        "namespace": "IL",
        "queue": False,
        "timeout": 10.0,
    }
    arglist_calls = [
        (op, kwargs)
        for op, kwargs in instance.calls
        if op == "function_arglist" and kwargs["name"] == "dbCreateRect"
    ]
    assert len(arglist_calls) == 1
    assert arglist_calls[0][1] == {
        "name": "dbCreateRect",
        "namespace": "IL",
        "queue": False,
        "timeout": 10.0,
    }


def test_function_describe_and_arglist_use_explicit_namespace() -> None:
    instance = FakeInstance()
    instance.describe_docs["ycGeom::Point"] = "Symbol ycGeom::Point has a function definition.\n"
    instance.arglists["ycGeom::Point"] = [Symbol("x"), Symbol("y"), "gg"]
    call = FunctionNamespace(instance, "ycGeom").Point

    assert call.describe() == "Symbol ycGeom::Point has a function definition."
    assert call.arglist() == (Symbol("x"), Symbol("y"), "gg")
    for op in ("function_describe", "function_arglist"):
        assert any(
            called_op == op and kwargs["namespace"] == "ycGeom"
            for called_op, kwargs in instance.calls
        )


def test_function_arglist_rejects_invalid_server_result() -> None:
    instance = FakeInstance()
    instance.arglists["broken"] = Symbol("unknown")

    with pytest.raises(ProtocolError, match="argument list"):
        FunctionNamespace(instance).broken.arglist()


@pytest.mark.parametrize(
    "error",
    [
        ProtocolError("bad protocol"),
        SessionGone("gone"),
        TransportError("transport lost"),
    ],
)
def test_function_doc_propagates_transport_failures_without_caching(error: Exception) -> None:
    instance = FakeInstance()
    instance.help_docs["flaky"] = "Recovered docs"
    instance.help_errors[:] = [error]
    call = FunctionNamespace(instance).flaky

    with pytest.raises(type(error)):
        _ = call.__doc__

    assert call.__doc__ == "Recovered docs"
    assert sum(1 for op, _ in instance.calls if op == "function_help") == 2


def test_variable_namespace() -> None:
    instance = FakeInstance()
    variables = VariableNamespace(instance)
    instance.variables["get"] = 7
    assert variables.get == 7
    assert variables["x"] == 3
    assert variables.x == 3
    variables["y"] = 4
    assert instance.variables["y"] == 4
    del variables["y"]
    assert variables._is_bound("y") is False
    with pytest.raises(KeyError):
        del variables["y"]
    assert variables._is_bound("x") is True
    assert variables._is_bound("missing") is False
    assert variables._get("missing", 9) == 9
    with pytest.raises(UnboundVariable):
        variables._get("missing")
    assert hasattr(variables, "_names") is False
    assert hasattr(variables, "_refresh") is False


def test_skill_namespace_exposes_instance() -> None:
    instance = FakeInstance()
    namespace = SkillNamespace(instance, "IL")
    assert namespace.instance is instance


def test_skill_namespace_search_functions_uses_local_cache() -> None:
    instance = FakeInstance()
    instance._official_functions = (
        "dbCreateRect",
        "geOpen",
        "dbCreateEllipse",
        "dbCreateRect",
    )
    namespace = SkillNamespace(instance, "IL")

    found = namespace.search_functions("db")
    assert isinstance(found, tuple)
    assert all(isinstance(call, FunctionCall) for call in found)
    assert found == (namespace.func.dbCreateEllipse, namespace.func.dbCreateRect)
    assert namespace.search_functions("Rect") == (namespace.func.dbCreateRect,)
    assert namespace.search_functions("^db") == (
        namespace.func.dbCreateEllipse,
        namespace.func.dbCreateRect,
    )
    assert namespace.search_functions("Rect$") == (namespace.func.dbCreateRect,)
    assert namespace.search_functions("^ge.*Open$") == (namespace.func.geOpen,)
    assert namespace.search_functions() == (
        namespace.func.dbCreateEllipse,
        namespace.func.dbCreateRect,
        namespace.func.geOpen,
    )
    assert namespace.search_functions("missing") == ()
    assert instance.calls == []

    with pytest.raises(ValueError, match="IL"):
        SkillNamespace(instance, "ycGeom").search_functions("db")
    with pytest.raises(TypeError):
        namespace.search_functions(123)
    with pytest.raises(re.error):
        namespace.search_functions("[")
    assert instance.calls == []


def test_namespace_proxy_function_variable_and_plist() -> None:
    instance = FakeInstance()
    namespaces = NamespaceCollection(instance)
    namespace = namespaces.ycGeom
    assert namespace.name == "ycGeom"
    assert namespaces("ycGeom") is namespace
    assert namespaces["ycGeom"] is namespace
    assert "ycGeom" in namespaces
    assert namespaces._get("missing", None) is None

    assert namespace.function.Point([1, 2]) == (
        "func",
        "ycGeom::Point",
        ([1, 2],),
        {},
    )
    namespace.variable["x"] = 4
    assert namespace.variable.x == 4
    assert namespace.variable._is_bound("x") is True
    assert namespace.variable._get("x") == 4
    assert namespace.variable._get("missing", 9) == 9
    assert namespace.plist(Symbol("x"))._to_dict() == {"y": 20, "x": 10}
    assert instance.calls[-1][0] == "plist_get"
    assert instance.calls[-1][1]["namespace"] == "ycGeom"

    assert hasattr(namespace.function, "_names") is False
    assert hasattr(namespace.variable, "_names") is False
    assert hasattr(namespaces, "missing") is False
    assert hasattr(namespaces, "_refresh") is False
    assert hasattr(namespace, "ycGeom") is False
    with pytest.raises(NamespaceNotFound):
        namespaces["missing"]


def test_namespace_collection_global_scope() -> None:
    instance = FakeInstance()
    instance._official_functions = ("dbCreateRect", "geOpen")
    namespaces = NamespaceCollection(instance)
    global_scope = namespaces()

    assert global_scope.name == "IL"
    assert namespaces() is global_scope
    assert namespaces("") is global_scope
    assert namespaces[None] is global_scope
    assert "" in namespaces
    assert namespaces._exists("") is True
    assert global_scope._exists() is True

    assert global_scope.function.foo(1) == ("func", "foo", (1,), {})
    assert global_scope.variable.x == 3
    assert global_scope.plist(Symbol("x")).x == 10
    assert {"dbCreateRect", "geOpen"} <= set(dir(global_scope.function))
    assert "dbCreateRect" not in dir(namespaces.ycGeom.function)


def test_namespace_accessors_share_one_shape() -> None:
    instance = FakeInstance()
    instance.dpls["a"] = [None, Symbol("x"), 1]
    namespace = NamespaceCollection(instance).ycGeom

    assert isinstance(namespace.function, FunctionNamespace)
    assert isinstance(namespace.variable, VariableNamespace)
    assert isinstance(namespace.plist, PlistNamespace)
    assert isinstance(namespace.dpl, DPLAccessor)

    # 短别名必须和完整名字指向同一个访问器，避免出现两份缓存。
    assert namespace.func is namespace.function
    assert namespace.var is namespace.variable

    assert namespace.plist(Symbol("x")).x == 10
    assert namespace.plist["x"].x == 10
    assert namespace.plist.x.x == 10
    assert namespace.dpl("a").x == 1
    assert namespace.dpl["a"].x == 1
    assert namespace.dpl.a.x == 1


def test_namespace_chained_completion_through_readonly_accessors() -> None:
    completer_module = pytest.importorskip("IPython.core.completer")
    IPCompleter = completer_module.IPCompleter

    instance = FakeInstance()
    instance._official_functions = ("dbCreateRect", "geOpen")
    namespace = NamespaceCollection(instance)()

    for use_jedi in (True, False):
        completer = IPCompleter(
            namespace={"ns": namespace},
            global_namespace={},
            use_jedi=use_jedi,
        )
        completer.line_buffer = "ns.function."
        matches = completer.attr_matches("ns.function.")
        assert "ns.function.dbCreateRect" in matches


def test_namespace_bound_accessors_reject_qualified_names() -> None:
    instance = FakeInstance()
    functions = FunctionNamespace(instance, "ycGeom")
    variables = VariableNamespace(instance, "ycGeom")
    plist_namespace = PlistNamespace(instance, "ycGeom")
    dpl_accessor = DPLAccessor(instance, "ycGeom")

    assert functions.Point([1, 2]) == (
        "func",
        "ycGeom::Point",
        ([1, 2],),
        {},
    )
    with pytest.raises(ValueError, match="qualified name"):
        functions["ycGeom::Point"]

    call_count = len(instance.calls)
    for operation in (
        lambda: variables["ycGeom::x"],
        lambda: variables.__setitem__("ycGeom::x", 5),
        lambda: variables._get("ycGeom::x"),
        lambda: variables._is_bound("ycGeom::x"),
        lambda: variables.__delitem__("ycGeom::x"),
        lambda: "ycGeom::x" in variables,
        lambda: plist_namespace("ycGeom::x"),
        lambda: plist_namespace["ycGeom::x"],
        lambda: SkillPlist._open(instance, Symbol("ycGeom::x")),
        lambda: dpl_accessor("ycGeom::a"),
        lambda: dpl_accessor["ycGeom::a"],
    ):
        with pytest.raises(ValueError, match="qualified name"):
            operation()
    assert len(instance.calls) == call_count


def test_skill_plist_snapshot_and_refresh() -> None:
    instance = FakeInstance()
    plist = SkillPlist._open(instance, Symbol("a"))
    assert plist is not None
    assert plist.x == 10
    assert plist["y"] == 20
    assert plist._get("missing") is None
    assert plist._keys() == [Symbol("y"), Symbol("x")]
    assert plist._to_dict() == {"y": 20, "x": 10}
    assert len(plist) == 2
    assert list(plist) == [Symbol("y"), Symbol("x")]
    assert plist.missing == []
    instance.plist = [Symbol("x"), 99]
    assert plist._refresh().x == 99
    plist.x = 100
    plist["z"] = 30
    assert plist.x == 100
    assert plist["z"] == 30
    assert instance.plist == [Symbol("x"), 100, Symbol("z"), 30]
    del plist.x
    assert "x" not in plist
    assert instance.plist == [Symbol("z"), 30]
    with pytest.raises(KeyError):
        del plist["missing"]


def test_skill_table_live_mapping() -> None:
    instance = FakeInstance()
    instance.tables["t_1"] = {Symbol("a"): 1, "b": 2}
    table = SkillTable(instance=instance, ref_id="t_1")

    assert table._live is True
    instance.previews["t_1"] = "{a: 1, b: 2}"
    assert repr(table) == "SkillTable({a: 1, b: 2})"
    instance.tables["t_empty"] = {}
    instance.previews["t_empty"] = "{}"
    assert repr(SkillTable(instance=instance, ref_id="t_empty")) == "SkillTable({})"
    assert table._reference == "t_1"
    assert table[Symbol("a")] == 1
    assert table.a == 1
    assert table["b"] == 2
    assert instance.calls[-1][0] == "table_read"
    assert all(op != "table_has" for op, _ in instance.calls)
    assert table._get("missing", 9) == 9
    assert len(table) == 2
    assert set(table) == {Symbol("a"), "b"}
    assert "b" in table

    table["b"] = 3
    table[Symbol("c")] = 4
    table.a = 9
    table.d = 5
    assert table["b"] == 3
    assert table[Symbol("c")] == 4
    assert table.a == 9
    assert table.d == 5
    assert set(table._keys()) == {Symbol("a"), "b", Symbol("c"), Symbol("d")}
    assert set(table._values()) == {9, 3, 4, 5}
    assert table._to_dict() == {Symbol("a"): 9, "b": 3, Symbol("c"): 4, Symbol("d"): 5}

    del table[Symbol("c")]
    assert Symbol("c") not in table
    assert table.c == []
    with pytest.raises(KeyError):
        del table[Symbol("c")]


def test_skill_table_missing_key_keeps_table_default() -> None:
    instance = FakeInstance()
    instance.tables["t_default"] = {}
    instance.table_defaults["t_default"] = "fallback"
    instance.tables["t_unbound"] = {}
    # 无默认值的 SKILL table 缺键返回 unbound 符号，必须原样保留，
    # 不能折算成 nil（Python 侧会变成空列表）。
    instance.table_defaults["t_unbound"] = Symbol("unbound")

    defaulted = SkillTable(instance=instance, ref_id="t_default")
    assert defaulted.missing == "fallback"

    unbound = SkillTable(instance=instance, ref_id="t_unbound")
    value = unbound.missing
    assert isinstance(value, Symbol)
    assert value == "unbound"


def test_skill_table_skill_expr() -> None:
    instance = FakeInstance()
    table = SkillTable(instance=instance, ref_id="t_7")

    assert skill_expr(table) == 'ycSkillConnect::RefValue("t_7")'
    assert instance.calls == []

    local = SkillTable([(Symbol("a"), 1)])
    assert skill_expr(local) == "ycSkillConnect::FormTable(list(list('a 1)))"

    from skill_connect import skill_expr as exported_skill_expr

    assert exported_skill_expr is skill_expr

    class ExprStub:
        def __skill_expr__(self) -> str:
            return "IL:::x"

    assert skill_expr(ExprStub()) == "IL:::x"

    with pytest.raises(TypeError, match="__skill_expr__"):
        skill_expr(object())


def test_skill_expr_scalars() -> None:
    assert skill_expr(None) == "nil"
    assert skill_expr(True) == "t"
    assert skill_expr(False) == "nil"
    assert skill_expr(42) == "42"
    assert skill_expr(-7) == "-7"
    assert skill_expr(3.5) == "3.5"
    assert skill_expr(1e20) == "1e+20"
    assert skill_expr('a"b\\c\n\t') == '"a\\"b\\\\c\\n\\t"'
    assert skill_expr(Symbol("foo")) == "'foo"
    assert skill_expr(Symbol("a b")) == 'stringToSymbol("a b")'
    assert skill_expr(Symbol("1x")) == 'stringToSymbol("1x")'
    assert skill_expr(Symbol("a-b")) == 'stringToSymbol("a-b")'
    assert skill_expr(Symbol("a?!*")) == "'a?!*"
    assert skill_expr([1, [2, 3], Symbol("y")]) == "list(1 list(2 3) 'y)"
    assert skill_expr((4, 5)) == "list(4 5)"
    assert skill_expr({Symbol("a"): 1, "b": [2]}) == (
        'ycSkillConnect::FormTable(list(list(\'a 1) list("b" list(2))))'
    )

    with pytest.raises(ValueError, match="non-finite"):
        skill_expr(float("nan"))
    with pytest.raises(ValueError, match="non-finite"):
        skill_expr(float("inf"))
    with pytest.raises(TypeError, match="convertible"):
        skill_expr(b"bytes")


def test_table_public_surface_has_no_shadowing_members() -> None:
    public = {name for name in dir(SkillTable) if not name.startswith("_")}
    assert public == set()


def test_table_attribute_named_to_dict_is_a_key() -> None:
    instance = FakeInstance()
    instance.tables["t_1"] = {Symbol("to_dict"): 5}
    table = SkillTable(instance=instance, ref_id="t_1")

    assert table.to_dict == 5


def test_table_attribute_named_release_is_a_key() -> None:
    instance = FakeInstance()
    instance.tables["t_1"] = {Symbol("release"): 6}
    table = SkillTable(instance=instance, ref_id="t_1")

    assert table.release == 6


def test_skill_object_public_surface_has_no_shadowing_members() -> None:
    public = {name for name in dir(SkillObject) if not name.startswith("_")}
    assert public == set()


def test_skill_object_attribute_named_release_is_a_key() -> None:
    instance = FakeInstance()
    instance.attrs["release"] = 7
    obj = SkillObject(instance, WireRef("r_1", "db", "dbObject", "db:0x1"))

    assert obj.release == 7


def test_table_context_manager_releases_explicitly() -> None:
    instance = FakeInstance()
    instance.tables["t_1"] = {"a": 1}
    table = SkillTable(instance=instance, ref_id="t_1")

    with table:
        pass

    assert instance.released == "t_1"


def test_skill_object_context_manager_releases_explicitly() -> None:
    instance = FakeInstance()
    obj = SkillObject(instance, WireRef("r_1", "db", "dbObject", "db:0x1"))

    with obj:
        pass

    assert instance.released == "r_1"


def test_plist_members_shadow_helper_names() -> None:
    instance = FakeInstance()
    instance.plist = [
        Symbol("keys"),
        1,
        Symbol("values"),
        2,
        Symbol("items"),
        3,
        Symbol("get"),
        4,
        Symbol("fetch"),
        5,
    ]
    plist = SkillPlist._open(instance, Symbol("a"))
    assert plist.keys == 1
    assert plist.values == 2
    assert plist.items == 3
    assert plist.get == 4
    assert plist.fetch == 5
    assert plist._keys() == [
        Symbol("keys"),
        Symbol("values"),
        Symbol("items"),
        Symbol("get"),
        Symbol("fetch"),
    ]
    assert plist._get("keys") == 1


def test_plist_accessor_supports_dot_syntax() -> None:
    instance = FakeInstance()
    accessor = PlistNamespace(instance)
    accessor.a.x = 1
    assert accessor.a.x == 1
    assert accessor["a"].x == 1
    assert accessor(Symbol("a")).x == 1
    del accessor.a.x
    assert accessor.a.x == []


def test_dpl_members_shadow_helper_names() -> None:
    instance = FakeInstance()
    instance.dpls["a"] = [
        None,
        Symbol("keys"),
        1,
        Symbol("values"),
        2,
        Symbol("items"),
        3,
        Symbol("head"),
        4,
    ]
    dpl = DPLAccessor(instance).a
    assert dpl._head is None
    assert dpl.keys == 1
    assert dpl.values == 2
    assert dpl.items == 3
    assert dpl.head == 4
    assert dpl._keys() == [Symbol("keys"), Symbol("values"), Symbol("items"), Symbol("head")]
    assert dpl._get("keys") == 1


def test_dpl_live_variable_handle() -> None:
    instance = FakeInstance()
    instance.dpls["a"] = [None, Symbol("x"), 1, Symbol("y"), 2]
    accessor = DPLAccessor(instance)
    dpl = accessor.a
    assert accessor["a"]._to_list() == [None, Symbol("x"), 1, Symbol("y"), 2]
    assert dpl._head is None
    assert dpl.x == 1
    assert dpl["y"] == 2
    assert len(dpl) == 2
    assert set(dpl._keys()) == {Symbol("x"), Symbol("y")}
    assert dpl._to_list() == [None, Symbol("x"), 1, Symbol("y"), 2]

    dpl.x = 9
    assert dpl._to_list() == [None, Symbol("x"), 9, Symbol("y"), 2]
    dpl.z = 3
    assert "z" in dpl
    assert dpl["z"] == 3
    assert dpl._to_list() == [None, Symbol("z"), 3, Symbol("x"), 9, Symbol("y"), 2]
    del dpl.x
    assert dpl.z == 3
    assert dpl.x == []
    assert dpl._to_list() == [None, Symbol("z"), 3, Symbol("y"), 2]

    instance.dpls["bad"] = [None, Symbol("x")]
    with pytest.raises(DPLFormatError):
        _ = accessor.bad
    with pytest.raises(UnboundVariable):
        _ = accessor.missing


def test_delete_operations_use_one_remote_op() -> None:
    instance = FakeInstance()
    instance.variables["x"] = 3
    variables = VariableNamespace(instance)
    instance.calls.clear()
    del variables["x"]
    assert [op for op, _ in instance.calls] == ["unset_var"]
    instance.calls.clear()
    with pytest.raises(KeyError):
        del variables["x"]
    assert [op for op, _ in instance.calls] == ["unset_var"]

    instance.tables["t1"] = {Symbol("a"): 1}
    table = SkillTable(instance=instance, ref_id="t1")
    instance.calls.clear()
    del table[Symbol("a")]
    assert [op for op, _ in instance.calls] == ["table_del"]
    instance.calls.clear()
    with pytest.raises(KeyError):
        del table[Symbol("a")]
    assert [op for op, _ in instance.calls] == ["table_del"]

    instance.plist = [Symbol("y"), 20, Symbol("x"), 10]
    plist = SkillPlist._open(instance, Symbol("a"))
    instance.calls.clear()
    del plist.x
    assert [op for op, _ in instance.calls] == ["plist_del"]
    instance.calls.clear()
    with pytest.raises(KeyError):
        del plist.x
    assert [op for op, _ in instance.calls] == ["plist_del"]

    instance.dpls["a"] = [None, Symbol("x"), 1, Symbol("y"), 2]
    dpl = DPLAccessor(instance).a
    instance.calls.clear()
    del dpl.x
    assert [op for op, _ in instance.calls] == ["dpl_del"]
    instance.calls.clear()
    with pytest.raises(KeyError):
        del dpl.x
    assert [op for op, _ in instance.calls] == ["dpl_del"]
