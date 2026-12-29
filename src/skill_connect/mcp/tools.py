"""MCP tool definitions, validation, limits and handlers."""

from __future__ import annotations

import base64
import hashlib
import logging
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .. import __version__
from ..errors import (
    SkillConnectError,
)
from ..job import JobStatus
from ..result import BusyStatus, Result, SessionInfo
from .convert import DEFAULT_LIMITS, PreviewLimits, fit_structured, json_safe, render_text
from .runtime import JobEntry, McpRuntime

logger = logging.getLogger("skill_connect.mcp")

_RATE_WINDOW = 60.0
DEFAULT_RATE_LIMITS: dict[str, int] = {
    "skill_exec": 120,
    "skill_submit": 60,
    "x11_screenshot": 60,
    "x11_click": 240,
    "x11_key": 240,
    "x11_close_window": 120,
}


class InvalidArguments(SkillConnectError):
    code = "INVALID_ARGUMENT"


@dataclass
class ToolReply:
    structured: dict[str, Any]
    is_error: bool = False
    images: list[dict[str, Any]] = field(default_factory=list)

    def to_call_result(self, limits: PreviewLimits = DEFAULT_LIMITS) -> dict[str, Any]:
        payload = fit_structured(self.structured, limits)
        content: list[dict[str, Any]] = [{"type": "text", "text": render_text(payload, limits)}]
        content.extend(self.images)
        return {
            "content": content,
            "structuredContent": payload,
            "isError": bool(self.is_error),
        }


def _ann(
    *, read_only: bool, destructive: bool, idempotent: bool, open_world: bool
) -> dict[str, bool]:
    return {
        "readOnlyHint": bool(read_only),
        "destructiveHint": bool(destructive),
        "idempotentHint": bool(idempotent),
        "openWorldHint": bool(open_world),
    }


def _target_properties() -> dict[str, Any]:
    return {
        "profile": {
            "type": "string",
            "minLength": 1,
            "maxLength": 128,
            "description": (
                "Profile name from skill-connect.toml; defaults to the configured current profile."
            ),
        },
        "code": {
            "type": "string",
            "minLength": 1,
            "maxLength": 32,
            "description": (
                "Live instance code, for example ABCD-2345. Provide exactly one of code or label."
            ),
        },
        "label": {
            "type": "string",
            "minLength": 1,
            "maxLength": 256,
            "description": "Live instance label. Provide exactly one of code or label.",
        },
    }


