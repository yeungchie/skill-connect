from __future__ import annotations

import base64
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from skill_connect import (
    BusyStatus,
    Diagnosis,
    Result,
    Screenshot,
    SessionInfo,
    WindowInfo,
)
from skill_connect.client.job import Job
from skill_connect.errors import (
    BusyError,
    SkillTimeout,
    X11Timeout,
    X11Unavailable,
)
from skill_connect.mcp.convert import PreviewLimits
from skill_connect.mcp.runtime import MAX_JOBS, JobEntry, McpRuntime
from skill_connect.mcp.tools import Toolbox, tool_definitions
from skill_connect.values.namespace import NamespaceCollection


class ToolInstance:
    def __init__(self, client: ToolClient, code: str) -> None:
        self.client = client
        self.code = code
        self.display = code
        self.exec_calls: list[tuple[str, Any]] = []
        self.busy_calls: list[float] = []
        self.query_calls: list[str] = []
        self.help_calls: list[dict[str, Any]] = []
        self._official_names = client.backend.official_names
        self._official_functions = None

    def _load_official_functions(self) -> tuple[str, ...]:
        return self._official_names

    @property
    def namespace(self) -> NamespaceCollection:
        return NamespaceCollection(self)

    def _op(self, op: str, **kwargs: Any) -> Any:
        if op == "namespace_get":
            return kwargs.get("name") in {"IL", "ycGeom"}
        if op == "function_help":
            self.help_calls.append(kwargs)
            name = kwargs["name"]
            namespace = kwargs.get("namespace", "IL")
            errors = self.client.backend.doc_errors
            if errors:
                error = errors.pop(0)
                if error is not None:
                    raise error
            key = f"{namespace}::{name}" if namespace != "IL" else name
            doc = self.client.backend.docs.get(key)
            return "" if doc is None else doc
        raise AssertionError(f"unexpected op: {op}")

    def exec(self, skill_code: str, *, timeout: float | None = None) -> Result:
        self.exec_calls.append((skill_code, timeout))
        block = self.client.backend.exec_block
        if block is not None:
            block.wait(5.0)
        return self.client.backend.exec_result

    def busy(self, timeout: float = 1.0) -> BusyStatus:
        self.busy_calls.append(timeout)
        if self.client.backend.busy_error is not None:
            raise self.client.backend.busy_error
        return self.client.backend.busy_result

    def query(self, request_id: str) -> Result:
        self.query_calls.append(request_id)
        return self.client.backend.query_result

    def close(self) -> None:
        pass


