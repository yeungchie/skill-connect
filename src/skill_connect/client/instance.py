"""Instance handle: requests, wire assembly and argument upload."""

from __future__ import annotations

import contextlib
import keyword
import math
import os
import posixpath
import queue
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

from .. import protocol
from .._internal import fileio as _file
from .._internal import jsoncodec
from .._internal.runtime import normalize_code, process_alive
from ..convert import from_wire, to_wire
from ..errors import (
    ArgTooLarge,
    ProtocolError,
    SessionGone,
    SkillConnectError,
    SkillTimeout,
    TransportError,
    WireError,
    exception_for,
)
from ..transport import Transport
from ..values import (
    BoundSymbol,
    NamespaceCollection,
    SkillList,
    SkillObject,
    SkillTable,
    Symbol,
    WireRef,
    XferRef,
)
from .result import BusyStatus, Result, _int_or_none, _result_from_message

if TYPE_CHECKING:
    from .core import Client


def wrap_code(code: str) -> str:
    return f"progn(\n{code}\n)"


_RELEASE_BATCH_SIZE = 256
_EXIT_RESPONSE_GRACE = 2.0


class Instance:
    def __init__(
        self,
        client: Client,
        code: str,
        label: str | None = None,
        *,
        timeout: float | None = None,
    ) -> None:
        self.client = client
        self.code = normalize_code(code)
        self.display = protocol.display_code(self.code)
        self.label = label
        self.agent_version = ""
        self._timeout = _validate_timeout(timeout)
        self._exit_timeout = 30.0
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
    def timeout(self) -> float | None:
        """该 Instance 的默认端到端执行超时；``None`` 表示不限制。"""

        return self._timeout

    @property
    def session_id(self) -> str | None:
        """该 Instance 数据连接的会话 ID；尚未连接时为 None。"""

        return self._session_id

    def _ensure_open(self) -> None:
        if self._closed or self.client._closed:
            raise SessionGone("instance is closed")

    def _initialize(self) -> None:
        """Binding-stage initialization; deferred unless ``lazy_init=False``."""

        self._load_official_functions()

    def _load_official_functions(self) -> tuple[str, ...]:
        """拉取并缓存 IL 官方函数名，供本地补全使用。"""

        cached = self._official_functions
        if cached is not None:
            return cached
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
        timeout: float | None = None,
        queue: bool = True,
        wrap: bool = True,
    ) -> Result:
        effective_timeout = self._resolve_timeout(timeout)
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
                "timeout": effective_timeout,
                "queue": bool(queue),
            },
            timeout=(None if effective_timeout is None else effective_timeout + 60.0),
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
        return self._query_result(request_id)

    def _query_result(self, request_id: str, *, timeout: float = 15.0) -> Result:
        return self._request(
            {
                "type": protocol.QUERY,
                "request_id": request_id,
                "instance": self.display,
            },
            timeout=timeout,
        )

    def wait_receipt(
        self,
        request_id: str,
        *,
        timeout: float = 30.0,
        interval: float = 0.2,
    ) -> Result:
        """Poll the stored receipt for ``request_id`` until a terminal result.

        This only reads receipts and never replays the original request.  A
        missing receipt is retried until ``timeout``; an ``uncertain`` receipt
        is retried until the late result replaces it.  Other results are
        terminal and returned as-is.
        """

        if not isinstance(request_id, str):
            raise TypeError("request_id must be a string")
        if not request_id:
            raise ValueError("request_id must not be empty")
        total = _validate_timeout(timeout)
        if total is None:
            raise TypeError("timeout must be a positive finite number")
        step = _validate_interval(interval)
        deadline = time.monotonic() + total
        while True:
            self._ensure_open()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SkillTimeout(
                    f"receipt for request {request_id!r} was not ready within {total:g}s",
                    request_id=request_id,
                )
            try:
                queried = self._query_result(request_id, timeout=min(15.0, remaining))
            except TransportError:
                if time.monotonic() >= deadline:
                    raise SkillTimeout(
                        f"receipt for request {request_id!r} was not ready within {total:g}s",
                        request_id=request_id,
                    ) from None
                raise
            if queried.ok:
                return queried
            missing = (
                queried.status == protocol.STATUS_REJECTED
                and queried.error is not None
                and queried.error.code == "RECEIPT_NOT_FOUND"
            )
            if queried.status != protocol.STATUS_UNCERTAIN and not missing:
                return queried
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SkillTimeout(
                    f"receipt for request {request_id!r} was not ready within {total:g}s",
                    request_id=request_id,
                )
            time.sleep(min(step, remaining))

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

    def _request(self, message: dict[str, Any], *, timeout: float | None) -> Result:
        with self._lock:
            self._ensure_open()
            return self._request_locked(message, timeout=timeout)

    def _request_locked(self, message: dict[str, Any], *, timeout: float | None) -> Result:
        request_id = str(message.get("request_id") or protocol.new_request_id())
        message["request_id"] = request_id
        # 先送出积压的引用释放，保证服务端槽位在本次请求前尽快回收。
        self.flush_releases()
        transport = self._transport()
        replies = transport.expect(request_id)
        try:
            self.client._trace(message)
            self._send(transport, message)
            deadline = None if timeout is None else time.monotonic() + timeout
            stream: _StreamAssembler | None = None
            while True:
                remaining: float | None = None
                if deadline is not None:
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
        form: str | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float | None = None,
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
                form=form,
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
        form: str | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float | None = None,
        response_timeout: float | None = None,
    ) -> Any:
        effective_timeout = self._resolve_timeout(timeout)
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
            "timeout": effective_timeout,
            "queue": bool(queue),
        }
        if ref:
            message["ref"] = ref
        if loc is not None:
            message["loc"] = loc
        if namespace:
            message["namespace"] = namespace
        if form is not None:
            message["form"] = form
        if value is not None:
            message["value"] = self._maybe_upload(value)
        response_wait = response_timeout
        if response_wait is None and effective_timeout is not None:
            response_wait = effective_timeout + (60.0 if queue else 5.0)
        result = self._request(
            message,
            timeout=response_wait,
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

    def _resolve_timeout(self, timeout: float | None) -> float | None:
        if timeout is None:
            return self._timeout
        return _validate_timeout(timeout)

    def _maybe_upload(self, value: Any) -> Any:
        wire = to_wire(value)
        uploadable = isinstance(wire, (list, str)) or (
            isinstance(wire, dict) and wire.get("$t") == "table"
        )
        if not uploadable:
            return wire
        size = self._wire_size(wire)
        if size <= self.client.inline:
            return wire
        if isinstance(wire, str):
            return self._upload_arg(wire)
        prepared, prepared_size, item_sizes = self._prepare_arg(wire)
        if prepared_size <= self.client.inline:
            return prepared
        if item_sizes is None:
            return self._upload_arg(prepared)
        return self._upload_arg(prepared, item_sizes=item_sizes)

    @staticmethod
    def _wire_size(wire: Any) -> int:
        return protocol.json_size(wire)

    def _prepare_arg(self, wire: Any, *, nested: bool = False) -> tuple[Any, int, list[int] | None]:
        chunk_limit = self.client.chunk - 1024
        if isinstance(wire, str):
            size = _wire_value_size(wire)
            if nested and size + 32 > chunk_limit:
                ref = self._upload_arg(wire)
                return ref, self._wire_size(ref), None
            return wire, size, None
        if isinstance(wire, list):
            prepared_items: list[Any] = []
            item_sizes: list[int] = []
            for item in wire:
                prepared_item, item_size, _ = self._prepare_arg(item, nested=True)
                prepared_items.append(prepared_item)
                item_sizes.append(item_size)
            size = _json_list_size(len(item_sizes), sum(item_sizes))
            if size + 32 > chunk_limit:
                ref = self._upload_arg(prepared_items, item_sizes=item_sizes)
                return ref, self._wire_size(ref), None
            return prepared_items, size, item_sizes
        elif isinstance(wire, dict) and wire.get("$t") == "table":
            prepared_entries: list[list[Any]] = []
            entry_sizes: list[int] = []
            for key, item in wire.get("v", []):
                prepared_key, key_size, _ = self._prepare_arg(key, nested=True)
                prepared_item, item_size, _ = self._prepare_arg(item, nested=True)
                prepared_entries.append([prepared_key, prepared_item])
                entry_sizes.append(key_size + item_size + 3)
            size = _json_list_size(len(entry_sizes), sum(entry_sizes)) + _TABLE_ENVELOPE_SIZE
            if size + 32 > chunk_limit:
                prepared_table = {"$t": "table", "v": prepared_entries}
                ref = self._upload_arg(prepared_table, item_sizes=entry_sizes)
                return ref, self._wire_size(ref), None
            return {"$t": "table", "v": prepared_entries}, size, entry_sizes
        else:
            return wire, _wire_value_size(wire), None

    def _upload_arg(self, wire: Any, *, item_sizes: Sequence[int] | None = None) -> dict[str, Any]:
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
            for seq, chunk in enumerate(
                _arg_chunks(kind, wire, self.client.chunk, item_sizes=item_sizes)
            ):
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
        body_failed = bool(exc) and exc[0] is not None
        if self._headless is not None and not self._exited:
            try:
                if self._closed:
                    self._force_headless_cleanup()
                else:
                    try:
                        self.exit(timeout=self._exit_timeout)
                    except SkillTimeout as exit_exc:
                        if body_failed:
                            raise
                        raise SkillTimeout(
                            f"{exit_exc}; the with-block completed without error "
                            "(exit/teardown timeout)",
                            request_id=getattr(exit_exc, "request_id", None),
                        ) from exit_exc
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
            except BaseException as exc:
                evidence = None
                if isinstance(exc, SkillTimeout):
                    evidence = self._collect_exit_evidence()
                if launch is not None:
                    from .headless import fail_headless_exit

                    with contextlib.suppress(Exception):
                        fail_headless_exit(self.client, launch)
                    self._exited = True
                    with contextlib.suppress(Exception):
                        self.close()
                    self.client._forget_headless_instance(self)
                if evidence is not None:
                    raise SkillTimeout(
                        f"{exc}; diagnostics saved to {evidence}",
                        request_id=getattr(exc, "request_id", None),
                        details=getattr(exc, "details", None),
                    ) from exc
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

    def _collect_exit_evidence(self) -> str | None:
        """Best-effort X11 diagnosis/screenshot capture for an exit timeout."""

        import shutil
        import tempfile

        try:
            directory = tempfile.mkdtemp(prefix=f"skill-connect-exit-{self.code}-")
        except OSError:
            return None
        saved = False

        def _write(name: str, payload: bytes) -> bool:
            try:
                with open(os.path.join(directory, name), "wb") as handle:
                    handle.write(payload)
                return True
            except OSError:
                return False

        try:
            from .x11 import X11Session

            x11 = X11Session(self.client, self.code)
            try:
                try:
                    diagnosis = x11.diagnose(timeout=2.0)
                    saved = (
                        _write(
                            "diagnosis.txt",
                            repr(diagnosis).encode("utf-8", "backslashreplace"),
                        )
                        or saved
                    )
                except Exception:
                    pass
                shot = None
                for scope in ("screen", "window"):
                    try:
                        shot = x11.screenshot(scope=scope, timeout=2.0)
                        break
                    except Exception:
                        continue
                if shot is not None:
                    saved = _write("screenshot.png", shot.png) or saved
            finally:
                x11.close()
        except Exception:
            pass

        launch = self._headless
        if launch is not None:
            with contextlib.suppress(Exception):
                tail = launch.read_log_tail(self.client)
                if tail:
                    saved = (
                        _write(
                            "headless.log.tail",
                            tail.encode("utf-8", "backslashreplace"),
                        )
                        or saved
                    )

        if not saved:
            with contextlib.suppress(OSError):
                shutil.rmtree(directory, ignore_errors=True)
            return None
        return directory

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


_TABLE_ENVELOPE_SIZE = len(b'{"$t":"table","v":}')
_TEXT_ENVELOPE_SIZE = len(b'{"text":""}')
_TEXT_PREFIX_SIZE = len(b'{"text":"')
_TEXT_SUFFIX_SIZE = len(b'"}')
_JSON_SURROGATE_PAIR_RE = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")
_JSON_ESCAPE_RE = re.compile(r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})')
_JSON_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _wire_value_size(value: Any) -> int:
    if value is None:
        return 4
    if value is True:
        return 4
    if value is False:
        return 5
    if type(value) is int:
        return len(str(value))
    if type(value) is str:
        if value.isascii() and value.isprintable() and '"' not in value and "\\" not in value:
            return len(value) + 2
        return protocol.json_size(value)
    return protocol.json_size(value)