def _schema(
    extra: dict[str, Any] | None = None,
    *,
    required: tuple[str, ...] = (),
    target: bool = False,
    profile_only: bool = False,
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if target:
        props.update(_target_properties())
    elif profile_only:
        props["profile"] = _target_properties()["profile"]
    if extra:
        props.update(extra)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": props,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    if target:
        schema["description"] = (
            "Provide exactly one of 'code' or 'label'; 'profile' is optional and defaults "
            "to the configured current profile."
        )
    return schema


def _build_definitions() -> list[dict[str, Any]]:
    entries: list[tuple[str, str, str, dict[str, Any], dict[str, bool]]] = []

    def add(
        name: str,
        description: str,
        schema: dict[str, Any],
        *,
        read_only: bool,
        destructive: bool = False,
        idempotent: bool = False,
        open_world: bool = True,
    ) -> None:
        entries.append(
            (
                name,
                name.replace("_", " "),
                description,
                schema,
                _ann(
                    read_only=read_only,
                    destructive=destructive,
                    idempotent=idempotent,
                    open_world=open_world,
                ),
            )
        )

    add(
        "status",
        "Check profile connection and list currently visible live instances. A connection "
        "failure is reported as data (connected=false), not as a tool error.",
        _schema(profile_only=True),
        read_only=True,
        idempotent=True,
    )
    add(
        "list_instances",
        "Return a fresh snapshot of live Virtuoso instances for the profile, including code, "
        "label, workdir, hostname and alive flags.",
        _schema(profile_only=True),
        read_only=True,
        idempotent=True,
    )
    add(
        "instance_busy",
        "Probe one live instance for idle/busy/unknown state. Uses a separate probe connection "
        "so it is not blocked by a running job on the execution connection.",
        _schema(
            {
                "timeout": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 10,
                    "default": 1.0,
                    "description": "Probe timeout in seconds.",
                }
            },
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "lookup_skill",
        "Search the cached IL official SKILL function names with a Python regular expression "
        "(re.search semantics). Returns names only; use describe_skill for documentation. "
        "The cache may be restricted by the server's function_cache_prefixes setting.",
        _schema(
            {
                "pattern": {"type": "string", "minLength": 1, "maxLength": 256},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            required=("pattern",),
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "describe_skill",
        "Fetch cdsFinder documentation for one SKILL function. Returns status='no_document' "
        "only when the query succeeded and confirmed there is no documentation; busy or "
        "timeout conditions are returned as errors with code BUSY/TIMEOUT.",
        _schema(
            {
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "namespace": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "default": "IL",
                },
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 60,
                    "default": 10,
                },
            },
            required=("name",),
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "skill_exec",
        "Execute raw SKILL source in the target Virtuoso CIW and return a structured Result. "
        "The returned value is the final SKILL return value; printf/stdout output is not "
        "captured. Arbitrary SKILL side effects are possible. A timeout/uncertain result "
        "carries request_id; do not replay it automatically. Use query_request to reconcile.",
        _schema(
            {
                "skill_code": {"type": "string", "minLength": 1, "maxLength": 64000},
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 600,
                    "default": 60,
                    "description": "Server-side execution timeout in seconds.",
                },
            },
            required=("skill_code",),
            target=True,
        ),
        read_only=False,
        destructive=True,
        idempotent=False,
    )
    add(
        "skill_submit",
        "Submit raw SKILL source for asynchronous execution on a background job and return "
        "job_id immediately. Same result-value, side-effect and no-auto-retry rules as "
        "skill_exec (printf/stdout output is not captured). Omit timeout for no execution "
        "deadline; use job_status/job_result/job_close.",
        _schema(
            {
                "skill_code": {"type": "string", "minLength": 1, "maxLength": 64000},
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 86400,
                    "description": "Optional server-side execution timeout in seconds.",
                },
            },
            required=("skill_code",),
            target=True,
        ),
        read_only=False,
        destructive=True,
        idempotent=False,
    )
    add(
        "job_status",
        "Return the current state snapshot of a job created by skill_submit.",
        _schema(
            {"job_id": {"type": "string", "minLength": 1, "maxLength": 128}},
            required=("job_id",),
        ),
        read_only=True,
        idempotent=True,
        open_world=False,
    )
    add(
        "job_result",
        "Wait up to wait_seconds and return a job's structured Result. While the job is still "
        "running returns pending=true; a failed job returns an error with job metadata.",
        _schema(
            {
                "job_id": {"type": "string", "minLength": 1, "maxLength": 128},
                "wait_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 60,
                    "default": 0,
                },
            },
            required=("job_id",),
        ),
        read_only=True,
        idempotent=True,
        open_world=False,
    )
    add(
        "job_close",
        "Release a finished job's stored result and exception. Running jobs cannot be "
        "cancelled or closed and return JOB_RUNNING.",
        _schema(
            {"job_id": {"type": "string", "minLength": 1, "maxLength": 128}},
            required=("job_id",),
        ),
        read_only=False,
        idempotent=True,
        open_world=False,
    )
    add(
        "query_request",
        "Query the receipt for a previously issued request_id without replaying it. "
        "RECEIPT_NOT_FOUND can mean the request is still running, expired, or unknown; "
        "it is not proof that the request failed.",
        _schema(
            {"request_id": {"type": "string", "minLength": 1, "maxLength": 200}},
            required=("request_id",),
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "x11_diagnose",
        "Read-only X11 sideband diagnostics: agent/CIW liveness, queue, current request, "
        "DISPLAY, top-level windows and hint. Works while CIW is blocked by a modal dialog "
        "and does not take the Instance lock.",
        _schema(
            {
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 5,
                }
            },
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "x11_keys",
        "List base keysym names currently usable by x11_key on the Agent X display.",
        _schema(
            {
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 5,
                }
            },
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "x11_screenshot",
        "Capture the CIW X11 window/region and return an MCP image content block (PNG) plus "
        "structured metadata (capture_rect, client_rect, window_id, window_fingerprint). "
        "Coordinates in the image map to root coordinates as capture_rect[0]+px, "
        "capture_rect[1]+py.",
        _schema(
            {
                "scope": {
                    "type": "string",
                    "enum": ["window", "content", "screen"],
                    "default": "window",
                },
                "window_id": {"type": "integer", "minimum": 1},
                "margin": {"type": "integer", "minimum": 0, "maximum": 4096, "default": 0},
                "include_cursor": {"type": "boolean", "default": True},
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 10,
                },
            },
            target=True,
        ),
        read_only=True,
        idempotent=True,
    )
    add(
        "x11_close_window",
        "Send an ICCCM WM_DELETE_WINDOW close request to the window (single step, requires "
        "expect_fingerprint). This is not equivalent to OK/Yes; verify with x11_diagnose.",
        _schema(
            {
                "window_id": {"type": "integer", "minimum": 1},
                "expect_fingerprint": {"type": "string", "minLength": 1, "maxLength": 256},
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 5,
                },
            },
            required=("window_id", "expect_fingerprint"),
            target=True,
        ),
        read_only=False,
        destructive=True,
        idempotent=False,
    )
    add(
        "x11_key",
        "Inject one unmodified keysym (for example Escape or Return) into the active/focused "
        "window (single step, requires expect_fingerprint; reports delivered, not effect).",
        _schema(
            {
                "window_id": {"type": "integer", "minimum": 1},
                "key": {"type": "string", "minLength": 1, "maxLength": 64},
                "expect_fingerprint": {"type": "string", "minLength": 1, "maxLength": 256},
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 5,
                },
            },
            required=("window_id", "key", "expect_fingerprint"),
            target=True,
        ),
        read_only=False,
        destructive=False,
        idempotent=False,
    )
    add(
        "x11_click",
        "Click at screen ROOT coordinates in the active/focused window (single step, requires "
        "expect_fingerprint; reports delivered, not effect). For screenshot pixel (px, py) use "
        "x = capture_rect[0] + px, y = capture_rect[1] + py.",
        _schema(
            {
                "window_id": {"type": "integer", "minimum": 1},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {
                    "type": "string",
                    "enum": ["left", "middle", "right"],
                    "default": "left",
                },
                "expect_fingerprint": {"type": "string", "minLength": 1, "maxLength": 256},
                "timeout": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 60,
                    "default": 5,
                },
            },
            required=("window_id", "x", "y", "expect_fingerprint"),
            target=True,
        ),
        read_only=False,
        destructive=False,
        idempotent=False,
    )
    entries.sort(key=lambda item: item[0])
    return [
        {
            "name": name,
            "title": title,
            "description": description,
            "inputSchema": schema,
            "annotations": annotations,
        }
        for name, title, description, schema, annotations in entries
    ]