class ToolX11:
    def __init__(self, code: str, backend: ToolBackend) -> None:
        self.code = code
        self.backend = backend
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def diagnose(self, timeout: float = 5.0) -> Diagnosis:
        self.calls.append(("diagnose", {"timeout": timeout}))
        if self.backend.diagnose_sequence:
            item = self.backend.diagnose_sequence.pop(0)
            if isinstance(item, Exception):
                raise item
            if item is not None:
                return item
        if self.backend.x11_error is not None:
            raise self.backend.x11_error
        return self.backend.diagnosis

    def keys(self, timeout: float = 5.0) -> tuple[str, ...]:
        self.calls.append(("keys", {"timeout": timeout}))
        return ("Escape", "Return")

    def screenshot(
        self,
        scope: str = "window",
        window_id: int | None = None,
        margin: int = 0,
        include_cursor: bool = True,
        timeout: float = 10.0,
    ) -> Screenshot:
        self.calls.append(
            (
                "screenshot",
                {
                    "scope": scope,
                    "window_id": window_id,
                    "margin": margin,
                    "include_cursor": include_cursor,
                    "timeout": timeout,
                },
            )
        )
        return self.backend.screenshot

    def close_window(
        self, window_id: int, *, expect_fingerprint: str, timeout: float = 5.0
    ) -> None:
        self.calls.append(
            (
                "close_window",
                {
                    "window_id": window_id,
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def key(
        self,
        window_id: int,
        key: str,
        *,
        modifiers: list[str] | tuple[str, ...] = (),
        expect_fingerprint: str,
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "key",
                {
                    "window_id": window_id,
                    "key": key,
                    "modifiers": list(modifiers),
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def key_active(
        self,
        key: str,
        *,
        modifiers: list[str] | tuple[str, ...] = (),
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "key_active",
                {
                    "key": key,
                    "modifiers": list(modifiers),
                    "timeout": timeout,
                },
            )
        )

    def type_text(
        self,
        text: str,
        *,
        interval: float = 0.01,
        timeout: float = 10.0,
    ) -> None:
        self.calls.append(
            (
                "type_text",
                {
                    "text": text,
                    "interval": interval,
                    "timeout": timeout,
                },
            )
        )

    def click(
        self,
        window_id: int,
        x: int,
        y: int,
        *,
        button: str = "left",
        clicks: int = 1,
        interval: float = 0.1,
        modifiers: list[str] | tuple[str, ...] = (),
        expect_fingerprint: str,
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "click",
                {
                    "window_id": window_id,
                    "x": x,
                    "y": y,
                    "button": button,
                    "clicks": clicks,
                    "interval": interval,
                    "modifiers": list(modifiers),
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def scroll(
        self,
        window_id: int,
        x: int,
        y: int,
        *,
        direction: str = "down",
        amount: int = 3,
        expect_fingerprint: str,
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "scroll",
                {
                    "window_id": window_id,
                    "x": x,
                    "y": y,
                    "direction": direction,
                    "amount": amount,
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def drag(
        self,
        window_id: int,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        button: str = "left",
        steps: int = 12,
        duration: float = 0.25,
        expect_fingerprint: str,
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "drag",
                {
                    "window_id": window_id,
                    "start": tuple(start),
                    "end": tuple(end),
                    "button": button,
                    "steps": steps,
                    "duration": duration,
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def hover(
        self,
        window_id: int,
        x: int,
        y: int,
        *,
        duration: float = 0.2,
        expect_fingerprint: str,
        timeout: float = 5.0,
    ) -> None:
        self.calls.append(
            (
                "hover",
                {
                    "window_id": window_id,
                    "x": x,
                    "y": y,
                    "duration": duration,
                    "expect_fingerprint": expect_fingerprint,
                    "timeout": timeout,
                },
            )
        )

    def activate_window(self, window_id: int, *, timeout: float = 5.0) -> None:
        self.calls.append(
            (
                "activate_window",
                {
                    "window_id": window_id,
                    "timeout": timeout,
                },
            )
        )

    def wait_window(
        self,
        predicate: Any = None,
        *,
        title: str | None = None,
        wm_class: str | None = None,
        timeout: float = 8.0,
        interval: float = 0.05,
    ) -> WindowInfo | None:
        self.calls.append(
            (
                "wait_window",
                {
                    "predicate": predicate,
                    "title": title,
                    "wm_class": wm_class,
                    "timeout": timeout,
                    "interval": interval,
                },
            )
        )
        return self.backend.wait_window_result

    def wait_modal(self, timeout: float = 8.0) -> WindowInfo | None:
        self.calls.append(("wait_modal", {"timeout": timeout}))
        return self.backend.wait_window_result

    def wait_window_closed(
        self,
        target: WindowInfo | int | None = None,
        *,
        title: str | None = None,
        wm_class: str | None = None,
        predicate: Any = None,
        timeout: float = 8.0,
        interval: float = 0.05,
    ) -> bool:
        self.calls.append(
            (
                "wait_window_closed",
                {
                    "target": target,
                    "title": title,
                    "wm_class": wm_class,
                    "predicate": predicate,
                    "timeout": timeout,
                    "interval": interval,
                },
            )
        )
        return self.backend.wait_window_closed_result


class ToolClient:
    client_version = "0.2.0"
    bridge_version = "0.3.0"

    def __init__(self, profile: str, backend: ToolBackend) -> None:
        self.profile = profile
        self.backend = backend
        self.closed = False
        self.instance_calls: list[tuple[str, bool]] = []
        self.x11_sessions: list[ToolX11] = []

    @property
    def sessions(self) -> tuple[SessionInfo, ...]:
        if self.backend.sessions_error is not None:
            raise self.backend.sessions_error
        return tuple(self.backend.sessions)

    def check_connection(self, timeout: float = 10.0) -> None:
        if self.backend.connection_error is not None:
            raise self.backend.connection_error

    def instance(self, code: str, *, lazy_init: bool = False, timeout: float | None = None):
        self.instance_calls.append((code, lazy_init))
        return ToolInstance(self, code)

    def x11(self, code: str | None = None, *, label: str | None = None):
        x11 = ToolX11(str(code), self.backend)
        self.x11_sessions.append(x11)
        return x11

    def submit(self, fn, *args: Any, **kwargs: Any) -> Job:
        return Job(fn, *args, **kwargs)

    def close(self) -> None:
        self.closed = True


class ToolBackend:
    def __init__(self) -> None:
        self.clients: list[ToolClient] = []
        self.sessions = [
            SessionInfo(
                code="AAAA1111",
                label="main#1",
                pid=10,
                workdir="/work",
                hostname="eda7",
                agent_alive=True,
                ciw_alive=True,
                agent_version="0.1.0",
                origin="headless",
            )
        ]
        self.sessions_error: Exception | None = None
        self.connection_error: Exception | None = None
        self.exec_block: threading.Event | None = None
        self.exec_result = Result(
            status="ok",
            value=42,
            request_id="r_exec",
            instance="AAAA1111",
            executed=True,
            exec_ms=5,
            duration_ms=5,
        )
        self.busy_result = BusyStatus(
            state="idle", queue_depth=0, running_request=None, waited_ms=3
        )
        self.busy_error: Exception | None = None
        self.query_result = Result(
            status="ok", value="late", request_id="r_late", instance="AAAA1111"
        )
        self.official_names = ("dbCreateRect", "dbDeleteObject", "geOpen")
        self.docs: dict[str, str] = {"dbCreateRect": "Draws a rectangle."}
        self.doc_errors: list[Exception | None] = []
        self.x11_error: Exception | None = None
        self.diagnose_sequence: list[Any] = []
        self.diagnosis = Diagnosis(
            agent_alive=True,
            ciw_alive=True,
            queue_depth=1,
            running_request="r_blocked",
            x11_state="ok",
            x11_error=None,
            display=":0.0",
            windows=(
                WindowInfo(
                    window_id=11,
                    frame_window_id=12,
                    title="Warning",
                    wm_class=("virtuoso", "Virtuoso"),
                    pid=99,
                    client_rect=(10, 20, 100, 80),
                    frame_rect=(8, 18, 104, 84),
                    window_types=("dialog",),
                    states=("viewable",),
                    transient_for=5,
                    resource_base=7,
                    viewable=True,
                    active=True,
                    focused=True,
                    modal=True,
                    fingerprint="fp1",
                    protocols=("WM_DELETE_WINDOW",),
                ),
            ),
            active_window_id=11,
            focused_window_id=11,
            hint="suspected_modal_dialog",
            observed_at=123.4,
        )
        self.screenshot = Screenshot(
            png=b"\x89PNG\r\n\x1a\nfake",
            width=10,
            height=20,
            captured_at=123.4,
            scope="window",
            include_cursor=True,
            window_id=11,
            frame_window_id=12,
            capture_rect=(100, 200, 10, 20),
            client_rect=(100, 200, 10, 20),
            frame_rect=(98, 198, 14, 24),
            cursor_position=(105, 210),
            window_fingerprint="fp1",
        )
        self.wait_window_result: WindowInfo | None = self.diagnosis.windows[0]
        self.wait_window_closed_result = True

    def factory(self, profile: str) -> ToolClient:
        client = ToolClient(profile, self)
        self.clients.append(client)
        return client


def make_toolbox(
    backend: ToolBackend | None = None,
    *,
    limits: PreviewLimits | None = None,
    rate_limits: dict[str, int] | None = None,
    clock=None,
    sleep=None,
) -> tuple[Toolbox, ToolBackend]:
    backend = backend or ToolBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    toolbox = Toolbox(
        runtime,
        limits=limits or PreviewLimits(),
        rate_limits={} if rate_limits is None else rate_limits,
        clock=clock,
        sleep=sleep or (lambda _seconds: None),
    )
    return toolbox, backend


def test_tool_definitions_shape_and_annotations() -> None:
    definitions = tool_definitions()
    names = [item["name"] for item in definitions]

    assert names == sorted(names)
    assert set(names) == {
        "status",
        "list_instances",
        "instance_busy",
        "lookup_skill",
        "describe_skill",
        "skill_exec",
        "query_request",
        "skill_submit",
        "job_status",
        "job_result",
        "job_close",
        "x11_diagnose",
        "x11_screenshot",
        "x11_keys",
        "x11_close_window",
        "x11_key",
        "x11_key_active",
        "x11_click",
        "x11_type_text",
        "x11_scroll",
        "x11_drag",
        "x11_hover",
        "x11_activate_window",
        "x11_wait_window",
        "x11_wait_modal",
        "x11_wait_window_closed",
    }
    for item in definitions:
        assert isinstance(item["description"], str) and item["description"]
        schema = item["inputSchema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        annotations = item["annotations"]
        assert set(annotations) == {
            "readOnlyHint",
            "destructiveHint",
            "idempotentHint",
            "openWorldHint",
        }
    by_name = {item["name"]: item for item in definitions}
    assert by_name["skill_exec"]["annotations"] == {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    assert "JOB_LIMIT" in by_name["skill_submit"]["description"]
    assert by_name["lookup_skill"]["annotations"]["readOnlyHint"] is True
    assert by_name["x11_screenshot"]["annotations"]["readOnlyHint"] is True
    assert by_name["x11_click"]["annotations"]["readOnlyHint"] is False
    assert by_name["skill_exec"]["inputSchema"]["properties"]["timeout"]["default"] == 60


def test_status_and_list_instances() -> None:
    toolbox, backend = make_toolbox()

    listed = toolbox.call("list_instances", {})
    assert listed.is_error is False
    assert listed.structured["profile"] == "dev"
    assert listed.structured["instance_count"] == 1
    assert listed.structured["client_version"] == "0.2.0"
    assert listed.structured["bridge_version"] == "0.3.0"
    assert listed.structured["instances"][0]["code"] == "AAAA1111"
    assert listed.structured["instances"][0]["label"] == "main#1"
    assert listed.structured["instances"][0]["origin"] == "headless"

    status = toolbox.call("status", {})
    assert status.is_error is False
    assert status.structured["connected"] is True
    assert status.structured["instance_count"] == 1
    assert status.structured["client_version"] == "0.2.0"
    assert status.structured["bridge_version"] == "0.3.0"

    backend.connection_error = SkillTimeout("connect timeout")
    status_down = toolbox.call("status", {})
    assert status_down.is_error is False
    assert status_down.structured["connected"] is False
    assert status_down.structured["error"]["code"] == "TIMEOUT"


def test_tool_argument_validation_and_target_errors() -> None:
    toolbox, backend = make_toolbox()
    backend.sessions.append(SessionInfo(code="BBBB2222", label="dup"))
    backend.sessions.append(SessionInfo(code="CCCC3333", label="dup"))

    missing = toolbox.call("instance_busy", {})
    assert missing.is_error is True
    assert missing.structured["error"]["code"] == "INVALID_ARGUMENT"

    both = toolbox.call("instance_busy", {"code": "AAAA1111", "label": "main#1"})
    assert both.is_error is True
    assert both.structured["error"]["code"] == "INVALID_ARGUMENT"

    unknown = toolbox.call("list_instances", {"nope": 1})
    assert unknown.is_error is True
    assert unknown.structured["error"]["code"] == "INVALID_ARGUMENT"

    wrong_type = toolbox.call("instance_busy", {"code": "AAAA1111", "timeout": True})
    assert wrong_type.is_error is True
    assert wrong_type.structured["error"]["code"] == "INVALID_ARGUMENT"

    ambiguous = toolbox.call("instance_busy", {"label": "dup"})
    assert ambiguous.is_error is True
    assert ambiguous.structured["error"]["code"] == "AMBIGUOUS_INSTANCE"

    not_found = toolbox.call("instance_busy", {"label": "missing"})
    assert not_found.is_error is True
    assert not_found.structured["error"]["code"] == "INSTANCE_NOT_FOUND"


def test_skill_exec_maps_result_and_uses_default_timeout() -> None:
    toolbox, backend = make_toolbox()
    backend.exec_result = Result(
        status="ok",
        value={"answer": 42},
        request_id="r_9",
        instance="AAAA1111",
        executed=True,
        exec_ms=12,
        duration_ms=12,
    )

    reply = toolbox.call("skill_exec", {"code": "aaaa-1111", "skill_code": "1+1"})

    assert reply.is_error is False
    structured = reply.structured
    assert structured["ok"] is True
    assert structured["status"] == "ok"
    assert structured["value"] == {"answer": 42}
    assert structured["request_id"] == "r_9"
    assert structured["instance"] == "AAAA1111"
    assert structured["executed"] is True
    assert structured["retryable"] is False
    exec_calls = backend.clients[-1].instance_calls
    assert exec_calls == [("AAAA1111", True)]

    # Find the instance through a fresh execution cache entry:
    _, _, _, exec_instance = toolbox.runtime.exec_instance(code="AAAA1111")
    assert exec_instance.exec_calls[-1] == ("1+1", 60.0)


def test_skill_exec_uncertain_is_error_with_request_id() -> None:
    toolbox, backend = make_toolbox()
    backend.exec_result = Result(
        status="uncertain",
        value=None,
        request_id="r_unknown",
        instance="AAAA1111",
        executed=True,
        retryable=True,
        error=None,
    )
    toolbox_result = toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "sleep(1)"})

    assert toolbox_result.is_error is True
    assert toolbox_result.structured["status"] == "uncertain"
    assert toolbox_result.structured["request_id"] == "r_unknown"
    assert toolbox_result.structured["retryable"] is True

    bad_timeout = toolbox.call(
        "skill_exec", {"code": "AAAA1111", "skill_code": "1", "timeout": 1000}
    )
    assert bad_timeout.is_error is True
    assert bad_timeout.structured["error"]["code"] == "INVALID_ARGUMENT"


def test_skill_exec_live_values_are_bounded_previews() -> None:
    limits = PreviewLimits(max_items=3, max_string_chars=8, max_structured_bytes=4096)
    toolbox, backend = make_toolbox(limits=limits)
    backend.exec_result = Result(
        status="ok",
        value=[1, 2, 3, 4, 5],
        request_id="r_big",
        instance="AAAA1111",
    )

    reply = toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "big"})

    assert reply.structured["truncated"] is True
    assert reply.structured["value"] == {
        "$type": "list",
        "length": 5,
        "items": [1, 2, 3],
        "truncated": True,
        "reason": "max_items",
    }
    json.dumps(reply.structured, allow_nan=False)
    result = reply.to_call_result(limits)
    assert result["isError"] is False
    assert result["content"][0]["type"] == "text"
    assert len(result["content"][0]["text"].encode("utf-8")) <= limits.max_text_bytes


def test_skill_submit_and_job_tools() -> None:
    toolbox, backend = make_toolbox()
    backend.exec_block = threading.Event()
    backend.exec_result = Result(status="ok", value="done", request_id="r_j", instance="AAAA1111")

    submitted = toolbox.call("skill_submit", {"code": "AAAA1111", "skill_code": "long()"})
    assert submitted.is_error is False
    job_id = submitted.structured["job_id"]
    assert submitted.structured["state"] == "running"
    assert submitted.structured["instance"] == "AAAA1111"

    status = toolbox.call("job_status", {"job_id": job_id})
    assert status.is_error is False
    assert status.structured["state"] == "running"
    assert status.structured["done"] is False

    pending = toolbox.call("job_result", {"job_id": job_id, "wait_seconds": 0})
    assert pending.is_error is False
    assert pending.structured["pending"] is True
    assert pending.structured["state"] == "running"

    close_running = toolbox.call("job_close", {"job_id": job_id})
    assert close_running.is_error is True
    assert close_running.structured["error"]["code"] == "JOB_RUNNING"

    backend.exec_block.set()
    finished = toolbox.call("job_result", {"job_id": job_id, "wait_seconds": 2})
    assert finished.is_error is False
    assert finished.structured["ok"] is True
    assert finished.structured["value"] == "done"
    assert finished.structured["job_id"] == job_id

    closed = toolbox.call("job_close", {"job_id": job_id})
    assert closed.is_error is False
    assert closed.structured["state"] == "closed"
    after_close = toolbox.call("job_result", {"job_id": job_id})
    assert after_close.is_error is True
    assert after_close.structured["error"]["code"] == "JOB_CLOSED"
    again = toolbox.call("job_close", {"job_id": job_id})
    assert again.is_error is False
    missing = toolbox.call("job_status", {"job_id": "j_missing"})
    assert missing.is_error is True
    assert missing.structured["error"]["code"] == "JOB_NOT_FOUND"


def test_skill_submit_reports_job_limit() -> None:
    class RunningJob:
        def __init__(self, job_id: str) -> None:
            self.job_id = job_id

        def status(self) -> SimpleNamespace:
            return SimpleNamespace(state="running", done=False)

    toolbox, _ = make_toolbox()
    runtime = toolbox.runtime
    for index in range(MAX_JOBS):
        job_id = f"j_{index:03d}"
        runtime._jobs[job_id] = JobEntry(
            job_id=job_id,
            profile="dev",
            code="AAAA1111",
            job=RunningJob(job_id),
            created_at=0.0,
        )

    reply = toolbox.call("skill_submit", {"code": "AAAA1111", "skill_code": "long()"})

    assert reply.is_error is True
    assert reply.structured["status"] == "busy"
    assert reply.structured["error"]["code"] == "JOB_LIMIT"
    assert reply.structured["retryable"] is True
    assert reply.structured["error"]["details"] == {
        "limit": MAX_JOBS,
        "running": MAX_JOBS,
        "pending": 0,
    }
    assert len(runtime._jobs) == MAX_JOBS


def test_probe_tools_use_separate_client_from_exec() -> None:
    toolbox, backend = make_toolbox()

    toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "1"})
    assert len(backend.clients) == 1  # exec instance client
    busy_reply = toolbox.call("instance_busy", {"code": "AAAA1111", "timeout": 2.5})
    queried = toolbox.call("query_request", {"code": "AAAA1111", "request_id": "r_late"})

    assert len(backend.clients) == 2  # probe client added
    assert busy_reply.structured["state"] == "idle"
    assert busy_reply.structured["instance"] == "AAAA1111"
    assert queried.is_error is False
    assert queried.structured["value"] == "late"
    probe_client = backend.clients[-1]
    exec_client = backend.clients[0]
    assert probe_client is not exec_client
    _, _, _, probe_instance = toolbox.runtime.probe_instance(code="AAAA1111")
    _, _, _, exec_instance = toolbox.runtime.exec_instance(code="AAAA1111")
    assert probe_instance.busy_calls == [2.5]
    assert probe_instance.query_calls == ["r_late"]
    assert exec_instance.busy_calls == []
    assert exec_instance.query_calls == []


def test_lookup_skill_searches_code_and_paginates() -> None:
    toolbox, backend = make_toolbox()

    reply = toolbox.call(
        "lookup_skill", {"code": "AAAA1111", "pattern": "^db", "limit": 1, "offset": 1}
    )

    assert reply.is_error is False
    assert reply.structured["matches"] == ["dbDeleteObject"]
    assert reply.structured["total"] == 2
    assert reply.structured["offset"] == 1
    assert reply.structured["limit"] == 1
    assert reply.structured["truncated"] is False
    first = toolbox.call("lookup_skill", {"code": "AAAA1111", "pattern": "^db", "limit": 1})
    assert first.structured["matches"] == ["dbCreateRect"]
    assert first.structured["truncated"] is True
    assert first.structured["next_offset"] == 1

    bad = toolbox.call("lookup_skill", {"code": "AAAA1111", "pattern": "["})
    assert bad.is_error is True
    assert bad.structured["error"]["code"] == "INVALID_ARGUMENT"


def test_describe_skill_statuses_and_namespace() -> None:
    toolbox, backend = make_toolbox()

    ok = toolbox.call("describe_skill", {"code": "AAAA1111", "name": "dbCreateRect"})
    assert ok.is_error is False
    assert ok.structured["status"] == "ok"
    assert ok.structured["has_documentation"] is True
    assert ok.structured["documentation"] == "Draws a rectangle."
    assert ok.structured["namespace"] == "IL"

    missing = toolbox.call("describe_skill", {"code": "AAAA1111", "name": "missingFn"})
    assert missing.is_error is False
    assert missing.structured["status"] == "no_document"
    assert missing.structured["has_documentation"] is False
    assert missing.structured["documentation"] is None

    backend.docs["ycGeom::Point"] = "point documentation"
    scoped = toolbox.call(
        "describe_skill",
        {"code": "AAAA1111", "name": "Point", "namespace": "ycGeom"},
    )
    assert scoped.is_error is False
    assert scoped.structured["documentation"] == "point documentation"
    assert scoped.structured["namespace"] == "ycGeom"

    backend.doc_errors = [BusyError("instance busy"), SkillTimeout("doc timeout")]
    busy = toolbox.call("describe_skill", {"code": "AAAA1111", "name": "dbCreateRect"})
    assert busy.is_error is True
    assert busy.structured["status"] == "busy"
    assert busy.structured["error"]["code"] == "BUSY"
    assert busy.structured["error"]["retryable"] is True
    timed_out = toolbox.call("describe_skill", {"code": "AAAA1111", "name": "dbCreateRect"})
    assert timed_out.is_error is True
    assert timed_out.structured["status"] == "timeout"
    assert timed_out.structured["error"]["code"] == "TIMEOUT"


def test_x11_read_tools_and_screenshot_image_block() -> None:
    toolbox, backend = make_toolbox()

    diagnosed = toolbox.call("x11_diagnose", {"code": "AAAA1111", "timeout": 2.0})
    assert diagnosed.is_error is False
    assert diagnosed.structured["hint"] == "suspected_modal_dialog"
    assert diagnosed.structured["running_request"] == "r_blocked"
    window = diagnosed.structured["windows"][0]
    assert window["window_id"] == 11
    assert window["fingerprint"] == "fp1"
    assert window["protocols"] == ["WM_DELETE_WINDOW"]

    keys = toolbox.call("x11_keys", {"code": "AAAA1111"})
    assert keys.structured["keys"] == ["Escape", "Return"]

    shot = toolbox.call(
        "x11_screenshot",
        {"code": "AAAA1111", "scope": "content", "window_id": 11, "include_cursor": False},
    )
    assert shot.is_error is False
    assert shot.structured["width"] == 10
    assert shot.structured["window_fingerprint"] == "fp1"
    assert shot.structured["capture_rect"] == [100, 200, 10, 20]
    assert "png" not in shot.structured
    result = shot.to_call_result(PreviewLimits())
    assert result["content"][0]["type"] == "text"
    image = result["content"][1]
    assert image["type"] == "image"
    assert image["mimeType"] == "image/png"
    assert base64.b64decode(image["data"]) == b"\x89PNG\r\n\x1a\nfake"

    x11 = backend.clients[0].x11_sessions[-1]
    assert x11.calls[-1] == (
        "screenshot",
        {
            "scope": "content",
            "window_id": 11,
            "margin": 0,
            "include_cursor": False,
            "timeout": 10.0,
        },
    )

    backend.x11_error = X11Unavailable("x11 not available")
    unavailable = toolbox.call("x11_diagnose", {"code": "AAAA1111"})
    assert unavailable.is_error is True
    assert unavailable.structured["error"]["code"] == "X11_UNAVAILABLE"


def test_x11_action_tools_forward_arguments() -> None:
    toolbox, backend = make_toolbox()

    closed = toolbox.call(
        "x11_close_window",
        {"code": "AAAA1111", "window_id": 11, "expect_fingerprint": "fp1"},
    )
    keyed = toolbox.call(
        "x11_key",
        {"code": "AAAA1111", "window_id": 11, "key": "Escape", "expect_fingerprint": "fp1"},
    )
    clicked = toolbox.call(
        "x11_click",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "button": "left",
            "expect_fingerprint": "fp1",
            "timeout": 3.0,
        },
    )

    assert closed.structured["status"] == "requested"
    assert keyed.structured["delivered"] is True
    assert clicked.structured["delivered"] is True
    assert closed.structured["observed_change"] is False
    assert closed.structured["verification"] == "unchanged"
    assert keyed.structured["verification"] == "unchanged"
    assert clicked.structured["verification"] == "unchanged"
    x11 = backend.clients[0].x11_sessions[-1]
    actions = [(name, kwargs) for name, kwargs in x11.calls if name != "diagnose"]
    assert [name for name, _ in actions] == ["close_window", "key", "click"]
    assert actions[2][1]["x"] == 120
    assert actions[2][1]["timeout"] == 3.0
    missing = toolbox.call("x11_click", {"code": "AAAA1111", "window_id": 11, "x": 1, "y": 2})
    assert missing.is_error is True
    assert missing.structured["error"]["code"] == "INVALID_ARGUMENT"


def test_x11_gesture_tools_forward_arguments() -> None:
    toolbox, backend = make_toolbox()

    active = toolbox.call(
        "x11_key_active",
        {
            "code": "AAAA1111",
            "key": "Tab",
            "modifiers": ["shift"],
            "timeout": 2.0,
        },
    )
    text = toolbox.call(
        "x11_type_text",
        {
            "code": "AAAA1111",
            "text": "abc\n",
            "interval": 0.0,
            "timeout": 2.0,
        },
    )
    clicked = toolbox.call(
        "x11_click",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "button": "left",
            "clicks": 2,
            "interval": 0.2,
            "modifiers": ["ctrl"],
            "expect_fingerprint": "fp1",
            "timeout": 2.0,
        },
    )
    scrolled = toolbox.call(
        "x11_scroll",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "direction": "up",
            "amount": 2,
            "expect_fingerprint": "fp1",
            "timeout": 2.0,
        },
    )
    dragged = toolbox.call(
        "x11_drag",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "start": [120, 240],
            "end": [140, 260],
            "button": "right",
            "steps": 4,
            "duration": 0.1,
            "expect_fingerprint": "fp1",
            "timeout": 2.0,
        },
    )
    hovered = toolbox.call(
        "x11_hover",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "duration": 0.05,
            "expect_fingerprint": "fp1",
            "timeout": 2.0,
        },
    )
    activated = toolbox.call(
        "x11_activate_window",
        {"code": "AAAA1111", "window_id": 11, "timeout": 2.0},
    )

    for reply in (active, text, clicked, scrolled, dragged, hovered, activated):
        assert reply.is_error is False
        assert reply.structured["delivered"] is True
        assert reply.structured["verification"] == "unchanged"

    x11 = backend.clients[0].x11_sessions[-1]
    actions = [(name, kwargs) for name, kwargs in x11.calls if name != "diagnose"]
    assert [name for name, _ in actions] == [
        "key_active",
        "type_text",
        "click",
        "scroll",
        "drag",
        "hover",
        "activate_window",
    ]
    assert actions[0][1] == {
        "key": "Tab",
        "modifiers": ["shift"],
        "timeout": 2.0,
    }
    assert actions[1][1] == {"text": "abc\n", "interval": 0.0, "timeout": 2.0}
    assert actions[2][1]["clicks"] == 2
    assert actions[2][1]["interval"] == 0.2
    assert actions[2][1]["modifiers"] == ["ctrl"]
    assert actions[3][1]["direction"] == "up"
    assert actions[3][1]["amount"] == 2
    assert actions[4][1]["start"] == (120, 240)
    assert actions[4][1]["end"] == (140, 260)
    assert actions[4][1]["button"] == "right"
    assert actions[4][1]["steps"] == 4
    assert actions[4][1]["duration"] == 0.1
    assert actions[5][1]["duration"] == 0.05
    assert actions[6][1] == {"window_id": 11, "timeout": 2.0}


def test_x11_wait_tools_return_structured_results_and_timeouts() -> None:
    toolbox, backend = make_toolbox()

    found = toolbox.call(
        "x11_wait_window",
        {
            "code": "AAAA1111",
            "title": "Warning",
            "wm_class": "virtuoso",
            "timeout": 2.0,
            "interval": 0.1,
        },
    )
    assert found.is_error is False
    assert found.structured["status"] == "ok"
    assert found.structured["window"]["window_id"] == 11

    modal = toolbox.call(
        "x11_wait_modal",
        {"code": "AAAA1111", "timeout": 2.0},
    )
    assert modal.is_error is False
    assert modal.structured["status"] == "ok"
    assert modal.structured["window"]["window_id"] == 11

    closed = toolbox.call(
        "x11_wait_window_closed",
        {"code": "AAAA1111", "window_id": 11, "timeout": 2.0, "interval": 0.1},
    )
    assert closed.is_error is False
    assert closed.structured["status"] == "closed"
    assert closed.structured["closed"] is True
    assert closed.structured["window_id"] == 11

    backend.wait_window_result = None
    timed_out = toolbox.call(
        "x11_wait_window",
        {"code": "AAAA1111", "title": "Missing", "timeout": 2.0},
    )
    assert timed_out.structured["status"] == "timeout"
    assert timed_out.structured["window"] is None

    backend.wait_window_closed_result = False
    still_open = toolbox.call(
        "x11_wait_window_closed",
        {"code": "AAAA1111", "title": "Warning", "timeout": 2.0},
    )
    assert still_open.structured["status"] == "timeout"
    assert still_open.structured["closed"] is False
    assert still_open.structured["title"] == "Warning"

    x11 = backend.clients[0].x11_sessions[-1]
    wait_calls = [
        (name, kwargs)
        for name, kwargs in x11.calls
        if name in {"wait_window", "wait_modal", "wait_window_closed"}
    ]
    assert wait_calls[0][0] == "wait_window"
    assert wait_calls[0][1]["title"] == "Warning"
    assert wait_calls[0][1]["wm_class"] == "virtuoso"
    assert wait_calls[0][1]["interval"] == 0.1
    assert wait_calls[1] == ("wait_modal", {"timeout": 2.0})
    assert wait_calls[2][1]["target"] == 11
    assert wait_calls[4][1]["title"] == "Warning"


def test_x11_wait_tool_validation() -> None:
    toolbox, _ = make_toolbox()

    no_filter = toolbox.call("x11_wait_window", {"code": "AAAA1111"})
    assert no_filter.is_error is True
    assert no_filter.structured["error"]["code"] == "INVALID_ARGUMENT"

    mixed = toolbox.call(
        "x11_wait_window_closed",
        {"code": "AAAA1111", "window_id": 11, "title": "Warning"},
    )
    assert mixed.is_error is True
    assert mixed.structured["error"]["code"] == "INVALID_ARGUMENT"

    missing = toolbox.call("x11_wait_window_closed", {"code": "AAAA1111"})
    assert missing.is_error is True
    assert missing.structured["error"]["code"] == "INVALID_ARGUMENT"

    bad_clicks = toolbox.call(
        "x11_click",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "clicks": 11,
            "expect_fingerprint": "fp1",
        },
    )
    assert bad_clicks.is_error is True
    assert bad_clicks.structured["error"]["code"] == "INVALID_ARGUMENT"

    bad_start = toolbox.call(
        "x11_drag",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "start": [120],
            "end": [140, 260],
            "expect_fingerprint": "fp1",
        },
    )
    assert bad_start.is_error is True
    assert bad_start.structured["error"]["code"] == "INVALID_ARGUMENT"