def _json_list_size(count: int, children_size: int) -> int:
    if count == 0:
        return 2
    return children_size + count + 1


def _decode_json_string_fragment(raw: bytes) -> str:
    if raw.isascii():
        return raw.decode("unicode_escape")
    text = raw.decode("utf-8")
    if not _JSON_SURROGATE_PAIR_RE.search(text):
        return jsoncodec.loads(b'"' + raw + b'"')

    # JSON 解码会把相邻的 \uD800-\uDBFF 与 \uDC00-\uDFFF 合并成一个码点；
    # 分块片段必须逐个解码转义，保持原始字符串中的两个代理项码元。
    def replace(match: re.Match[str]) -> str:
        escape = match.group(0)
        if escape[1] == "u":
            return chr(int(escape[2:], 16))
        return _JSON_SIMPLE_ESCAPES[escape[1]]

    return _JSON_ESCAPE_RE.sub(replace, text)


def _string_arg_chunks(text: str, limit: int) -> Iterator[dict[str, Any]]:
    if not text:
        return
    budget = limit - _TEXT_ENVELOPE_SIZE
    if budget <= 0:
        raise ValueError("chunk size is too small for string arguments")
    envelope = protocol.dumps({"text": text})
    payload = envelope[_TEXT_PREFIX_SIZE : len(envelope) - _TEXT_SUFFIX_SIZE]
    total = len(payload)
    pos = 0
    while pos < total:
        end = _json_string_boundary(payload, pos, min(pos + budget, total))
        if end <= pos:
            raise ValueError("chunk size is too small for string arguments")
        raw = payload[pos:end]
        yield {"text": _decode_json_string_fragment(raw)}
        pos = end


