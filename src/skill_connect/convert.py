"""Python <-> wire value conversion.

Wire envelopes are defined in the protocol document; this module implements the
subset needed by M1 and leaves object references to the ``values`` package.
"""

import base64
from typing import Any

from .values import Opaque, SkillTable, Symbol, WireRef, XferRef


def to_wire(value: Any, *, expand_tables: bool = False) -> Any:
    hook = getattr(value, "__wire__", None)
    if hook is not None:
        return hook()
    if value is None:
        return None
    if value is True:
        return {"$t": "t"}
    if value is False:
        return []
    if isinstance(value, Symbol):
        return {"$t": "sym", "v": str(value)}
    if isinstance(value, (int, float, str)):
        return value
    if isinstance(value, bytes):
        raise TypeError("bytes values are not supported by the SKILL bridge")
    if isinstance(value, (list, tuple)):
        return [to_wire(item, expand_tables=expand_tables) for item in value]
    if isinstance(value, SkillTable):
        if value._live:
            if expand_tables:
                return {
                    "$t": "table",
                    "v": [
                        [
                            to_wire(key, expand_tables=True),
                            to_wire(item, expand_tables=True),
                        ]
                        for key, item in value._to_entries()
                    ],
                }
            return {
                "$ref": value._reference,
                "kind": "table",
                "type": "table",
                "repr": "",
            }
        return {
            "$t": "table",
            "v": [
                [
                    to_wire(key, expand_tables=expand_tables),
                    to_wire(item, expand_tables=expand_tables),
                ]
                for key, item in value._to_entries()
            ],
        }
    if isinstance(value, dict):
        return {
            "$t": "table",
            "v": [
                [
                    to_wire(key, expand_tables=expand_tables),
                    to_wire(item, expand_tables=expand_tables),
                ]
                for key, item in value.items()
            ],
        }
    raise TypeError(f"cannot convert {type(value).__name__} to a SKILL value")


def from_wire(value: Any) -> Any:
    if isinstance(value, list):
        return [from_wire(item) for item in value]
    if not isinstance(value, dict):
        return value
    tag = value.get("$t")
    if tag is None:
        ref_id = value.get("$ref")
        if ref_id is not None:
            # 旧服务端没有 repr_live 字段，按动态处理以保持原行为。
            repr_live = value.get("repr_live", True)
            return WireRef(
                ref_id=str(ref_id),
                kind=str(value.get("kind", "other")),
                skill_class=value.get("type"),
                repr=str(value.get("repr", "")),
                repr_live=repr_live if isinstance(repr_live, bool) else True,
            )
        xfer_id = value.get("$xfer")
        if xfer_id is not None:
            total = value.get("total")
            return XferRef(
                xfer_id=str(xfer_id),
                kind=str(value.get("kind", "list")),
                total=int(total) if isinstance(total, int) else None,
            )
        return {key: from_wire(item) for key, item in value.items()}
    if tag == "t":
        return True
    if tag == "false":
        return False
    if tag == "nil":
        return None
    if tag == "sym":
        return Symbol(str(value.get("v", "")))
    if tag == "unbound":
        # SKILL 的 unbound 符号无法存进变量，单独用标签传输。
        return Symbol("unbound")
    if tag == "b64":
        return base64.b64decode(value.get("v", ""))
    if tag == "list":
        return [from_wire(item) for item in value.get("v", [])]
    if tag == "table":
        entries = []
        for pair in value.get("v", []):
            if not isinstance(pair, list) or len(pair) != 2:
                continue
            entries.append((from_wire(pair[0]), from_wire(pair[1])))
        return SkillTable(entries)
    if tag == "opaque":
        return Opaque(
            repr=str(value.get("repr", "")),
            skill_class=value.get("class"),
        )
    if tag == "plist":
        return [from_wire(item) for item in value.get("v", [])]
    return {key: from_wire(item) for key, item in value.items()}
