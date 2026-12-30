from __future__ import annotations

import io
import json
import subprocess
import sys
import threading

from skill_connect.mcp.convert import PreviewLimits
from skill_connect.mcp.server import (
    INSTRUCTIONS,
    PROTOCOL_VERSION,
    SERVER_INFO,
    SUPPORTED_VERSIONS,
    McpServer,
)
from skill_connect.mcp.tools import ToolReply, tool_definitions


class StubToolbox:
    def __init__(self) -> None:
        self.limits = PreviewLimits()
        self.definitions = [
            {
                "name": "echo",
                "title": "echo",
                "description": "Echo arguments.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
            {
                "name": "wait",
                "title": "wait",
                "description": "Wait for release.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
            {
                "name": "release",
                "title": "release",
                "description": "Release wait.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
        ]
        self.tool_names = tuple(item["name"] for item in self.definitions)
        self.release = threading.Event()
        self.fail_next = False

    def call(self, name: str, arguments=None) -> ToolReply:
        if name == "echo":
            if self.fail_next:
                return ToolReply(
                    structured={"ok": False, "status": "error", "error": {"code": "BOOM"}},
                    is_error=True,
                )
            return ToolReply(structured={"ok": True, "echo": arguments or {}})
        if name == "wait":
            released = self.release.wait(3.0)
            return ToolReply(structured={"ok": True, "released": released})
        if name == "release":
            self.release.set()
            return ToolReply(structured={"ok": True})
        raise KeyError(name)


def _run(lines: list[str]) -> list[dict]:
    toolbox = StubToolbox()
    output = io.BytesIO()
    server = McpServer(toolbox, stdin=io.BytesIO(("\n".join(lines) + "\n").encode()), stdout=output)
    assert server.serve() == 0
    return [json.loads(line) for line in output.getvalue().decode("utf-8").splitlines()]


def _request(rid, method: str, params=None) -> str:
    message = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message)


def _meta_request(rid, method: str, params=None, version: str = PROTOCOL_VERSION) -> str:
    params = dict(params or {})
    params["_meta"] = {"io.modelcontextprotocol/protocolVersion": version}
    return _request(rid, method, params)


def test_discover_and_modern_tools_list() -> None:
    output = _run(
        [
            _meta_request(1, "server/discover"),
            _meta_request(2, "tools/list"),
        ]
    )
    responses = {item["id"]: item for item in output}
    discover = responses[1]["result"]
    assert discover["supportedVersions"] == list(SUPPORTED_VERSIONS)
    assert discover["capabilities"]["tools"]["listChanged"] is False
    assert discover["resultType"] == "complete"
    assert discover["_meta"]["io.modelcontextprotocol/serverInfo"] == SERVER_INFO
    assert discover["instructions"] == INSTRUCTIONS
    assert "x11_diagnose" in INSTRUCTIONS
    assert "query_request" in INSTRUCTIONS
    assert "JOB_LIMIT" in INSTRUCTIONS

    tools = responses[2]["result"]["tools"]
    assert isinstance(tools, list)


def test_legacy_initialize_and_request_shape() -> None:
    initialize = _request(
        1,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    )
    output = _run([initialize, _request(2, "tools/list")])
    responses = {item["id"]: item for item in output}
    init = responses[1]["result"]
    assert init["protocolVersion"] == "2025-11-25"
    assert init["serverInfo"] == SERVER_INFO
    assert init["instructions"] == INSTRUCTIONS
    assert "resultType" not in init
    assert "ttlMs" not in init
    assert "cacheScope" not in init
    listed = responses[2]["result"]
    assert "tools" in listed
    assert "resultType" not in listed


def test_unsupported_protocol_version_is_rejected() -> None:
    output = _run([_meta_request(1, "ping", version="1999-01-01")])
    error = output[0]["error"]
    assert error["code"] == -32022
    assert "2026-07-28" in error["data"]["supported"]
    assert error["data"]["requested"] == "1999-01-01"


def test_tools_call_success_error_and_unknown_tool() -> None:
    output = _run(
        [
            _meta_request(1, "tools/call", {"name": "echo", "arguments": {"value": "hi"}}),
            _meta_request(2, "tools/call", {"name": "nope", "arguments": {}}),
        ]
    )
    responses = {item["id"]: item for item in output}
    result = responses[1]["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {"ok": True, "echo": {"value": "hi"}}
    assert result["content"][0]["type"] == "text"
    assert json.loads(result["content"][0]["text"]) == {
        "ok": True,
        "echo": {"value": "hi"},
    }
    assert result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == SERVER_INFO
    assert responses[2]["error"]["code"] == -32602
    assert "unknown tool" in responses[2]["error"]["message"]


def test_tool_is_error_preserved() -> None:
    toolbox = StubToolbox()
    toolbox.fail_next = True
    output = io.BytesIO()
    server = McpServer(
        toolbox,
        stdin=io.BytesIO(
            (_meta_request(1, "tools/call", {"name": "echo", "arguments": {}}) + "\n").encode()
        ),
        stdout=output,
    )
    server.serve()
    result = json.loads(output.getvalue().decode("utf-8"))["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "BOOM"


def test_notifications_get_no_reply_and_ping_works() -> None:
    output = _run(
        [
            _meta_request(1, "notifications/initialized"),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
            ),
            _meta_request(2, "ping"),
        ]
    )
    assert [item["id"] for item in output] == [2]
    assert output[0]["result"]["resultType"] == "complete"


def test_invalid_json_and_unknown_method() -> None:
    output = _run(["not json", _request(3, "bogus")])
    responses = {item["id"]: item for item in output}
    assert responses[None]["error"]["code"] == -32700
    assert responses[3]["error"]["code"] == -32601


def test_tools_calls_run_concurrently() -> None:
    toolbox = StubToolbox()
    output = io.BytesIO()
    lines = [
        _meta_request(1, "tools/call", {"name": "wait", "arguments": {}}),
        _meta_request(2, "tools/call", {"name": "release", "arguments": {}}),
    ]
    server = McpServer(
        toolbox,
        stdin=io.BytesIO(("\n".join(lines) + "\n").encode()),
        stdout=output,
    )
    assert server.serve() == 0
    responses = {
        item["id"]: item for item in map(json.loads, output.getvalue().decode("utf-8").splitlines())
    }
    assert responses[1]["result"]["structuredContent"] == {"ok": True, "released": True}
    assert responses[2]["result"]["structuredContent"] == {"ok": True}


def test_tool_definitions_are_serializable() -> None:
    json.dumps(tool_definitions(), allow_nan=False)


def test_module_entry_help_and_core_import_isolation() -> None:
    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, skill_connect; assert 'skill_connect.mcp' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert imported.returncode == 0, imported.stderr

    helped = subprocess.run(
        [sys.executable, "-m", "skill_connect.mcp", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert helped.returncode == 0, helped.stderr
    assert "skill-connect-mcp" in helped.stdout
    assert "--config" in helped.stdout
    assert "--profile" in helped.stdout


def test_tool_stdout_prints_do_not_corrupt_jsonrpc_stream() -> None:
    class NoisyToolbox(StubToolbox):
        def __init__(self) -> None:
            super().__init__()
            self.definitions = list(self.definitions) + [
                {
                    "name": "noisy",
                    "title": "noisy",
                    "description": "Prints to stdout then succeeds.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                    "annotations": {
                        "readOnlyHint": True,
                        "destructiveHint": False,
                        "idempotentHint": True,
                        "openWorldHint": False,
                    },
                }
            ]
            self.tool_names = tuple(item["name"] for item in self.definitions)

        def call(self, name: str, arguments=None) -> ToolReply:
            if name == "noisy":
                print("unexpected stdout noise")
                return ToolReply(structured={"ok": True})
            return super().call(name, arguments)

    output = io.BytesIO()
    server = McpServer(
        NoisyToolbox(),
        stdin=io.BytesIO(
            (_meta_request(1, "tools/call", {"name": "noisy", "arguments": {}}) + "\n").encode()
        ),
        stdout=output,
    )
    assert server.serve() == 0
    lines = output.getvalue().decode("utf-8").splitlines()
    assert len(lines) == 1
    assert "unexpected stdout noise" not in lines[0]
    assert json.loads(lines[0])["id"] == 1
