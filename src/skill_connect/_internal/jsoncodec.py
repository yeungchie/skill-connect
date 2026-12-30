"""Unified JSON encode/decode entry points for skill-connect."""

from __future__ import annotations

import json as _json
from typing import Any, Callable


class JSONDecodeError(ValueError):
    """Backend-independent JSON decode error."""


def loads(value: str | bytes | bytearray) -> Any:
    """Decode a JSON document through the single JSON backend entry."""

    try:
        return _json.loads(value)
    except (UnicodeDecodeError, _json.JSONDecodeError) as exc:
        raise JSONDecodeError(str(exc)) from exc


def dumps(
    value: Any,
    *,
    ensure_ascii: bool = True,
    separators: tuple[str, str] | None = None,
    sort_keys: bool = False,
    indent: int | None = None,
    allow_nan: bool = True,
    default: Callable[[Any], Any] | None = None,
) -> str:
    """Encode a value to JSON text through the single JSON backend entry."""

    return _json.dumps(
        value,
        ensure_ascii=ensure_ascii,
        separators=separators,
        sort_keys=sort_keys,
        indent=indent,
        allow_nan=allow_nan,
        default=default,
    )


def dumps_bytes(
    value: Any,
    *,
    ensure_ascii: bool = True,
    separators: tuple[str, str] | None = None,
    sort_keys: bool = False,
    indent: int | None = None,
    allow_nan: bool = True,
    default: Callable[[Any], Any] | None = None,
    errors: str = "strict",
) -> bytes:
    """Encode a value to UTF-8 JSON bytes through the single backend entry."""

    return dumps(
        value,
        ensure_ascii=ensure_ascii,
        separators=separators,
        sort_keys=sort_keys,
        indent=indent,
        allow_nan=allow_nan,
        default=default,
    ).encode("utf-8", errors)