_TOOL_DEFINITIONS = _build_definitions()


def tool_definitions() -> list[dict[str, Any]]:
    """Return a copy-safe list of MCP tool definitions in stable name order."""

    return [dict(item) for item in _TOOL_DEFINITIONS]


def _validate_value(name: str, value: Any, spec: dict[str, Any]) -> None:
    expected = spec.get("type")
    if expected == "string":
        if not isinstance(value, str):
            raise InvalidArguments(f"{name} must be a string")
        if "minLength" in spec and len(value) < spec["minLength"]:
            raise InvalidArguments(f"{name} must have at least {spec['minLength']} characters")
        if "maxLength" in spec and len(value) > spec["maxLength"]:
            raise InvalidArguments(f"{name} must have at most {spec['maxLength']} characters")
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidArguments(f"{name} must be an integer")
        if "minimum" in spec and value < spec["minimum"]:
            raise InvalidArguments(f"{name} must be >= {spec['minimum']}")
        if "maximum" in spec and value > spec["maximum"]:
            raise InvalidArguments(f"{name} must be <= {spec['maximum']}")
    elif expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidArguments(f"{name} must be a number")
        number = float(value)
        if not math.isfinite(number):
            raise InvalidArguments(f"{name} must be finite")
        if "minimum" in spec and number < spec["minimum"]:
            raise InvalidArguments(f"{name} must be >= {spec['minimum']}")
        if "maximum" in spec and number > spec["maximum"]:
            raise InvalidArguments(f"{name} must be <= {spec['maximum']}")
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise InvalidArguments(f"{name} must be a boolean")
    elif expected == "array":
        if not isinstance(value, list):
            raise InvalidArguments(f"{name} must be an array")
        if "minItems" in spec and len(value) < spec["minItems"]:
            raise InvalidArguments(f"{name} must have at least {spec['minItems']} items")
        if "maxItems" in spec and len(value) > spec["maxItems"]:
            raise InvalidArguments(f"{name} must have at most {spec['maxItems']} items")
    elif expected == "object" and not isinstance(value, dict):
        raise InvalidArguments(f"{name} must be an object")
    if "enum" in spec and value not in spec["enum"]:
        raise InvalidArguments(f"{name} must be one of {spec['enum']}")


