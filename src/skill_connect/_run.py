"""Shared helpers for ``Client.run`` and the Bridge run service."""

import base64
import binascii
import locale
import os
from collections.abc import Mapping
from typing import Any

_BYTES_KEY = "$bytes"


def is_text_mode(text: bool | None, encoding: str | None, errors: str | None) -> bool:
    return bool(text or encoding or errors)


def resolve_encoding(encoding: str | None, server_encoding: str | None) -> str:
    return encoding or server_encoding or locale.getpreferredencoding(False)


def resolve_errors(errors: str | None) -> str:
    return errors or "strict"


def encode_input(
    data: str | bytes | bytearray | memoryview | None,
    *,
    text_mode: bool,
    encoding: str,
    errors: str,
) -> bytes | None:
    if data is None:
        return None
    validate_input(data, text_mode=text_mode)
    if text_mode:
        assert isinstance(data, str)
        return data.encode(encoding, errors)
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    raise TypeError("input must be bytes-like when text mode is disabled")


def validate_input(
    data: str | bytes | bytearray | memoryview | None,
    *,
    text_mode: bool,
) -> None:
    if data is None:
        return
    if text_mode:
        if not isinstance(data, str):
            raise TypeError("input must be str in text mode")
        return
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("input must be bytes-like when text mode is disabled")


def decode_output(
    data: bytes,
    *,
    text_mode: bool,
    encoding: str,
    errors: str,
) -> bytes | str:
    if not text_mode:
        return data
    # 与 subprocess 的文本模式一致：TextIOWrapper 使用通用换行转换。
    return data.decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")


def wire_value(value: Any) -> Any:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {_BYTES_KEY: base64.b64encode(bytes(value)).decode("ascii")}
    raise TypeError("argument must be str, bytes, or os.PathLike")


def wire_args(args: Any) -> Any:
    if isinstance(args, (str, bytes, bytearray, memoryview, os.PathLike)):
        return wire_value(args)
    try:
        items = list(args)
    except TypeError as exc:
        raise TypeError("args must be a str, bytes, os.PathLike, or a sequence of those") from exc
    return [wire_value(item) for item in items]


def unwire_value(value: Any) -> str | bytes:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and set(value) == {_BYTES_KEY}:
        encoded = value.get(_BYTES_KEY)
        if not isinstance(encoded, str):
            raise ValueError("invalid $bytes value")
        try:
            return base64.b64decode(encoded.encode("ascii"), validate=True)
        except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
            raise ValueError("invalid $bytes value") from exc
    raise ValueError("invalid wire value")


def unwire_args(value: Any) -> str | bytes | list[str | bytes]:
    if isinstance(value, list):
        return [unwire_value(item) for item in value]
    return unwire_value(value)


def wire_cwd(value: Any) -> Any:
    if value is None:
        return None
    return wire_value(value)


def unwire_cwd(value: Any) -> str | bytes | None:
    if value is None:
        return None
    return unwire_value(value)


def wire_env(env: Any) -> dict[str, str] | None:
    if env is None:
        return None
    if not isinstance(env, Mapping):
        raise TypeError("env must be a mapping of str to str")
    result: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("env must be a mapping of str to str")
        result[key] = value
    return result


def encode_bytes(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode_bytes(value: Any) -> bytes:
    if not isinstance(value, str):
        raise ValueError("byte payload must be base64 text")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise ValueError("invalid base64 byte payload") from exc