def test_x11_action_observation_reports_observed_and_target_gone() -> None:
    toolbox, backend = make_toolbox()
    baseline = backend.diagnosis
    target = baseline.windows[0]
    changed = replace(
        baseline,
        windows=(replace(target, title="Changed", fingerprint="fp2"),),
    )
    backend.diagnose_sequence = [baseline, changed]
    observed = toolbox.call(
        "x11_close_window",
        {"code": "AAAA1111", "window_id": 11, "expect_fingerprint": "fp1"},
    )
    assert observed.is_error is False
    assert observed.structured["delivered"] is True
    assert observed.structured["observed_change"] is True
    assert observed.structured["verification"] == "observed"
    observation = observed.structured["observation"]
    assert observation["window_seconds"] == 0.5
    assert observation["checks"] == 1
    assert observation["before"]["fingerprint"] == "fp1"
    assert observation["after"]["fingerprint"] == "fp2"
    assert {"fingerprint", "title"} <= set(observation["changed_fields"])

    gone = replace(baseline, windows=(), active_window_id=None, focused_window_id=None)
    backend.diagnose_sequence = [baseline, gone]
    closed = toolbox.call(
        "x11_key",
        {"code": "AAAA1111", "window_id": 11, "key": "Escape", "expect_fingerprint": "fp1"},
    )
    assert closed.structured["observed_change"] is True
    assert closed.structured["verification"] == "target_gone"
    assert closed.structured["observation"]["after"]["target_exists"] is False


