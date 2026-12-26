"""Instance handle: requests, wire assembly and argument upload."""

from __future__ import annotations

import contextlib
import hashlib
import json
import keyword
import math
import os
import posixpath
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

from . import _file, protocol
from ._runtime import normalize_code, process_alive
from .convert import from_wire, to_wire
from .errors import (
    ArgTooLarge,
    InstanceGone,
    ProtocolError,
    SessionGone,
    SkillConnectError,
    SkillTimeout,
    TransportError,
    WireError,
    exception_for,
)
from .result import BusyStatus, Result, _int_or_none, _result_from_message
from .transport import Transport
from .values import (
    BoundSymbol,
    NamespaceCollection,
    SkillList,
    SkillObject,
    SkillTable,
    Symbol,
    WireRef,
    XferRef,
)

if TYPE_CHECKING:
    from .client import Client


def wrap_code(code: str) -> str:
    return f"progn(\n{code}\n)"


_RELEASE_BATCH_SIZE = 256
_EXIT_RESPONSE_GRACE = 2.0
_SIDEBAND_RESPONSE_GRACE = 2.0


class Instance:
    def __init__(self, client: Client, code: str, label: str | None = None) -> None:
        self.client = client
        self.code = normalize_code(code)
        self.display = protocol.display_code(self.code)
        self.label = label
        # 同一 Instance 的请求、上传与 namespace 缓存共用这把可重入锁。
        self._lock = threading.RLock()
        self._closed = False
        # 只有显式 exit() 确认服务端退出后才置位；close() 仅是本地解绑。
        self._exited = False
        self._transport_obj: Transport | None = None
        self._session_id: str | None = None
        self._headless: Any | None = None
        self._releases: list[str] = []
        self._release_lock = threading.Lock()
        self._official_functions: tuple[str, ...] | None = None
        self._namespace = NamespaceCollection(self)
        client._register_instance(self)

    @property
    def namespace(self) -> NamespaceCollection:
        return self._namespace

    @property
    def session_id(self) -> str | None:
        """该 Instance 数据连接的会话 ID；尚未连接时为 None。"""

        return self._session_id

    def _ensure_open(self) -> None:
        if self._closed or self.client._closed:
            raise SessionGone("instance is closed")

    def diagnose(self, timeout: float = 5.0) -> Any:
        """Read Agent/queue/X11 diagnostics without taking the instance request lock."""

        value = _validate_exit_timeout(timeout)
        reply = self._sideband_request(protocol.X11_DIAGNOSE, timeout=value)
        from .diagnostics import Diagnosis

        return Diagnosis.from_wire(reply.get("value"))

    def screenshot(
        self,
        scope: str = "window",
        window_id: int | None = None,
        margin: int = 0,
        include_cursor: bool = True,
        timeout: float = 10.0,
    ) -> Any:
        """Capture a screenshot over the X11 sideband without taking ``Instance._lock``."""

        if not isinstance(scope, str):
            raise TypeError("scope must be a string")
        if scope not in {"content", "window", "screen"}:
            raise ValueError("scope must be 'content', 'window', or 'screen'")
        if window_id is not None:
            if isinstance(window_id, bool) or not isinstance(window_id, int):
                raise TypeError("window_id must be an integer or None")
            if window_id <= 0:
                raise ValueError("window_id must be positive")
        if isinstance(margin, bool) or not isinstance(margin, int):
            raise TypeError("margin must be an integer")
        if margin < 0:
            raise ValueError("margin must be >= 0")
        if not isinstance(include_cursor, bool):
            raise TypeError("include_cursor must be a boolean")
        value = _validate_exit_timeout(timeout)
        return self._sideband_request(
            protocol.X11_SCREENSHOT,
            timeout=value,
            extra={
                "scope": scope,
                "window_id": window_id,
                "margin": margin,
                "include_cursor": include_cursor,
            },
            binary=True,
        )

    def _sideband_request(
        self,
        kind: str,
        *,
        timeout: float,
        extra: dict[str, Any] | None = None,
        binary: bool = False,
    ) -> Any:
        """Send a sideband request without acquiring ``Instance._lock``.

        Sideband replies are routed by request_id on the existing transport.
        The wait loop uses short slices so closing the instance or client wakes
        the caller promptly even when a shared remote transport stays open.
        """

        self._ensure_open()
        request_id = protocol.new_request_id()
        message: dict[str, Any] = {
            "type": kind,
            "request_id": request_id,
            "instance": self.display,
            "timeout": float(timeout),
        }
        if extra:
            message.update(extra)
        transport = self._transport()
        replies = transport.expect(request_id)
        deadline = time.monotonic() + float(timeout) + _SIDEBAND_RESPONSE_GRACE
        assembler: _ScreenshotAssembler | None = None
        try:
            self.client._trace(message)
            self._send(transport, message)
            while True:
                if self._closed or self.client._closed:
                    raise SessionGone("instance is closed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    from .errors import X11Timeout

                    raise X11Timeout(f"{kind} timed out after {float(timeout):g}s")
                try:
                    reply = replies.get(timeout=min(0.1, remaining))
                except queue.Empty:
                    continue
                if reply is None:
                    if self._closed or self.client._closed:
                        raise SessionGone("instance is closed")
                    if self.client.is_local:
                        self.client._abandon_instance(self)
                        raise InstanceGone(f"instance {self.display} is gone (connection closed)")
                    self.client._on_transport_failure()
                    raise SessionGone("connection closed while waiting for a reply")
                if isinstance(reply, BaseException):
                    if self._closed or self.client._closed:
                        raise SessionGone("instance is closed") from reply
                    if self.client.is_local:
                        self.client._abandon_instance(self)
                    else:
                        self.client._on_transport_failure()
                    if isinstance(reply, WireError):
                        raise reply
                    raise TransportError(str(reply)) from reply
                if isinstance(reply, protocol.BinaryFrame):
                    if not binary or assembler is None:
                        raise ProtocolError(f"unexpected binary reply for {kind}")
                    assembler.add(reply.meta, reply.data)
                    continue
                reply_kind = reply.get("type")
                if reply_kind == protocol.ERROR:
                    error = reply.get("error") or {}
                    code = str(error.get("code", "SKILL_ERROR"))
                    text = str(error.get("message", "request failed"))
                    if code == "PROTOCOL_ERROR" and text.startswith(
                        f"unsupported message type: {kind}"
                    ):
                        from .errors import X11Unavailable

                        raise X11Unavailable(
                            f"server does not support {kind}; update skill-connect on the "
                            "server and restart Virtuoso/agent before retrying",
                            code="X11_UNAVAILABLE",
                            details={**dict(error.get("details") or {}), "kind": kind},
                            request_id=request_id,
                        )
                    raise exception_for(
                        code,
                        text,
                        details=dict(error.get("details") or {}),
                        request_id=request_id,
                        retryable=bool(error.get("retryable", False)),
                    )
                if binary:
                    if reply_kind == protocol.RES_BINARY_BEGIN:
                        if assembler is not None:
                            raise ProtocolError(f"duplicate {protocol.RES_BINARY_BEGIN}")
                        assembler = _ScreenshotAssembler(reply, request_id)
                        continue
                    if reply_kind == protocol.RES_BINARY_END:
                        if assembler is None:
                            raise ProtocolError(
                                f"{protocol.RES_BINARY_END} without {protocol.RES_BINARY_BEGIN}"
                            )
                        return assembler.finish(reply)
                    raise ProtocolError(f"unexpected reply for {kind}: {reply_kind!r}")
                if reply_kind == protocol.RES_DATA:
                    return reply
                raise ProtocolError(f"unexpected reply for {kind}: {reply_kind!r}")
        finally:
            transport.release(request_id)

    def _load_official_functions(self) -> tuple[str, ...]:
        """拉取并缓存 IL 官方函数名，供本地补全使用。"""

        with self._lock:
            cached = self._official_functions
            if cached is not None:
                return cached
            value = self._op("official_functions")
            if not isinstance(value, list):
                raise ProtocolError("server returned an invalid official function list")
            names: list[str] = []
            seen: set[str] = set()
            for item in value:
                if not isinstance(item, str):
                    raise ProtocolError(f"server returned invalid official function name: {item!r}")
                if not item.isidentifier() or item.startswith("_") or keyword.iskeyword(item):
                    continue
                if item not in seen:
                    seen.add(item)
                    names.append(item)
            result = tuple(names)
            self._official_functions = result
            return result

    def _transport(self) -> Transport:
        self._ensure_open()
        if self._transport_obj is not None:
            return self._transport_obj
        return self.client._transport_for_instance(self)

    def _send(self, transport: Transport, message: dict[str, Any]) -> None:
        try:
            transport.send(message)
        except (TransportError, WireError) as exc:
            if self._closed or self.client._closed:
                raise SessionGone("instance is closed") from exc
            if self.client.is_local:
                # 本地实例的 socket 断了只影响它自己；其它实例仍可继续使用。
                self.client._abandon_instance(self)
            else:
                self.client._on_transport_failure()
            raise

    def _release(self, ref_id: str, *, flush: bool = False) -> None:
        """把引用 ID 排入本 Instance 的队列，攒批后发送。"""

        with self._release_lock:
            if self._closed or self.client._closed:
                return
            self._releases.append(ref_id)
            if not flush and len(self._releases) < _RELEASE_BATCH_SIZE:
                return
            batch = self._releases[:]
            self._releases.clear()
        self._flush_release_batch(batch)

    def flush_releases(self) -> None:
        with self._release_lock:
            if self._closed or self.client._closed or not self._releases:
                return
            batch = self._releases[:]
            self._releases.clear()
        self._flush_release_batch(batch)

    def _flush_release_batch(self, ref_ids: list[str]) -> None:
        if not ref_ids:
            return
        transport = self._transport_obj
        if transport is None:
            # 还没建立连接就说明服务端没有该会话的引用，直接丢弃即可。
            return
        # 引用释放不能阻塞在另一个线程的请求上；拿不到锁就留待下一次请求前冲刷。
        if not self._lock.acquire(blocking=False):
            with self._release_lock:
                self._releases[0:0] = ref_ids
            return
        try:
            frame = {
                "type": protocol.RELEASE_BATCH,
                "instance": self.display,
                "ref_ids": ref_ids,
            }
            self.client._trace(frame)
            transport.send(frame)
        except Exception:
            # 断连、解释器退出或 transport 已关闭时无需补救：
            # 会话结束时服务端会通过 RELEASE_SESSION 统一回收。
            pass
        finally:
            self._lock.release()

    def exec(
        self,
        code: str,
        *,
        timeout: float = 30.0,
        queue: bool = True,
        wrap: bool = True,
    ) -> Result:
        request_id = protocol.new_request_id()
        payload = wrap_code(code) if wrap else code
        return self._request(
            {
                "type": protocol.EXEC,
                "request_id": request_id,
                "instance": self.display,
                "code": payload,
                "expr": code,
                "wrap": False,
                "timeout": float(timeout),
                "queue": bool(queue),
            },
            timeout=timeout + 60.0,
        )

    def busy(self, timeout: float = 1.0) -> BusyStatus:
        with self._lock:
            self._ensure_open()
            request_id = protocol.new_request_id()
            self.flush_releases()
            transport = self._transport()
            frame = {
                "type": protocol.BUSY,
                "request_id": request_id,
                "instance": self.display,
                "timeout": float(timeout),
            }
            message = self.client._roundtrip(
                transport,
                frame,
                {protocol.BUSY},
                timeout=timeout + 5.0,
                instance=self,
            )
            return BusyStatus(
                state=str(message.get("state", "unknown")),
                queue_depth=int(message.get("queue_depth", 0)),
                running_request=message.get("running_request"),
                waited_ms=int(message.get("waited_ms", 0)),
            )

    def query(self, request_id: str) -> Result:
        return self._request(
            {
                "type": protocol.QUERY,
                "request_id": request_id,
                "instance": self.display,
            },
            timeout=15.0,
        )

    def open(
        self,
        file: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        """Open a file with relative paths resolved against Virtuoso's current workdir."""

        self._ensure_open()
        prepared = _file.prepare_open(file, mode, buffering, encoding, errors, newline)
        if self.client.is_local:
            is_absolute = os.path.isabs(prepared.file)
        else:
            # 服务端固定部署在 Linux，远程路径按 POSIX 语义判断，不能用客户端 OS 规则。
            is_absolute = posixpath.isabs(prepared.file)
        base = None if is_absolute else self._current_workdir()
        return self.client._open_prepared(prepared, base=base)

    def _current_workdir(self) -> str:
        result = self.exec("getWorkingDir()")
        result.raise_for_status()
        value = result.value
        if not isinstance(value, str) or not value:
            raise ProtocolError("getWorkingDir() returned an invalid working directory")
        return value

    # ---------- streaming and structured operations ----------

    def _request(self, message: dict[str, Any], *, timeout: float) -> Result:
        with self._lock:
            self._ensure_open()
            return self._request_locked(message, timeout=timeout)

    def _request_locked(self, message: dict[str, Any], *, timeout: float) -> Result:
        request_id = str(message.get("request_id") or protocol.new_request_id())
        message["request_id"] = request_id
        # 先送出积压的引用释放，保证服务端槽位在本次请求前尽快回收。
        self.flush_releases()
        transport = self._transport()
        replies = transport.expect(request_id)
        try:
            self.client._trace(message)
            self._send(transport, message)
            deadline = time.monotonic() + timeout
            stream: _StreamAssembler | None = None
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportError(f"timed out waiting for {request_id}")
                reply = self.client._next_reply(replies, remaining, instance=self)
                self.client._trace(reply)
                kind = reply.get("type")
                if kind == protocol.RES_DATA:
                    result = _result_from_message(reply, self.display)
                    result.value = _bind(result.value, self)
                    return result
                if kind in {protocol.ERROR, protocol.BUSY}:
                    result = _result_from_message(reply, self.display)
                    if result.error is not None and result.error.code == "INSTANCE_GONE":
                        # 服务端已确认实例失联；自动摘除，避免阻塞后续绑定。
                        self.client._abandon_instance(self)
                    return result
                if kind == protocol.RES_BEGIN:
                    stream = _StreamAssembler(
                        str(reply.get("kind", "list")),
                        _int_or_none(reply.get("total")),
                    )
                    continue
                if kind == protocol.RES_CHUNK:
                    if stream is None:
                        stream = _StreamAssembler("list", None)
                    stream.add(reply.get("data") or {})
                    continue
                if kind == protocol.RES_END:
                    value = stream.finish() if stream is not None else None
                    return Result(
                        status=str(reply.get("status", protocol.STATUS_OK)),
                        value=_bind(value, self),
                        request_id=request_id,
                        instance=self.display,
                        queue_ms=int(reply.get("queue_ms", 0)),
                        exec_ms=int(reply.get("exec_ms", 0)),
                        transfer_ms=int(reply.get("transfer_ms", 0)),
                        duration_ms=int(reply.get("duration_ms", 0)),
                        executed=bool(reply.get("executed", True)),
                        chunked=bool(reply.get("chunked", False)) or stream is not None,
                    )
        finally:
            transport.release(request_id)

    def _op(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        with self._lock:
            self._ensure_open()
            return self._op_locked(
                op,
                name=name,
                ref=ref,
                loc=loc,
                namespace=namespace,
                args=args,
                kwargs=kwargs,
                value=value,
                queue=queue,
                timeout=timeout,
                response_timeout=response_timeout,
            )

    def _op_locked(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        wire_args = [self._maybe_upload(item) for item in args]
        kw_wire: list[list[Any]] = []
        for key, item in (kwargs or {}).items():
            keyword = key if key.startswith("?") else "?" + key
            kw_wire.append([keyword, self._maybe_upload(item)])
        message = {
            "type": protocol.OP,
            "request_id": protocol.new_request_id(),
            "instance": self.display,
            "op": op,
            "name": name,
            "args": wire_args,
            "kwargs": {"$t": "table", "v": kw_wire},
            # queue=False 供 REPL 补全等“拿不到就放弃”的场景；普通调用仍默认排队。
            "timeout": float(timeout),
            "queue": bool(queue),
        }
        if ref:
            message["ref"] = ref
        if loc is not None:
            message["loc"] = loc
        if namespace:
            message["namespace"] = namespace
        if value is not None:
            message["value"] = self._maybe_upload(value)
        result = self._request(
            message,
            timeout=(
                response_timeout
                if response_timeout is not None
                else timeout + (60.0 if queue else 5.0)
            ),
        )
        self._raise_unsupported_op(result, op)
        result.raise_for_status()
        return result.value

    def _raise_unsupported_op(self, result: Result, op: str) -> None:
        """给旧服务端的 ``unsupported OP`` 补上 OP 名和修复步骤。

        旧版 SKILL 资产只回 ``unsupported OP``，用户看不到是哪个 OP。
        服务端升级后已经会带上 OP 名；这里专门兜住旧服务端，确保客户端
        至少把本次请求的 op 打出来。
        """

        error = result.error
        if error is None or error.code != "PROTOCOL_ERROR":
            return
        if error.message.strip() != "unsupported OP":
            return
        raise ProtocolError(
            f"server rejected OP {op!r} on instance {self.display}: "
            f"{error.message}. The loaded SKILL assets are older than this client; "
            "run `skill-connect-server install` from the matching checkout, then in CIW call "
            "`ycSkillConnect::Stop()`, reload the bootstrap, and `Start()`.",
            details={**error.details, "op": op},
            request_id=result.request_id,
        )

    def _maybe_upload(self, value: Any) -> Any:
        wire = to_wire(value)
        uploadable = isinstance(wire, (list, str)) or (
            isinstance(wire, dict) and wire.get("$t") == "table"
        )
        if not uploadable:
            return wire
        if self._wire_size(wire) <= self.client.inline:
            return wire
        prepared = self._prepare_arg(wire)
        if self._wire_size(prepared) <= self.client.inline:
            return prepared
        return self._upload_arg(prepared)

    @staticmethod
    def _wire_size(wire: Any) -> int:
        return len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")))

    def _prepare_arg(self, wire: Any, *, nested: bool = False) -> Any:
        if isinstance(wire, str):
            if nested and self._wire_size(wire) + 32 > self.client.chunk - 1024:
                return self._upload_arg(wire)
            return wire
        if isinstance(wire, list):
            prepared: Any = [self._prepare_arg(item, nested=True) for item in wire]
        elif isinstance(wire, dict) and wire.get("$t") == "table":
            prepared = {
                "$t": "table",
                "v": [
                    [
                        self._prepare_arg(key, nested=True),
                        self._prepare_arg(item, nested=True),
                    ]
                    for key, item in wire.get("v", [])
                ],
            }
        else:
            return wire
        if self._wire_size(prepared) + 32 > self.client.chunk - 1024:
            return self._upload_arg(prepared)
        return prepared

    def _upload_arg(self, wire: Any) -> dict[str, Any]:
        if isinstance(wire, list):
            kind, total = "list", len(wire)
        elif isinstance(wire, str):
            kind, total = "string", len(wire)
        elif isinstance(wire, dict) and wire.get("$t") == "table":
            kind, total = "table", len(wire.get("v", []))
        else:
            raise SkillConnectError("argument is too large to upload")
        arg_id = "a_" + secrets.token_hex(8)
        transport = self._transport()
        # 上传应答只带 arg_id（不带 request_id），按 arg_id 单独收帧。
        replies = transport.expect(arg_id)
        try:
            begin = {
                "type": protocol.ARG_BEGIN,
                "instance": self.display,
                "arg_id": arg_id,
                "kind": kind,
                "total": total,
            }
            self.client._trace(begin)
            self._send(transport, begin)
            for seq, chunk in enumerate(_arg_chunks(kind, wire, self.client.chunk)):
                frame = {
                    "type": protocol.ARG_CHUNK,
                    "instance": self.display,
                    "arg_id": arg_id,
                    "seq": seq,
                    "data": chunk,
                }
                self.client._trace(frame)
                self._send(transport, frame)
                self._wait_arg(arg_id, seq, replies)
            end = {
                "type": protocol.ARG_END,
                "instance": self.display,
                "arg_id": arg_id,
            }
            self.client._trace(end)
            self._send(transport, end)
            self._wait_arg(arg_id, -1, replies)
        finally:
            transport.release(arg_id)
        return {"$arg": arg_id, "kind": kind}

    def _wait_arg(self, arg_id: str, seq: int, replies: queue.Queue[Any]) -> None:
        deadline = time.monotonic() + 30.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"timed out waiting for argument {arg_id}")
            reply = self.client._next_reply(replies, remaining, instance=self)
            self.client._trace(reply)
            if (
                reply.get("type") == protocol.ARG_ACK
                and reply.get("arg_id") == arg_id
                and (seq < 0 or int(reply.get("seq", seq)) == seq)
            ):
                return
            if reply.get("type") == protocol.ERROR and (
                reply.get("request_id") == arg_id or reply.get("arg_id") == arg_id
            ):
                raise exception_for(
                    str((reply.get("error") or {}).get("code", "ARG_ERROR")),
                    str((reply.get("error") or {}).get("message", "argument upload failed")),
                )

    def _fetch_xfer(self, reference: XferRef) -> Any:
        result = self._request(
            {
                "type": protocol.XFER_GET,
                "request_id": protocol.new_request_id(),
                "instance": self.display,
                "xfer_id": reference.xfer_id,
                "kind": reference.kind,
                "total": reference.total if reference.total is not None else "-",
            },
            timeout=120.0,
        )
        result.raise_for_status()
        return result.value

    def __enter__(self) -> Instance:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._headless is not None and not self._exited:
            try:
                if self._closed:
                    self._force_headless_cleanup()
                else:
                    self.exit()
            finally:
                self.close()
        else:
            self.close()

    def exit(self, timeout: float = 30.0) -> None:
        """请求服务端 Virtuoso 优雅退出，并在确认退出后清理本地状态。

        退出请求由 Agent 串行处理，确认 CIW 真正退出后才返回；成功后重复
        调用是幂等的。``close()`` 后再调用会抛 ``SessionGone``。
        """

        limit = _validate_exit_timeout(timeout)
        with self._lock:
            if self._exited:
                return
            self._ensure_open()
            launch = self._headless
            deadline = time.monotonic() + limit
            message = {
                "type": protocol.EXIT,
                "request_id": protocol.new_request_id(),
                "instance": self.display,
                "timeout": limit,
            }
            try:
                try:
                    result = self._request_locked(message, timeout=limit + _EXIT_RESPONSE_GRACE)
                except TransportError as exc:
                    if not self._closed and not self.client._closed and "timed out" in str(exc):
                        raise SkillTimeout(
                            f"instance {self.display} did not exit within {limit:g}s"
                        ) from exc
                    raise
                result.raise_for_status()
                ciw_pid = result.value
                if isinstance(ciw_pid, int) and not isinstance(ciw_pid, bool) and ciw_pid > 0:
                    self._wait_ciw_gone(ciw_pid, deadline, limit)
                if launch is not None:
                    from .headless import finish_headless_exit

                    finish_headless_exit(self.client, launch)
            except BaseException:
                if launch is not None:
                    from .headless import fail_headless_exit

                    with contextlib.suppress(Exception):
                        fail_headless_exit(self.client, launch)
                    self._exited = True
                    with contextlib.suppress(Exception):
                        self.close()
                    self.client._forget_headless_instance(self)
                raise
            self._exited = True
            # 实例已退出，不再尝试向对端发送积压的引用释放。
            with self._release_lock:
                self._releases.clear()
            try:
                self.close()
            finally:
                if launch is not None:
                    self.client._forget_headless_instance(self)

    def _force_headless_cleanup(self) -> None:
        """Client.close() 级联清理：兜底终止并解除绑定。"""

        launch = self._headless
        if launch is None or self._exited:
            return
        from .headless import fail_headless_exit

        with contextlib.suppress(Exception):
            fail_headless_exit(self.client, launch)
        self._exited = True
        with contextlib.suppress(Exception):
            self.close()
        self.client._forget_headless_instance(self)

    def _wait_ciw_gone(self, pid: int, deadline: float, timeout: float) -> None:
        if self.client.is_local:
            launch = self._headless
            direct_proc = (
                getattr(launch, "proc", None)
                if launch is not None and getattr(launch, "pid", None) == pid
                else None
            )
            while True:
                # /bin/sh -c 可能直接 exec 命令，使 CIW 就是这个 Popen 子进程；
                # poll 会回收僵尸，避免它在 /proc 中一直存在而被 process_alive 当作存活。
                if direct_proc is not None and direct_proc.poll() is not None:
                    return
                if process_alive(pid) is False:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SkillTimeout(f"instance {self.display} did not exit within {timeout:g}s")
                time.sleep(min(0.05, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SkillTimeout(f"instance {self.display} did not exit within {timeout:g}s")
        # 服务端固定 Linux：用 /proc 等待 CIW 真正消失，Client.run 复用现有 SSH/Bridge。
        script = (
            "while [ -r /proc/$1/stat ]; do\n"
            "    IFS= read -r line < /proc/$1/stat || break\n"
            "    rest=${line##*) }\n"
            "    state=${rest%% *}\n"
            '    case "$state" in Z|X|x) break ;; esac\n'
            "    sleep 0.05\n"
            "done"
        )
        try:
            result = self.client.run(
                ["sh", "-c", script, "skill-connect-wait", str(pid)],
                timeout=remaining,
            )
        except subprocess.TimeoutExpired as exc:
            raise SkillTimeout(f"instance {self.display} did not exit within {timeout:g}s") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise SkillConnectError(f"failed to confirm instance exit: {detail or 'unknown error'}")

    def close(self) -> None:
        """释放该 Instance 独占的数据连接与待释放引用。

        远程模式下连接由 Client 共享，这里只清理本地状态；本地模式下每个
        Instance 拥有自己的 Agent socket，关闭会让该连接上的在途请求失败。
        """

        if self._closed:
            return
        # 关闭前尽量送出待释放引用；若另一线程正占用数据锁则留给会话回收。
        with contextlib.suppress(Exception):
            self.flush_releases()
        self._closed = True
        transport = self._transport_obj
        self._transport_obj = None
        with self.client._bind_lock:
            if self.client._active.get(self.code) is self:
                self.client._active.pop(self.code, None)
            # 在绑定锁内发送 DETACH：保证它先于同 code 的重新绑定到达 Bridge，
            # 否则迟到的 DETACH 会误删新建立的 AgentLink。
            if transport is not None and not self.client.is_local and not self.client._closed:
                self.client._detach_instance(self)
        if transport is not None and self.client.is_local:
            self.client._close_instance_transport(self.code, transport)
        with self._release_lock:
            self._releases.clear()


class _ScreenshotAssembler:
    def __init__(self, begin: dict[str, Any], request_id: str) -> None:
        total = begin.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise ProtocolError("screenshot BEGIN has invalid total")
        meta = begin.get("meta")
        if not isinstance(meta, dict):
            raise ProtocolError("screenshot BEGIN has invalid metadata")
        self.request_id = request_id
        self.total = total
        self.meta = meta
        self.parts: list[bytes] = []
        self.received = 0
        self.next_seq = 0

    def add(self, meta: dict[str, Any], data: bytes) -> None:
        if meta.get("type") != protocol.RES_BINARY_CHUNK:
            raise ProtocolError(f"unexpected binary screenshot frame: {meta.get('type')!r}")
        if str(meta.get("request_id") or "") != self.request_id:
            raise ProtocolError("screenshot chunk request_id mismatch")
        seq = meta.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise ProtocolError("screenshot chunk has invalid seq")
        if seq != self.next_seq:
            raise ProtocolError(
                f"screenshot chunk out of order: expected {self.next_seq}, got {seq}"
            )
        if not isinstance(data, bytes):
            raise ProtocolError("screenshot chunk data must be bytes")
        if self.received + len(data) > self.total:
            raise ProtocolError("screenshot chunks exceed declared total")
        self.parts.append(data)
        self.received += len(data)
        self.next_seq += 1

    def finish(self, end: dict[str, Any]) -> Any:
        if str(end.get("request_id") or "") != self.request_id:
            raise ProtocolError("screenshot END request_id mismatch")
        if end.get("status", protocol.STATUS_OK) != protocol.STATUS_OK:
            raise ProtocolError(f"screenshot END status is {end.get('status')!r}")
        size = end.get("bytes")
        if isinstance(size, bool) or not isinstance(size, int):
            raise ProtocolError("screenshot END has invalid byte count")
        if size != self.total or self.received != self.total:
            raise ProtocolError(
                f"screenshot byte count mismatch: declared {self.total}, received {self.received}"
            )
        digest = end.get("sha256")
        if not isinstance(digest, str):
            raise ProtocolError("screenshot END has invalid sha256")
        png = b"".join(self.parts)
        actual = hashlib.sha256(png).hexdigest()
        if digest.lower() != actual:
            raise ProtocolError(f"screenshot sha256 mismatch: expected {digest}, got {actual}")
        from .diagnostics import Screenshot

        return Screenshot.from_png_meta(png, self.meta)


class _StreamAssembler:
    def __init__(self, kind: str, total: int | None) -> None:
        self.kind = kind
        self.total = total
        self.items: list[Any] = []
        self.parts: list[str] = []
        self.entries: list[tuple[Any, Any]] = []
        self.chunks = 0

    def add(self, data: dict[str, Any]) -> None:
        self.chunks += 1
        if self.kind == "string":
            self.parts.append(str(data.get("text", "")))
            return
        if self.kind == "table":
            for pair in data.get("entries", []):
                if isinstance(pair, list) and len(pair) == 2:
                    self.entries.append((from_wire(pair[0]), from_wire(pair[1])))
            return
        for item in data.get("items", []):
            self.items.append(from_wire(item))

    def finish(self) -> Any:
        if self.kind == "string":
            return "".join(self.parts)
        if self.kind == "table":
            return SkillTable(self.entries)
        return self.items


def _bind(value: Any, instance: Instance) -> Any:
    if isinstance(value, Symbol) and not isinstance(value, BoundSymbol):
        # 服务端返回的 symbol 绑定到实例后可以像函数名一样调用。
        return BoundSymbol(value, instance)
    if isinstance(value, WireRef):
        if value.kind == "table":
            return SkillTable(instance=instance, ref_id=value.ref_id)
        if value.kind == "list":
            return SkillList(instance, ref_id=value.ref_id)
        return SkillObject(instance, value)
    if isinstance(value, XferRef):
        return instance._fetch_xfer(value)
    if isinstance(value, list):
        return [_bind(item, instance) for item in value]
    if isinstance(value, SkillTable):
        if value._live:
            return value
        return SkillTable(
            [(_bind(key, instance), _bind(item, instance)) for key, item in value._to_entries()]
        )
    return value


def _arg_chunks(kind: str, wire: Any, chunk_size: int) -> Iterator[dict[str, Any]]:
    limit = chunk_size - 1024
    if kind == "string":
        pos = 0
        while pos < len(wire):
            take = min(max(1, limit // 2), len(wire) - pos)
            while take > 1:
                if (
                    len(
                        json.dumps(
                            {"text": wire[pos : pos + take]},
                            ensure_ascii=False,
                        )
                    )
                    <= limit
                ):
                    break
                take //= 2
            yield {"text": wire[pos : pos + take]}
            pos += take
        return
    if kind == "list":
        items = list(wire)
        buffer: list[Any] = []
        size = 16
        for item in items:
            piece = len(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
            if piece + 32 > limit:
                raise ArgTooLarge("one list item is too large to upload")
            if buffer and size + piece + 1 > limit:
                yield {"items": buffer}
                buffer = []
                size = 16
            buffer.append(item)
            size += piece + 1
        if buffer:
            yield {"items": buffer}
        return
    entries = list(wire.get("v", []))
    buffer = []
    size = 16
    for pair in entries:
        piece = len(json.dumps(pair, ensure_ascii=False, separators=(",", ":")))
        if piece + 32 > limit:
            raise ArgTooLarge("one table entry is too large to upload")
        if buffer and size + piece + 1 > limit:
            yield {"entries": buffer}
            buffer = []
            size = 16
        buffer.append(pair)
        size += piece + 1
    if buffer:
        yield {"entries": buffer}


def _validate_exit_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a positive finite number")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be a positive finite number")
    return value
