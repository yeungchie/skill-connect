"""Result and session metadata returned by the client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .. import protocol
from .._internal.runtime import normalize_code
from ..convert import from_wire
from ..errors import (
    BusyError,
    SkillEvalError,
    SkillTimeout,
    UncertainError,
    exception_for,
)

if TYPE_CHECKING:
    from .core import Client
    from .instance import Instance
    from .x11 import X11Session


@dataclass
class ErrorInfo:
    code: str
    message: str
    repr: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    retryable: bool = False


@dataclass
class Result:
    status: str
    value: Any = None
    error: ErrorInfo | None = None
    request_id: str | None = None
    instance: str | None = None
    queue_ms: int = 0
    exec_ms: int = 0
    transfer_ms: int = 0
    duration_ms: int = 0
    executed: bool = False
    retryable: bool = False
    chunked: bool = False

    @property
    def ok(self) -> bool:
        return self.status == protocol.STATUS_OK

    def raise_for_status(self) -> Result:
        if self.ok:
            return self
        if self.status == protocol.STATUS_BUSY:
            raise BusyError(
                self.error.message if self.error else "instance is busy",
                request_id=self.request_id,
            )
        if self.status == protocol.STATUS_TIMEOUT:
            raise SkillTimeout(
                self.error.message if self.error else "execution timed out",
                request_id=self.request_id,
            )
        if self.status == protocol.STATUS_UNCERTAIN:
            raise UncertainError(
                self.error.message if self.error else "result is uncertain",
                request_id=self.request_id,
            )
        if self.error is not None:
            raise exception_for(
                self.error.code,
                self.error.message,
                details=self.error.details,
                request_id=self.request_id,
                retryable=self.error.retryable,
            )
        raise SkillEvalError("SKILL execution failed", request_id=self.request_id)


@dataclass
class SessionInfo:
    code: str
    label: str = ""
    pid: int | None = None
    workdir: str = ""
    hostname: str = ""
    agent_alive: bool = True
    ciw_alive: bool = True
    last_seen: float | None = None
    agent_version: str = ""
    origin: str = "unknown"
    # sessions() 返回时绑定所属 Client，用于直接取得实例句柄；
    # 参与比较会破坏两处独立查询的相等性，repr 里也不展示实现细节。
    _client: Client | None = field(default=None, repr=False, compare=False)

    def instance(
        self,
        *,
        lazy_init: bool = True,
        timeout: float | None = None,
    ) -> Instance:
        """返回该会话对应的实例；等价于 ``client.instance(session.code, ...)``。"""

        if self._client is None:
            raise TypeError("session is not bound to a client")
        return self._client.instance(self.code, lazy_init=lazy_init, timeout=timeout)

    def x11(self) -> X11Session:
        """返回该会话对应的 X11 旁路句柄；等价于 ``client.x11(session.code)``。"""

        if self._client is None:
            raise TypeError("session is not bound to a client")
        return self._client.x11(self.code)


@dataclass
class BusyStatus:
    state: str
    queue_depth: int = 0
    running_request: str | None = None
    waited_ms: int = 0


def _result_from_message(message: dict[str, Any], instance: str) -> Result:
    kind = message.get("type")
    status = str(message.get("status", protocol.STATUS_ERROR))
    if kind == protocol.BUSY:
        return Result(
            status=protocol.STATUS_BUSY,
            request_id=message.get("request_id"),
            instance=instance,
            error=ErrorInfo(code="BUSY", message="instance is busy"),
        )
    if kind == protocol.RES_DATA:
        return Result(
            status=protocol.STATUS_OK,
            value=from_wire(message.get("value")),
            request_id=message.get("request_id"),
            instance=instance,
            queue_ms=int(message.get("queue_ms", 0)),
            exec_ms=int(message.get("exec_ms", 0)),
            transfer_ms=int(message.get("transfer_ms", 0)),
            duration_ms=int(message.get("duration_ms", 0)),
            executed=bool(message.get("executed", True)),
        )
    if kind == protocol.RES_END:
        return Result(
            status=status,
            request_id=message.get("request_id"),
            instance=instance,
            queue_ms=int(message.get("queue_ms", 0)),
            exec_ms=int(message.get("exec_ms", 0)),
            transfer_ms=int(message.get("transfer_ms", 0)),
            duration_ms=int(message.get("duration_ms", 0)),
            executed=bool(message.get("executed", True)),
            chunked=bool(message.get("chunked", False)),
        )
    raw = message.get("error") or {}
    info = ErrorInfo(
        code=str(raw.get("code", "SKILL_ERROR")),
        message=str(raw.get("message", "SKILL execution failed")),
        repr=str(raw.get("repr", "")),
        details=dict(raw.get("details") or {}),
        request_id=message.get("request_id"),
        retryable=bool(raw.get("retryable", False)),
    )
    return Result(
        status=status,
        error=info,
        request_id=message.get("request_id"),
        instance=instance,
        queue_ms=int(message.get("queue_ms", 0)),
        exec_ms=int(message.get("exec_ms", 0)),
        transfer_ms=int(message.get("transfer_ms", 0)),
        duration_ms=int(message.get("duration_ms", 0)),
        executed=bool(message.get("executed", False)),
        retryable=info.retryable,
    )


def _session_from_registry(entry: dict[str, Any]) -> SessionInfo:
    code = normalize_code(str(entry.get("instance_id") or entry.get("code") or ""))
    raw_agent_version = entry.get("agent_version")
    agent_version = raw_agent_version.strip() if isinstance(raw_agent_version, str) else ""
    raw_origin = entry.get("origin")
    origin = raw_origin.strip() if isinstance(raw_origin, str) and raw_origin.strip() else "unknown"
    return SessionInfo(
        code=code,
        label=str(entry.get("label", "")),
        pid=_int_or_none(entry.get("pid")),
        workdir=str(entry.get("workdir", "")),
        hostname=str(entry.get("hostname", "")),
        agent_alive=bool(entry.get("agent_alive", True)),
        ciw_alive=bool(entry.get("ciw_alive", True)),
        last_seen=entry.get("last_seen", entry.get("start_time")),
        agent_version=agent_version,
        origin=origin,
    )


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
