"""Shared helpers for ``Client.run`` and the Bridge run service."""

from __future__ import annotations

import base64
import binascii
import codecs
import locale
import math
import os
import sys
from collections.abc import Mapping
from typing import Any

_BYTES_KEY = "$bytes"


def default_encoding() -> str:
    """Return the same default text encoding as ``subprocess``."""

    # 与 subprocess._text_encoding() 保持一致：UTF-8 模式优先于 locale。
    if sys.flags.utf8_mode:
        return "utf-8"
    getencoding = getattr(locale, "getencoding", None)
    if getencoding is not None:
        return getencoding()
    return locale.getpreferredencoding(False)


def is_text_mode(text: bool | None, encoding: str | None, errors: str | None) -> bool:
    return bool(text or encoding or errors)


def validate_shell_args(args: Any, shell: bool) -> None:
    # 与 subprocess.Popen 一致：顶层 PathLike 不能直接作为 shell 命令。
    if shell and isinstance(args, os.PathLike) and not isinstance(args, (str, bytes)):
        raise TypeError("path-like args is not allowed when shell is true")


def normalize_timeout(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a number or None")
    value = float(timeout)
    if not math.isfinite(value):
        raise ValueError("timeout must be finite")
    return value


def validate_text_options(
    encoding: str | None,
    errors: str | None,
    *,
    text_mode: bool,
) -> None:
    if not text_mode:
        return
    if encoding is not None:
        if not isinstance(encoding, str):
            raise TypeError("encoding must be str or None")
        validate_encoding(encoding)
    if errors is not None and not isinstance(errors, str):
        raise TypeError("errors must be str or None")


def validate_encoding(encoding: str) -> None:
    # 空字节串 decode 不会触发 codec 查找，因此必须在启动命令前显式校验。
    codecs.lookup(encoding)


def resolve_encoding(encoding: str | None, server_encoding: str | None) -> str:
    if encoding is not None:
        return encoding
    return server_encoding or default_encoding()


def resolve_errors(errors: str | None) -> str:
    return "strict" if errors is None else errors


def encode_input(
    data: str | bytes | bytearray | memoryview | None,
    *,
    text_mode: bool,
    encoding: str,
    errors: str,
    translate_newlines: bool = False,
) -> bytes | None:
    if data is None:
        return None
    validate_input(data, text_mode=text_mode)
    if text_mode:
        assert isinstance(data, str)
        if data == "":
            # 标准库在空文本输入时不会调用 write，因此 utf-16 等带 BOM 的编码也不产生前导字节。
            return b""
        if translate_newlines:
            # 本地模式与 subprocess 的 TextIOWrapper 一致：Windows 写入时把 \n 转成 os.linesep。
            data = data.replace("\n", os.linesep)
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


def decode_timeout_output(
    data: bytes,
    *,
    text_mode: bool,
    encoding: str,
    errors: str,
) -> bytes | str | None:
    if not text_mode:
        return data
    try:
        return decode_output(data, text_mode=True, encoding=encoding, errors=errors)
    except (UnicodeError, LookupError):
        # 超时语义优先；无法严格解码的部分输出按标准库语义返回 None。
        return None


def wire_value(value: Any) -> Any:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return {_BYTES_KEY: base64.b64encode(bytes(value)).decode("ascii")}
    raise TypeError("argument must be str, bytes, or os.PathLike")


def wire_args(args: Any) -> Any:
    if isinstance(args, (bytearray, memoryview)):
        raise TypeError("args must be a str, bytes, os.PathLike, or a sequence of those")
    if isinstance(args, (str, bytes, os.PathLike)):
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
