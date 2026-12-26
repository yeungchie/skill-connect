"""Public exception hierarchy.

Wire error codes are stable strings; local transport failures raise the same
classes so callers only need one ``except`` family.
"""

from __future__ import annotations

from typing import Any


class SkillConnectError(Exception):
    """Base class for every skill-connect failure."""

    code = "SKILL_CONNECT_ERROR"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        self.message = message
        self.details = details or {}
        self.request_id = request_id


class ProtocolError(SkillConnectError):
    code = "PROTOCOL_ERROR"


class WireError(ProtocolError):
    code = "WIRE_ERROR"


class FrameTooLarge(ProtocolError):
    code = "FRAME_TOO_LARGE"


class HandshakeError(ProtocolError):
    code = "HANDSHAKE_ERROR"


class TransportError(SkillConnectError):
    code = "TRANSPORT_ERROR"
    retryable = True


class ConnectionClosed(TransportError):
    code = "CONNECTION_CLOSED"


class SessionGone(SkillConnectError):
    code = "SESSION_GONE"


class InstanceGone(SessionGone):
    """The instance disappeared before the request could produce a result."""

    code = "INSTANCE_GONE"


class InstanceNotFound(SkillConnectError):
    code = "INSTANCE_NOT_FOUND"


class AmbiguousInstance(SkillConnectError):
    code = "AMBIGUOUS_INSTANCE"


class ClientClosed(SkillConnectError):
    code = "CLIENT_CLOSED"


class JobRunning(SkillConnectError):
    code = "JOB_RUNNING"


class JobClosed(SkillConnectError):
    code = "JOB_CLOSED"


class InstanceAlreadyActive(SkillConnectError):
    code = "INSTANCE_ALREADY_ACTIVE"


class NamespaceNotFound(SkillConnectError):
    code = "NAMESPACE_NOT_FOUND"


class SkillError(SkillConnectError):
    code = "SKILL_ERROR"


class SkillEvalError(SkillError):
    code = "SKILL_EVAL_ERROR"


class SkillTimeout(SkillError):
    code = "TIMEOUT"
    retryable = True


class BusyError(SkillError):
    code = "BUSY"
    retryable = True


class UncertainError(SkillError):
    code = "UNCERTAIN"


class UnboundVariable(SkillError):
    code = "UNBOUND_VARIABLE"


class FunctionNotFound(SkillError):
    code = "FUNCTION_NOT_FOUND"


class AttributeNotFound(SkillError):
    code = "ATTRIBUTE_NOT_FOUND"


class MethodNotFound(SkillError):
    code = "METHOD_NOT_FOUND"


class RefInvalid(SkillError):
    code = "REF_INVALID"


class RefExpired(SkillError):
    code = "REF_EXPIRED"


class ArgTooLarge(SkillError):
    code = "ARG_TOO_LARGE"


class TableKeyNotConvertible(SkillError):
    code = "TABLE_KEY_NOT_CONVERTIBLE"


class DPLFormatError(SkillError):
    code = "DPL_FORMAT_ERROR"


class ListIndexError(SkillError):
    code = "INDEX_ERROR"


class ListValueError(SkillError):
    code = "VALUE_ERROR"


class ListTargetInvalid(SkillError):
    code = "LIST_TARGET_INVALID"


class X11Error(SkillConnectError):
    code = "X11_ERROR"


class X11Unavailable(X11Error):
    code = "X11_UNAVAILABLE"


class X11Disabled(X11Error):
    code = "X11_DISABLED"


class X11CaptureFailed(X11Error):
    code = "X11_CAPTURE_FAILED"


class X11TargetGone(X11Error):
    code = "X11_TARGET_GONE"


class X11OwnershipMismatch(X11Error):
    code = "X11_OWNERSHIP_MISMATCH"


class X11NotActive(X11Error):
    code = "X11_NOT_ACTIVE"


class X11FingerprintMismatch(X11Error):
    code = "X11_FINGERPRINT_MISMATCH"


class X11InvalidPoint(X11Error):
    code = "X11_INVALID_POINT"


class X11ActionFailed(X11Error):
    code = "X11_ACTION_FAILED"


class X11Busy(X11Error):
    code = "X11_BUSY"
    retryable = True


class X11Timeout(X11Error):
    code = "X11_TIMEOUT"
    retryable = True


class ScreenshotTooLarge(X11Error):
    code = "SCREENSHOT_TOO_LARGE"


_BY_CODE: dict[str, type[SkillConnectError]] = {
    cls.code: cls
    for cls in (
        ProtocolError,
        WireError,
        FrameTooLarge,
        HandshakeError,
        TransportError,
        ConnectionClosed,
        SessionGone,
        InstanceGone,
        InstanceNotFound,
        AmbiguousInstance,
        ClientClosed,
        JobRunning,
        JobClosed,
        InstanceAlreadyActive,
        NamespaceNotFound,
        SkillError,
        SkillEvalError,
        SkillTimeout,
        BusyError,
        UncertainError,
        UnboundVariable,
        FunctionNotFound,
        AttributeNotFound,
        MethodNotFound,
        RefInvalid,
        RefExpired,
        ArgTooLarge,
        TableKeyNotConvertible,
        DPLFormatError,
        ListIndexError,
        ListValueError,
        ListTargetInvalid,
        X11Error,
        X11Unavailable,
        X11Disabled,
        X11CaptureFailed,
        X11TargetGone,
        X11OwnershipMismatch,
        X11NotActive,
        X11FingerprintMismatch,
        X11InvalidPoint,
        X11ActionFailed,
        X11Busy,
        X11Timeout,
        ScreenshotTooLarge,
    )
}


def exception_for(
    code: str | None,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
    retryable: bool | None = None,
) -> SkillConnectError:
    cls = _BY_CODE.get(code or "", SkillError)
    return cls(
        message,
        code=code,
        details=details,
        request_id=request_id,
        retryable=retryable,
    )