def _validate_arguments(schema: dict[str, Any], arguments: Any) -> dict[str, Any]:
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise InvalidArguments("arguments must be an object")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    for name in required:
        if name not in arguments:
            raise InvalidArguments(f"missing required argument: {name}")
    for name, value in arguments.items():
        if name not in properties:
            raise InvalidArguments(f"unknown argument: {name}")
        _validate_value(name, value, properties[name])
    result = dict(arguments)
    for name, spec in properties.items():
        if name not in result and "default" in spec:
            result[name] = spec["default"]
    return result


class _RateLimiter:
    def __init__(
        self,
        limits: dict[str, int] | None,
        clock,
    ) -> None:
        self._limits = dict(DEFAULT_RATE_LIMITS if limits is None else limits)
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def check(self, name: str) -> tuple[bool, int]:
        limit = self._limits.get(name)
        if not limit or limit <= 0:
            return True, 0
        now = float(self._clock())
        with self._lock:
            hits = self._hits.setdefault(name, deque())
            while hits and now - hits[0] >= _RATE_WINDOW:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, int((hits[0] + _RATE_WINDOW - now) * 1000))
                return False, retry_after
            hits.append(now)
            return True, 0


def _status_for_code(code: str) -> str:
    return {
        "BUSY": "busy",
        "TIMEOUT": "timeout",
        "UNCERTAIN": "uncertain",
        "REJECTED": "rejected",
        "RATE_LIMITED": "rate_limited",
    }.get(code, "error")


def _error_info(exc: BaseException, limits: PreviewLimits) -> tuple[dict[str, Any], bool]:
    code = str(getattr(exc, "code", "") or "INTERNAL_ERROR")
    if not isinstance(exc, SkillConnectError):
        code = "INTERNAL_ERROR"
    raw_message = str(exc) or type(exc).__name__
    message_truncated = len(raw_message) > limits.max_string_chars
    message = raw_message[: limits.max_string_chars]
    raw_details = getattr(exc, "details", None)
    details, details_truncated = json_safe(raw_details or {}, limits)
    request_id = getattr(exc, "request_id", None)
    retryable = bool(getattr(exc, "retryable", False))
    info: dict[str, Any] = {
        "code": code,
        "message": message,
        "details": details,
        "request_id": request_id,
        "retryable": retryable,
    }
    if message_truncated:
        info["message_truncated"] = True
    return info, message_truncated or details_truncated


