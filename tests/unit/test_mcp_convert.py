from __future__ import annotations

import json

import pytest

from skill_connect.mcp.convert import (
    PreviewLimits,
    fit_structured,
    json_safe,
    truncate_text,
)
from skill_connect.values import Symbol


class _BrokenRepr:
    def __repr__(self) -> str:
        raise RuntimeError("cannot render")


def test_json_safe_keeps_plain_json_values() -> None:
    value = {"a": [1, "x", True, None, 1.5, {"b": 2}]}

    converted, truncated = json_safe(value)

    assert converted == value
    assert truncated is False


def test_json_safe_marks_special_values() -> None:
    converted, truncated = json_safe([Symbol("foo"), float("nan"), float("inf"), b"\x00\x01\x02"])

    assert converted[0] == {"$type": "symbol", "value": "foo"}
    assert converted[1] == {"$type": "float", "value": "nan"}
    assert converted[2] == {"$type": "float", "value": "inf"}
    assert converted[3]["$type"] == "bytes"
    assert converted[3]["size"] == 3
    assert truncated is False
    json.dumps(converted, allow_nan=False)


def test_json_safe_truncates_long_strings_and_large_lists() -> None:
    limits = PreviewLimits(max_items=2, max_string_chars=4)

    text, text_truncated = json_safe("abcdefgh", limits)
    items, list_truncated = json_safe([1, 2, 3, 4], limits)

    assert text == {"$type": "string", "length": 8, "preview": "abcd"}
    assert text_truncated is True
    assert items == {
        "$type": "list",
        "length": 4,
        "items": [1, 2],
        "truncated": True,
        "reason": "max_items",
    }
    assert list_truncated is True


def test_json_safe_limits_depth_and_dict_items() -> None:
    limits = PreviewLimits(max_items=1, max_depth=2)

    nested, nested_truncated = json_safe([[[1]]], limits)
    mapping, mapping_truncated = json_safe({"a": 1, "b": 2}, limits)

    assert nested_truncated is True
    assert nested[0][0]["reason"] == "max_depth"
    assert mapping == {
        "$type": "dict",
        "length": 2,
        "entries": {"a": 1},
        "truncated": True,
        "reason": "max_items",
    }
    assert mapping_truncated is True


def test_json_safe_handles_unrenderable_objects() -> None:
    converted, truncated = json_safe(_BrokenRepr())

    assert converted == {"$type": "_BrokenRepr", "preview": "<unavailable>"}
    assert truncated is False


def test_fit_structured_shrinks_oversized_payload() -> None:
    limits = PreviewLimits(max_structured_bytes=256, max_text_bytes=128)
    payload = {
        "ok": True,
        "status": "ok",
        "value": "x" * 4000,
        "request_id": "r_123",
    }

    fitted = fit_structured(payload, limits)

    encoded = json.dumps(fitted, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= limits.max_structured_bytes
    assert fitted["truncated"] is True
    assert fitted["truncation"]["reason"] == "structured_size_limit"
    assert fitted["request_id"] == "r_123"
    assert fitted["value"]["$truncated"] is True


def test_fit_structured_keeps_small_payload_unchanged() -> None:
    payload = {"ok": True, "status": "ok", "value": [1, 2, 3]}

    assert fit_structured(payload) == payload


def test_truncate_text_respects_utf8_byte_budget() -> None:
    text = "中文" * 100
    result = truncate_text(text, 40)

    assert result.endswith("…[truncated]")
    assert len(result.encode("utf-8")) <= 40
    assert result.startswith("中")


@pytest.mark.parametrize("value", [None, True, False, 0, 1, -3, 1.25, "text"])
def test_json_safe_scalars_are_unchanged(value: object) -> None:
    converted, truncated = json_safe(value)
    assert converted == value
    assert truncated is False