def test_x11_action_observation_reports_new_window() -> None:
    toolbox, backend = make_toolbox()
    baseline = backend.diagnosis
    extra = replace(
        baseline.windows[0],
        window_id=21,
        frame_window_id=22,
        title="Second dialog",
        fingerprint="fp-new",
    )
    opened = replace(baseline, windows=baseline.windows + (extra,))
    backend.diagnose_sequence = [baseline, opened]
    reply = toolbox.call(
        "x11_click",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "expect_fingerprint": "fp1",
        },
    )
    assert reply.structured["observed_change"] is True
    assert reply.structured["verification"] == "observed"
    observation = reply.structured["observation"]
    assert observation["new_window_ids"] == [21]
    assert "new_window" in observation["changed_fields"]


def test_x11_action_observation_reports_focus_change_without_fingerprint_change() -> None:
    toolbox, backend = make_toolbox()
    baseline = backend.diagnosis
    unfocused = replace(
        baseline,
        windows=(replace(baseline.windows[0], active=False, focused=False),),
        active_window_id=None,
        focused_window_id=None,
    )
    backend.diagnose_sequence = [baseline, unfocused]
    reply = toolbox.call(
        "x11_key",
        {"code": "AAAA1111", "window_id": 11, "key": "Escape", "expect_fingerprint": "fp1"},
    )
    assert reply.structured["observed_change"] is True
    assert reply.structured["verification"] == "observed"
    observation = reply.structured["observation"]
    assert observation["before"]["fingerprint"] == observation["after"]["fingerprint"]
    assert {"active", "focused", "active_window_id", "focused_window_id"} <= set(
        observation["changed_fields"]
    )