def _result_payload(result: Result, limits: PreviewLimits) -> tuple[dict[str, Any], bool]:
    value, value_truncated = json_safe(result.value, limits)
    payload: dict[str, Any] = {
        "ok": bool(result.ok),
        "status": result.status,
        "value": value,
        "request_id": result.request_id,
        "instance": result.instance,
        "executed": bool(result.executed),
        "retryable": bool(result.retryable),
        "queue_ms": result.queue_ms,
        "exec_ms": result.exec_ms,
        "transfer_ms": result.transfer_ms,
        "duration_ms": result.duration_ms,
        "chunked": bool(result.chunked),
    }
    truncated = value_truncated
    if result.error is not None:
        details, details_truncated = json_safe(result.error.details, limits)
        payload["error"] = {
            "code": result.error.code,
            "message": result.error.message,
            "details": details,
            "request_id": result.error.request_id,
            "retryable": bool(result.error.retryable),
        }
        truncated = truncated or details_truncated
    if truncated:
        payload["truncated"] = True
        payload["truncation"] = {
            "reason": "preview_limit",
            "max_items": limits.max_items,
            "max_string_chars": limits.max_string_chars,
        }
    return payload, not result.ok


def _session_payload(session: SessionInfo) -> dict[str, Any]:
    return {
        "code": session.code,
        "label": session.label,
        "pid": session.pid,
        "workdir": session.workdir,
        "hostname": session.hostname,
        "agent_alive": bool(session.agent_alive),
        "ciw_alive": bool(session.ciw_alive),
        "agent_version": session.agent_version,
        "last_seen": session.last_seen,
    }


def _client_version_fields(client: Any) -> dict[str, Any]:
    return {
        "client_version": getattr(client, "client_version", __version__),
        "bridge_version": getattr(client, "bridge_version", None),
    }


def _window_payload(window: Any) -> dict[str, Any]:
    return {
        "window_id": window.window_id,
        "frame_window_id": window.frame_window_id,
        "title": window.title,
        "wm_class": list(window.wm_class),
        "pid": window.pid,
        "client_rect": list(window.client_rect) if window.client_rect is not None else None,
        "frame_rect": list(window.frame_rect) if window.frame_rect is not None else None,
        "window_types": list(window.window_types),
        "states": list(window.states),
        "transient_for": window.transient_for,
        "resource_base": window.resource_base,
        "viewable": bool(window.viewable),
        "active": bool(window.active),
        "focused": bool(window.focused),
        "modal": bool(window.modal),
        "fingerprint": window.fingerprint,
        "protocols": list(window.protocols),
    }


def _job_status_payload(entry: JobEntry, status: JobStatus) -> dict[str, Any]:
    return {
        "job_id": entry.job_id,
        "profile": entry.profile,
        "instance": entry.code,
        "state": status.state,
        "done": bool(status.done),
        "started_at": status.started_at,
        "finished_at": status.finished_at,
        "duration_ms": status.duration_ms,
        "error_type": status.error_type,
        "error_code": status.error_code,
        "error_message": status.error_message,
    }


