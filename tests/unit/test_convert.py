from typing import cast

import pytest

from skill_connect._internal.interfaces import InstanceLike
from skill_connect.convert import from_wire, to_wire
from skill_connect.errors import TableKeyNotConvertible
from skill_connect.values import Opaque, SkillTable, Symbol, WireRef, XferRef


def test_wire_roundtrip_scalars() -> None:
    assert from_wire(to_wire(None)) is None
    assert from_wire(to_wire(True)) is True
    assert from_wire(to_wire(3)) == 3
    assert from_wire(to_wire("x")) == "x"
    assert from_wire(to_wire(Symbol("a"))) == Symbol("a")
    assert isinstance(from_wire(to_wire(Symbol("a"))), Symbol)


def test_nil_and_false_become_empty_list() -> None:
    assert to_wire(False) == []
    assert from_wire([]) == []


def test_false_and_nil_tags_decode_to_python_values() -> None:
    # 内部谓词用显式 false 标签，避免和空列表 nil 混淆。
    assert from_wire({"$t": "false"}) is False
    assert from_wire({"$t": "nil"}) is None
    assert from_wire({"$t": "t"}) is True


def test_unbound_tag_decodes_to_symbol() -> None:
    # 无默认值的 table 缺键返回 unbound 符号，它无法作为变量值传输，用独立标签承载。
    value = from_wire({"$t": "unbound"})
    assert isinstance(value, Symbol)
    assert value == "unbound"


def test_bytes_are_rejected() -> None:
    with pytest.raises(TypeError):
        to_wire(b"abc")


def test_table_keys_do_not_collide() -> None:
    table = SkillTable(
        [
            (1, "int"),
            (1.0, "float"),
            (True, "bool"),
            (Symbol("1"), "symbol"),
            ("1", "str"),
        ]
    )
    assert table[1] == "int"
    assert table[1.0] == "float"
    assert table[True] == "bool"
    assert table[Symbol("1")] == "symbol"
    assert table["1"] == "str"
    with pytest.raises(TableKeyNotConvertible):
        table._to_dict()


def test_table_helpers_do_not_shadow_keys() -> None:
    table = SkillTable([("keys", 1), ("values", 2), ("items", 3), ("get", 4)])
    assert table["keys"] == 1
    assert table["values"] == 2
    assert table["items"] == 3
    assert table["get"] == 4
    assert table.keys == Symbol("unbound")
    assert table._keys() == ["keys", "values", "items", "get"]
    assert table._get("keys") == 1
    assert table._get("missing", 9) == 9
    assert "keys" in table


def test_opaque_envelope() -> None:
    value = from_wire({"$t": "opaque", "class": "dbObject", "repr": "db:0x1"})
    assert value == Opaque(repr="db:0x1", skill_class="dbObject")


def test_ref_and_xfer_envelopes() -> None:
    ref = from_wire({"$ref": "r_1", "kind": "db", "type": "dbObject", "repr": "db:0x1"})
    assert ref == WireRef("r_1", "db", "dbObject", "db:0x1")
    assert ref.repr_live is True
    static_ref = from_wire(
        {
            "$ref": "r_2",
            "kind": "db",
            "type": "dbObject",
            "repr": "db:0x2",
            "repr_live": False,
        }
    )
    assert static_ref.repr_live is False
    assert from_wire({"$ref": "r_3", "repr_live": "false"}).repr_live is True
    xfer = from_wire({"$xfer": "t_1", "kind": "list", "total": 42})
    assert xfer == XferRef("t_1", "list", 42)
    assert from_wire({"$xfer": "t_2", "kind": "string"}) == XferRef("t_2", "string", None)


def test_table_wire_roundtrip_keeps_types() -> None:
    table = SkillTable([(Symbol("a"), 1), ("a", 2)])
    wire = to_wire(table)
    assert wire["$t"] == "table"
    restored = from_wire(wire)
    assert isinstance(restored, SkillTable)
    assert restored[Symbol("a")] == 1
    assert restored["a"] == 2


def test_live_table_encodes_reference() -> None:
    table = SkillTable(instance=cast(InstanceLike, object()), ref_id="t_1")
    wire = to_wire(table)
    assert wire == {"$ref": "t_1", "kind": "table", "type": "table", "repr": ""}


def test_table_attribute_uses_symbol_key() -> None:
    table = SkillTable([(Symbol("a"), 1), ("a", 2)])
    assert table.a == 1
    assert table["a"] == 2
    table.a = 3
    table["a"] = 4
    assert table[Symbol("a")] == 3
    assert table["a"] == 4


def test_local_table_missing_key_returns_unbound_symbol() -> None:
    # 本地字面量在 SKILL 侧是无默认值的 table，缺键与远端读取保持一致。
    table = SkillTable([(Symbol("a"), 1)])
    value = table.missing
    assert isinstance(value, Symbol)
    assert value == "unbound"