def test_x11_action_observation_treats_non_viewable_target_as_gone() -> None:
    toolbox, backend = make_toolbox()
    baseline = backend.diagnosis
    hidden = replace(
        baseline,
        windows=(replace(baseline.windows[0], viewable=False),),
    )
    backend.diagnose_sequence = [baseline, hidden]
    reply = toolbox.call(
        "x11_close_window",
        {"code": "AAAA1111", "window_id": 11, "expect_fingerprint": "fp1"},
    )
    assert reply.structured["observed_change"] is True
    assert reply.structured["verification"] == "target_gone"
    assert reply.structured["observation"]["after"]["target_viewable"] is False


def test_x11_action_observation_unexpected_error_stays_unverified() -> None:
    toolbox, backend = make_toolbox()
    backend.diagnose_sequence = [backend.diagnosis, object()]
    reply = toolbox.call(
        "x11_key",
        {"code": "AAAA1111", "window_id": 11, "key": "Escape", "expect_fingerprint": "fp1"},
    )
    assert reply.is_error is False
    assert reply.structured["delivered"] is True
    assert reply.structured["observed_change"] is None
    assert reply.structured["verification"] == "unverified"
    assert "AttributeError" in reply.structured["observation"]["error"]


def test_x11_action_observation_unchanged_does_not_retry_action() -> None:
    toolbox, backend = make_toolbox()
    backend.diagnose_sequence = [backend.diagnosis]
    reply = toolbox.call(
        "x11_click",
        {
            "code": "AAAA1111",
            "window_id": 11,
            "x": 120,
            "y": 240,
            "expect_fingerprint": "fp1",
        },
    )
    assert reply.structured["observed_change"] is False
    assert reply.structured["verification"] == "unchanged"
    assert reply.structured["observation"]["checks"] == 4
    x11 = backend.clients[0].x11_sessions[-1]
    assert [name for name, _ in x11.calls if name == "click"] == ["click"]
    assert [name for name, _ in x11.calls if name == "diagnose"] == ["diagnose"] * 5