class Toolbox:
    """Thread-safe tool dispatcher over an :class:`McpRuntime`."""

    def __init__(
        self,
        runtime: McpRuntime,
        *,
        limits: PreviewLimits = DEFAULT_LIMITS,
        rate_limits: dict[str, int] | None = None,
        clock=None,
    ) -> None:
        self.runtime = runtime
        self.limits = limits
        self._definitions = {item["name"]: item for item in tool_definitions()}
        self._rate_limiter = _RateLimiter(rate_limits, clock or time.monotonic)

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))

    @property
    def definitions(self) -> list[dict[str, Any]]:
        return [self._definitions[name] for name in sorted(self._definitions)]

    def definition(self, name: str) -> dict[str, Any] | None:
        return self._definitions.get(name)

    def call(self, name: str, arguments: Any = None) -> ToolReply:
        definition = self._definitions.get(name)
        if definition is None:
            raise KeyError(name)
        try:
            args = _validate_arguments(definition["inputSchema"], arguments)
        except SkillConnectError as exc:
            return self._error_reply(exc)
        allowed, retry_after_ms = self._rate_limiter.check(name)
        if not allowed:
            return self._error_reply(
                SkillConnectError(
                    f"rate limit exceeded for {name}; retry later",
                    code="RATE_LIMITED",
                    details={
                        "tool": name,
                        "retry_after_ms": retry_after_ms,
                        "window_seconds": _RATE_WINDOW,
                    },
                    retryable=True,
                )
            )
        handler = getattr(self, f"_tool_{name}")
        try:
            return handler(args)
        except SkillConnectError as exc:
            return self._error_reply(exc)
        except re.error as exc:
            return self._error_reply(InvalidArguments(f"invalid regular expression: {exc}"))
        except (TypeError, ValueError) as exc:
            return self._error_reply(InvalidArguments(str(exc)))
        except Exception as exc:
            logger.warning("tool %s failed: %s: %s", name, type(exc).__name__, exc)
            return self._error_reply(exc)

    # ---------- reply helpers ----------

    def _reply(
        self,
        structured: dict[str, Any],
        *,
        is_error: bool = False,
        images: list[dict[str, Any]] | None = None,
    ) -> ToolReply:
        return ToolReply(structured=structured, is_error=is_error, images=list(images or []))

    def _result_reply(self, result: Result, *, extra: dict[str, Any] | None = None) -> ToolReply:
        payload, is_error = _result_payload(result, self.limits)
        if extra:
            payload.update(extra)
        return self._reply(payload, is_error=is_error)

    def _error_reply(
        self,
        exc: BaseException,
        *,
        extra: dict[str, Any] | None = None,
    ) -> ToolReply:
        info, truncated = _error_info(exc, self.limits)
        structured: dict[str, Any] = {
            "ok": False,
            "status": _status_for_code(str(info["code"])),
            "error": info,
            "request_id": info.get("request_id"),
            "retryable": bool(info.get("retryable", False)),
        }
        if truncated:
            structured["truncated"] = True
            structured["truncation"] = {"reason": "preview_limit"}
        if extra:
            structured.update(extra)
        return self._reply(structured, is_error=True)

    # ---------- base tools ----------

    def _tool_status(self, args: dict[str, Any]) -> ToolReply:
        effective, client = self.runtime.profile_client(args.get("profile"))
        connected = False
        try:
            client.check_connection(timeout=10.0)
            connected = True
            sessions = client.sessions
        except SkillConnectError as exc:
            info, truncated = _error_info(exc, self.limits)
            structured: dict[str, Any] = {
                "ok": False,
                "status": "unreachable",
                "profile": effective,
                "connected": connected,
                "error": info,
                "request_id": info.get("request_id"),
                "retryable": bool(info.get("retryable", False)),
            }
            if truncated:
                structured["truncated"] = True
            return self._reply(structured, is_error=False)
        instances = [_session_payload(item) for item in sessions]
        return self._reply(
            {
                "ok": True,
                "status": "ok",
                "profile": effective,
                "connected": True,
                "instance_count": len(instances),
                "instances": instances,
                **_client_version_fields(client),
            }
        )

    def _tool_list_instances(self, args: dict[str, Any]) -> ToolReply:
        effective, client = self.runtime.profile_client(args.get("profile"))
        instances = [_session_payload(item) for item in client.sessions]
        return self._reply(
            {
                "ok": True,
                "status": "ok",
                "profile": effective,
                "instance_count": len(instances),
                "instances": instances,
                **_client_version_fields(client),
            }
        )

    def _tool_instance_busy(self, args: dict[str, Any]) -> ToolReply:
        effective, code, _, instance = self.runtime.probe_instance(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )
        status: BusyStatus = instance.busy(timeout=float(args["timeout"]))
        return self._reply(
            {
                "ok": True,
                "status": "ok",
                "profile": effective,
                "instance": code,
                "state": status.state,
                "queue_depth": status.queue_depth,
                "running_request": status.running_request,
                "waited_ms": status.waited_ms,
            }
        )

    def _tool_lookup_skill(self, args: dict[str, Any]) -> ToolReply:
        effective, code, _, instance = self.runtime.probe_instance(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )
        pattern = args["pattern"]
        try:
            found = instance.namespace().search_functions(pattern)
        except re.error as exc:
            raise InvalidArguments(f"invalid regular expression: {exc}") from exc
        names = sorted({str(getattr(item, "_name", item)) for item in found})
        total = len(names)
        offset = int(args["offset"])
        limit = int(args["limit"])
        page = names[offset : offset + limit]
        truncated = offset + len(page) < total
        payload: dict[str, Any] = {
            "ok": True,
            "status": "ok",
            "profile": effective,
            "instance": code,
            "scope": "IL official function cache",
            "pattern": pattern,
            "matches": page,
            "total": total,
            "offset": offset,
            "limit": limit,
            "truncated": truncated,
        }
        if truncated:
            payload["next_offset"] = offset + len(page)
        return self._reply(payload)

    def _tool_describe_skill(self, args: dict[str, Any]) -> ToolReply:
        effective, code, _, instance = self.runtime.probe_instance(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )
        namespace = args["namespace"]
        name = args["name"]
        namespace_obj = instance.namespace(namespace)
        function = namespace_obj.func[name]
        doc = function.document(timeout=float(args["timeout"]))
        payload: dict[str, Any] = {
            "ok": True,
            "profile": effective,
            "instance": code,
            "namespace": namespace,
            "name": name,
            "documentation": doc,
            "has_documentation": doc is not None,
            "status": "ok" if doc is not None else "no_document",
        }
        return self._reply(payload)

    def _tool_skill_exec(self, args: dict[str, Any]) -> ToolReply:
        effective, code, _, instance = self.runtime.exec_instance(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )
        result = instance.exec(args["skill_code"], timeout=float(args["timeout"]))
        return self._result_reply(result, extra={"profile": effective, "instance": code})

    def _tool_skill_submit(self, args: dict[str, Any]) -> ToolReply:
        timeout = args.get("timeout")
        entry = self.runtime.submit_job(
            profile=args.get("profile"),
            code=args.get("code"),
            label=args.get("label"),
            skill_code=args["skill_code"],
            timeout=float(timeout) if timeout is not None else None,
        )
        status = entry.job.status()
        payload = _job_status_payload(entry, status)
        payload.update({"ok": True, "status": "ok", "created_at": entry.created_at})
        return self._reply(payload)

    def _tool_job_status(self, args: dict[str, Any]) -> ToolReply:
        entry = self.runtime.get_job(args["job_id"])
        payload = _job_status_payload(entry, entry.job.status())
        payload.update({"ok": True, "status": "ok"})
        return self._reply(payload)

    def _tool_job_result(self, args: dict[str, Any]) -> ToolReply:
        entry = self.runtime.get_job(args["job_id"])
        wait_seconds = float(args["wait_seconds"])
        try:
            result = entry.job.result(timeout=wait_seconds)
        except TimeoutError:
            status = entry.job.status()
            payload = _job_status_payload(entry, status)
            payload.update({"ok": True, "status": "pending", "pending": True})
            return self._reply(payload)
        except Exception as exc:
            status = entry.job.status()
            return self._error_reply(
                exc,
                extra={
                    "job_id": entry.job_id,
                    "profile": entry.profile,
                    "instance": entry.code,
                    "state": status.state,
                    "pending": False,
                },
            )
        if isinstance(result, Result):
            reply = self._result_reply(result)
            reply.structured.update(
                {
                    "job_id": entry.job_id,
                    "profile": entry.profile,
                    "instance": entry.code,
                    "state": "finished",
                    "pending": False,
                }
            )
            return reply
        value, truncated = json_safe(result, self.limits)
        payload = {
            "ok": True,
            "status": "ok",
            "job_id": entry.job_id,
            "state": "finished",
            "pending": False,
            "value": value,
        }
        if truncated:
            payload["truncated"] = True
        return self._reply(payload)

    def _tool_job_close(self, args: dict[str, Any]) -> ToolReply:
        entry = self.runtime.get_job(args["job_id"])
        entry.job.close()
        payload = _job_status_payload(entry, entry.job.status())
        payload.update({"ok": True, "status": "ok"})
        return self._reply(payload)

    def _tool_query_request(self, args: dict[str, Any]) -> ToolReply:
        effective, code, _, instance = self.runtime.probe_instance(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )
        result = instance.query(args["request_id"])
        return self._result_reply(result, extra={"profile": effective, "instance": code})

    # ---------- X11 sideband tools ----------

    def _x11(self, args: dict[str, Any]) -> tuple[str, str, Any]:
        return self.runtime.x11_session(
            args.get("profile"), code=args.get("code"), label=args.get("label")
        )

    def _tool_x11_diagnose(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        diagnosis = x11.diagnose(timeout=float(args["timeout"]))
        windows = [_window_payload(item) for item in diagnosis.windows]
        return self._reply(
            {
                "ok": True,
                "status": "ok",
                "profile": effective,
                "instance": code,
                "agent_alive": bool(diagnosis.agent_alive),
                "ciw_alive": bool(diagnosis.ciw_alive),
                "queue_depth": diagnosis.queue_depth,
                "running_request": diagnosis.running_request,
                "x11_state": diagnosis.x11_state,
                "x11_error": diagnosis.x11_error,
                "display": diagnosis.display,
                "windows": windows,
                "active_window_id": diagnosis.active_window_id,
                "focused_window_id": diagnosis.focused_window_id,
                "hint": diagnosis.hint,
                "observed_at": diagnosis.observed_at,
            }
        )

    def _tool_x11_keys(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        keys = x11.keys(timeout=float(args["timeout"]))
        return self._reply(
            {
                "ok": True,
                "status": "ok",
                "profile": effective,
                "instance": code,
                "keys": list(keys),
            }
        )

    def _tool_x11_screenshot(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        shot = x11.screenshot(
            scope=args["scope"],
            window_id=args.get("window_id"),
            margin=int(args["margin"]),
            include_cursor=bool(args["include_cursor"]),
            timeout=float(args["timeout"]),
        )
        encoded = base64.b64encode(shot.png).decode("ascii")
        structured = {
            "ok": True,
            "status": "ok",
            "profile": effective,
            "instance": code,
            "width": shot.width,
            "height": shot.height,
            "captured_at": shot.captured_at,
            "scope": shot.scope,
            "include_cursor": bool(shot.include_cursor),
            "window_id": shot.window_id,
            "frame_window_id": shot.frame_window_id,
            "capture_rect": list(shot.capture_rect),
            "client_rect": list(shot.client_rect) if shot.client_rect is not None else None,
            "frame_rect": list(shot.frame_rect) if shot.frame_rect is not None else None,
            "cursor_position": (
                list(shot.cursor_position) if shot.cursor_position is not None else None
            ),
            "window_fingerprint": shot.window_fingerprint,
            "png_bytes": len(shot.png),
            "png_sha256": hashlib.sha256(shot.png).hexdigest(),
        }
        return self._reply(
            structured,
            images=[{"type": "image", "data": encoded, "mimeType": "image/png"}],
        )

    def _tool_x11_close_window(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        x11.close_window(
            int(args["window_id"]),
            expect_fingerprint=args["expect_fingerprint"],
            timeout=float(args["timeout"]),
        )
        return self._reply(
            {
                "ok": True,
                "status": "requested",
                "profile": effective,
                "instance": code,
                "window_id": args["window_id"],
                "delivered": True,
                "observed_change": None,
                "note": "WM_DELETE_WINDOW close request sent; verify with x11_diagnose",
            }
        )

    def _tool_x11_key(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        x11.key(
            int(args["window_id"]),
            args["key"],
            expect_fingerprint=args["expect_fingerprint"],
            timeout=float(args["timeout"]),
        )
        return self._reply(
            {
                "ok": True,
                "status": "delivered",
                "profile": effective,
                "instance": code,
                "window_id": args["window_id"],
                "key": args["key"],
                "delivered": True,
                "observed_change": None,
            }
        )

    def _tool_x11_click(self, args: dict[str, Any]) -> ToolReply:
        effective, code, x11 = self._x11(args)
        x11.click(
            int(args["window_id"]),
            int(args["x"]),
            int(args["y"]),
            button=args["button"],
            expect_fingerprint=args["expect_fingerprint"],
            timeout=float(args["timeout"]),
        )
        return self._reply(
            {
                "ok": True,
                "status": "delivered",
                "profile": effective,
                "instance": code,
                "window_id": args["window_id"],
                "x": args["x"],
                "y": args["y"],
                "button": args["button"],
                "delivered": True,
                "observed_change": None,
            }
        )