def _json_string_boundary(payload: bytes, start: int, end: int) -> int:
    if end >= len(payload):
        return end
    while end > start and (payload[end] & 0xC0) == 0x80:
        end -= 1
    if end <= start:
        return end
    if payload[end - 1] == 0x5C:
        count = 0
        index = end - 1
        while index >= start and payload[index] == 0x5C:
            count += 1
            index -= 1
        if count % 2 == 1:
            return end - 1
    index = end
    while index > start and payload[index - 1] in b"0123456789abcdefABCDEF":
        index -= 1
    if (
        index - 2 >= start
        and payload[index - 2] == 0x5C
        and index - 1 < end
        and payload[index - 1] == 0x75
        and end - index < 4
    ):
        count = 0
        back = index - 2
        while back >= start and payload[back] == 0x5C:
            count += 1
            back -= 1
        if count % 2 == 1:
            return index - 2
    return end


def _arg_chunks(
    kind: str,
    wire: Any,
    chunk_size: int,
    *,
    item_sizes: Sequence[int] | None = None,
) -> Iterator[dict[str, Any]]:
    limit = chunk_size - 1024
    if kind == "string":
        yield from _string_arg_chunks(wire, limit)
        return
    if kind == "list":
        items = list(wire)
        if item_sizes is not None and len(item_sizes) != len(items):
            raise ValueError("item_sizes must match list length")
        buffer: list[Any] = []
        size = 16
        for index, item in enumerate(items):
            piece = item_sizes[index] if item_sizes is not None else protocol.json_size(item)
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
    if item_sizes is not None and len(item_sizes) != len(entries):
        raise ValueError("item_sizes must match table entry count")
    buffer = []
    size = 16
    for index, pair in enumerate(entries):
        piece = item_sizes[index] if item_sizes is not None else protocol.json_size(pair)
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


def _validate_timeout(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a positive finite number or None")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be a positive finite number or None")
    return value


def _validate_interval(interval: float) -> float:
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise TypeError("interval must be a positive finite number")
    value = float(interval)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("interval must be a positive finite number")
    return value