def test_x11_action_observation_failure_is_unverified_without_retry() -> None:
    toolbox, backend = make_toolbox()
    backend.diagnose_sequence = [backend.diagnosis, X11Timeout("observation timed out")]
    reply = toolbox.call(
        "x11_key",
        {"code": "AAAA1111", "window_id": 11, "key": "Escape", "expect_fingerprint": "fp1"},
    )
    assert reply.is_error is False
    assert reply.structured["delivered"] is True
    assert reply.structured["observed_change"] is None
    assert reply.structured["verification"] == "unverified"
    observation = reply.structured["observation"]
    assert observation["checks"] == 1
    assert "X11Timeout" in observation["error"]
    x11 = backend.clients[0].x11_sessions[-1]
    assert [name for name, _ in x11.calls if name == "key"] == ["key"]


def test_x11_action_observation_unavailable_diagnosis_is_unverified() -> None:
    toolbox, backend = make_toolbox()
    unavailable = replace(
        backend.diagnosis,
        x11_state="unavailable",
        x11_error="display connection closed",
        windows=(),
        active_window_id=None,
        focused_window_id=None,
    )
    backend.diagnose_sequence = [backend.diagnosis, unavailable]
    reply = toolbox.call(
        "x11_close_window",
        {"code": "AAAA1111", "window_id": 11, "expect_fingerprint": "fp1"},
    )
    assert reply.is_error is False
    assert reply.structured["delivered"] is True
    assert reply.structured["observed_change"] is None
    assert reply.structured["verification"] == "unverified"
    observation = reply.structured["observation"]
    assert "unavailable" in observation["error"]
    assert observation["after"] is None


