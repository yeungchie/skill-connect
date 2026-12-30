"""JSON-safe previews and truncation metadata for MCP tool output."""

from __future__ import annotations

import base64
import math
from dataclasses import dataclass
from typing import Any

from .._internal import jsoncodec
from ..values.wire import Symbol


@dataclass(frozen=True)
class PreviewLimits:
    """Bound tool output so AI clients never receive unbounded payloads."""

    max_text_bytes: int = 64 * 1024
    max_structured_bytes: int = 64 * 1024
    max_items: int = 200
    max_depth: int = 8
    max_string_chars: int = 8 * 1024
    max_bytes_preview: int = 1024


DEFAULT_LIMITS = PreviewLimits()


class _State:
    __slots__ = ("limits", "truncated")

    def __init__(self, limits: PreviewLimits) -> None:
        self.limits = limits
        self.truncated = False


def _dump(value: Any) -> str:
    return jsoncodec.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _truncated_string(value: str, state: _State) -> Any:
    limit = state.limits.max_string_chars
    if len(value) <= limit:
        return value
    state.truncated = True
    return {"$type": "string", "length": len(value), "preview": value[:limit]}


def _preview_text(value: Any, state: _State) -> str:
    try:
        text = repr(value)
    except Exception:
        text = "<unavailable>"
    limit = state.limits.max_string_chars
    if len(text) > limit:
        state.truncated = True
        return text[:limit]
    return text


def _is_live_value(value: Any) -> bool:
    module = type(value).__module__ or ""
    return module == "skill_connect.values" or module.startswith("skill_connect.values.")


def _convert(value: Any, state: _State, depth: int) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        if math.isnan(value):
            text = "nan"
        elif value > 0:
            text = "inf"
        else:
            text = "-inf"
        return {"$type": "float", "value": text}
    if isinstance(value, Symbol):
        state.truncated = state.truncated or len(str(value)) > state.limits.max_string_chars
        return {"$type": "symbol", "value": _truncated_string(str(value), state)}
    if isinstance(value, str):
        return _truncated_string(value, state)
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        limit = state.limits.max_bytes_preview
        preview = raw[:limit]
        if len(raw) > limit:
            state.truncated = True
        return {
            "$type": "bytes",
            "size": len(raw),
            "base64": base64.b64encode(preview).decode("ascii"),
            "preview_truncated": len(raw) > limit,
        }
    if isinstance(value, (list, tuple)):
        if depth >= state.limits.max_depth:
            state.truncated = True
            return {
                "$type": type(value).__name__,
                "length": len(value),
                "truncated": True,
                "reason": "max_depth",
            }
        limit = state.limits.max_items
        if len(value) > limit:
            state.truncated = True
            return {
                "$type": type(value).__name__,
                "length": len(value),
                "items": [_convert(item, state, depth + 1) for item in value[:limit]],
                "truncated": True,
                "reason": "max_items",
            }
        return [_convert(item, state, depth + 1) for item in value]
    if isinstance(value, dict):
        if depth >= state.limits.max_depth:
            state.truncated = True
            return {
                "$type": "dict",
                "length": len(value),
                "truncated": True,
                "reason": "max_depth",
            }
        limit = state.limits.max_items
        items = list(value.items())
        truncated = len(items) > limit
        entries: dict[str, Any] = {}
        for key, item in items[:limit]:
            key_text = str(key) if isinstance(key, str) else _preview_text(key, state)
            entries[key_text] = _convert(item, state, depth + 1)
        if truncated:
            state.truncated = True
            return {
                "$type": "dict",
                "length": len(value),
                "entries": entries,
                "truncated": True,
                "reason": "max_items",
            }
        return entries

    preview = _preview_text(value, state)
    result: dict[str, Any] = {"$type": type(value).__name__, "preview": preview}
    if _is_live_value(value):
        result["live"] = True
    return result


def json_safe(value: Any, limits: PreviewLimits = DEFAULT_LIMITS) -> tuple[Any, bool]:
    """Convert a Python/SKILL value into a bounded JSON-serializable preview."""

    state = _State(limits)
    converted = _convert(value, state, 0)
    return converted, state.truncated


def truncate_text(text: str, max_bytes: int) -> str:
    """Truncate to a UTF-8 byte budget, appending a visible marker."""

    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "\n…[truncated]"
    budget = max(0, max_bytes - len(suffix.encode("utf-8")))
    if budget == 0:
        return suffix.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if len(text[:middle].encode("utf-8")) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[:low] + suffix


def _encoded_size(value: Any) -> int:
    return len(_dump(value).encode("utf-8"))


def fit_structured(
    payload: dict[str, Any], limits: PreviewLimits = DEFAULT_LIMITS
) -> dict[str, Any]:
    """Return ``payload`` if it fits the structured byte budget, otherwise a bounded version."""

    if _encoded_size(payload) <= limits.max_structured_bytes:
        return payload

    out = dict(payload)
    out["truncated"] = True
    truncation = dict(out.get("truncation") or {})
    truncation["reason"] = "structured_size_limit"
    truncation["max_structured_bytes"] = limits.max_structured_bytes
    out["truncation"] = truncation

    preview_source = ""
    if "value" in out:
        try:
            preview_source = _dump(out["value"])
        except (TypeError, ValueError):
            preview_source = repr(out["value"])

    for preview_chars in (512, 256, 128, 64, 32, 0):
        candidate = dict(out)
        if "value" in candidate:
            candidate["value"] = {
                "$truncated": True,
                "reason": "structured_size_limit",
                "preview": preview_source[:preview_chars],
            }
        error = candidate.get("error")
        if isinstance(error, dict) and error.get("details"):
            error = dict(error)
            error["details"] = {"$truncated": True, "reason": "structured_size_limit"}
            candidate["error"] = error
        if _encoded_size(candidate) <= limits.max_structured_bytes:
            return candidate

    minimal: dict[str, Any] = {
        "ok": out.get("ok", False),
        "status": out.get("status", "error"),
        "truncated": True,
        "truncation": {"reason": "structured_size_limit"},
    }
    error = out.get("error")
    if isinstance(error, dict):
        minimal["error"] = {
            "code": str(error.get("code", "ERROR"))[:64],
            "message": str(error.get("message", ""))[:128],
        }
    if _encoded_size(minimal) <= limits.max_structured_bytes:
        return minimal
    return {
        "ok": bool(out.get("ok", False)),
        "truncated": True,
        "truncation": {"reason": "structured_size_limit"},
    }


def render_text(payload: dict[str, Any], limits: PreviewLimits = DEFAULT_LIMITS) -> str:
    """Render structured content to one bounded text block for text-only MCP clients."""

    try:
        text = _dump(payload)
    except (TypeError, ValueError):
        text = str(payload)
    return truncate_text(text, limits.max_text_bytes)
