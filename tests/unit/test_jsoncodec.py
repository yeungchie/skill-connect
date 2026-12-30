from __future__ import annotations

import pytest

from skill_connect._internal import jsoncodec


def test_jsoncodec_roundtrip_and_options() -> None:
    value = {"b": "中文", "a": [1, True, None]}
    text = jsoncodec.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    assert text == '{"a":[1,true,null],"b":"中文"}'
    assert jsoncodec.loads(text) == value
    bytes_data = jsoncodec.dumps_bytes(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    assert bytes_data == text.encode("utf-8")


def test_jsoncodec_dumps_bytes_backslashreplace_lone_surrogate() -> None:
    data = jsoncodec.dumps_bytes(
        {"name": "bad\udcffname"},
        ensure_ascii=False,
        separators=(",", ":"),
        errors="backslashreplace",
    )
    assert data == b'{"name":"bad\\udcffname"}'
    assert jsoncodec.loads(data) == {"name": "bad\udcffname"}


@pytest.mark.parametrize("raw", ["{bad", b"\xff"])
def test_jsoncodec_loads_raises_unified_decode_error(raw: str | bytes) -> None:
    with pytest.raises(jsoncodec.JSONDecodeError):
        jsoncodec.loads(raw)


def test_jsoncodec_explicit_options() -> None:
    assert jsoncodec.dumps({"a": 1}, indent=2) == '{\n  "a": 1\n}'
    with pytest.raises(ValueError):
        jsoncodec.dumps({"a": float("nan")}, allow_nan=False)
    assert jsoncodec.loads(jsoncodec.dumps({"a": object()}, default=str))["a"].startswith(
        "<object object at "
    )