def test_x11_action_observation_baseline_failure_keeps_action() -> None:
    toolbox, backend = make_toolbox()
    backend.diagnose_sequence = [X11Timeout("baseline timed out")]
    reply = toolbox.call(
        "x11_close_window",
        {"code": "AAAA1111", "window_id": 11, "expect_fingerprint": "fp1"},
    )
    assert reply.is_error is False
    assert reply.structured["delivered"] is True
    assert reply.structured["observed_change"] is None
    assert reply.structured["verification"] == "unverified"
    observation = reply.structured["observation"]
    assert observation["before"] is None
    assert observation["after"]["target_exists"] is True
    assert "X11Timeout" in observation["baseline_error"]
    x11 = backend.clients[0].x11_sessions[-1]
    assert [name for name, _ in x11.calls if name == "close_window"] == ["close_window"]


def test_rate_limit_reports_cooldown_without_retrying() -> None:
    now = [100.0]
    toolbox, _ = make_toolbox(rate_limits={"skill_exec": 1}, clock=lambda: now[0])
    first = toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "1"})
    second = toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "1"})

    assert first.is_error is False
    assert second.is_error is True
    assert second.structured["status"] == "rate_limited"
    assert second.structured["error"]["code"] == "RATE_LIMITED"
    assert second.structured["error"]["details"]["retry_after_ms"] > 0
    now[0] += 61.0
    assert toolbox.call("skill_exec", {"code": "AAAA1111", "skill_code": "1"}).is_error is False
