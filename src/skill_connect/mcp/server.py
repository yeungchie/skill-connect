"""Minimal MCP stdio JSON-RPC server for skill-connect.

Supports the stateless 2026-07-28 protocol (server/discover, per-request
_meta protocol version) and falls back to legacy initialize handshakes.
Only newline-delimited JSON-RPC goes to stdout; diagnostics go to stderr.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
import threading
import time
from typing import Any

from .. import __version__
from .._internal import jsoncodec
from .convert import PreviewLimits
from .runtime import McpRuntime
from .tools import DEFAULT_RATE_LIMITS, Toolbox

logger = logging.getLogger("skill_connect.mcp")

PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_VERSIONS = ("2026-07-28", "2025-11-25", "2024-11-05")
LEGACY_VERSIONS = tuple(version for version in SUPPORTED_VERSIONS if version < PROTOCOL_VERSION)
SERVER_INFO = {"name": "skill-connect", "version": __version__}
META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

INSTRUCTIONS = (
    "skill-connect controls Cadence Virtuoso through configured profiles.\n"
    "- Target selection: pass exactly one of `code` or `label` for instance tools; "
    "`profile` is optional and defaults to the configured current profile. Call "
    "`list_instances` first when you do not know the instance.\n"
    "- Discover functions: `lookup_skill` searches cached IL official function names; "
    "`describe_skill` returns one function's documentation. Prefer these before guessing names.\n"
    "- Execution: `skill_exec` runs raw SKILL in the CIW and may have irreversible side "
    "effects. Always keep `request_id` from timeout/uncertain results; never automatically "
    "replay them. The result `value` is the final SKILL return value; printf/stdout is not "
    "captured. `query_request` checks a receipt without replaying (RECEIPT_NOT_FOUND may "
    "mean pending, expired, or unknown). Use `skill_submit` plus `job_status` / `job_result` "
    "/ `job_close` for long-running work; at most 256 jobs are retained, and `skill_submit` "
    "returns `JOB_LIMIT` without starting work when all retained jobs are running.\n"
    "- Blocked CIW: `x11_diagnose` works without the Instance lock while CIW is blocked. "
    "Inspect windows, states and protocols, take `x11_screenshot` (returns an image block) "
    "when visual content is needed. `x11_wait_modal`, `x11_wait_window`, and "
    "`x11_wait_window_closed` perform bounded diagnosis polling. Choose one explicit action: "
    "`x11_close_window`, `x11_key` / `x11_key_active`, `x11_type_text`, `x11_click` "
    "(with clicks/modifiers), `x11_scroll`, `x11_drag`, `x11_hover`, or `x11_activate_window`; "
    "fingerprinted actions require `expect_fingerprint` (server `x11_actions = true` required; "
    "default false). Actions return `delivered` plus a short bounded X11 attribute observation "
    "(`observed_change` / `verification`); `unchanged` does not prove failure and the observation "
    "is not semantic success. Never auto-repeat actions; use `x11_diagnose` / `x11_screenshot` "
    "for conclusive follow-up.\n"
    "- Outputs are bounded with truncation metadata. Narrow queries or paginate when data is "
    "truncated.\n"
)


def _base_result(
    payload: dict[str, Any], *, ttl_ms: int = 0, cache_public: bool = False
) -> dict[str, Any]:
    result = dict(payload)
    result.setdefault("resultType", "complete")
    result.setdefault("ttlMs", ttl_ms)
    result.setdefault("cacheScope", "public" if cache_public else "private")
    meta = dict(result.get("_meta") or {})
    meta.setdefault(META_SERVER_INFO, dict(SERVER_INFO))
    result["_meta"] = meta
    return result


class McpServer:
    def __init__(
        self,
        toolbox: Any,
        *,
        stdin: Any | None = None,
        stdout: Any | None = None,
    ) -> None:
        self.toolbox = toolbox
        self._stdin = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
        self._stdout = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)
        self._write_lock = threading.Lock()
        self._legacy_version: str | None = None
        self._workers: set[threading.Thread] = set()
        self._workers_lock = threading.Lock()

    # ---------- wire ----------

    def _write(self, message: dict[str, Any]) -> None:
        data = jsoncodec.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        payload = (data + "\n").encode("utf-8")
        with self._write_lock:
            try:
                stream: Any = self._stdout
                try:
                    stream.write(payload)
                except TypeError:
                    stream.write(data + "\n")
                flush = getattr(stream, "flush", None)
                if callable(flush):
                    flush()
            except (BrokenPipeError, OSError):
                pass

    def _send_result(self, rid: Any, result: dict[str, Any]) -> None:
        if self._legacy_version is not None and isinstance(result, dict):
            result = dict(result)
            for key in ("resultType", "ttlMs", "cacheScope"):
                result.pop(key, None)
        self._write({"jsonrpc": "2.0", "id": rid, "result": result})

    def _send_error(self, rid: Any, code: int, message: str, data: Any = None) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._write({"jsonrpc": "2.0", "id": rid, "error": error})

    # ---------- protocol ----------

    def _request_version(self, params: dict[str, Any]) -> str:
        meta = params.get("_meta")
        if isinstance(meta, dict):
            version = meta.get(META_PROTOCOL_VERSION)
            if isinstance(version, str) and version:
                return version
        return self._legacy_version or PROTOCOL_VERSION

    def handle(self, message: Any) -> None:
        if isinstance(message, list):
            for item in message:
                self.handle(item)
            return
        if not isinstance(message, dict):
            self._send_error(None, -32600, "Invalid Request")
            return
        method = message.get("method")
        if not isinstance(method, str):
            if "id" in message:
                self._send_error(message.get("id"), -32600, "Invalid Request")
            return
        if method.startswith("notifications/"):
            return
        if "id" not in message:
            return
        rid = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._send_error(rid, -32602, "Invalid params", {"detail": "params must be an object"})
            return

        if method != "initialize":
            version = self._request_version(params)
            if version not in SUPPORTED_VERSIONS:
                self._send_error(
                    rid,
                    -32022,
                    "Unsupported protocol version",
                    {"supported": list(SUPPORTED_VERSIONS), "requested": version},
                )
                return

        if method == "server/discover":
            result = _base_result(
                {
                    "supportedVersions": list(SUPPORTED_VERSIONS),
                    "capabilities": {"tools": {"listChanged": False}},
                    "instructions": INSTRUCTIONS,
                },
                ttl_ms=300000,
                cache_public=True,
            )
            self._send_result(rid, result)
            return

        if method == "initialize":
            requested = params.get("protocolVersion")
            chosen = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
            self._legacy_version = chosen
            result = _base_result(
                {
                    "protocolVersion": chosen,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": dict(SERVER_INFO),
                    "instructions": INSTRUCTIONS,
                },
                ttl_ms=300000,
                cache_public=True,
            )
            self._send_result(rid, result)
            return

        if method == "ping":
            self._send_result(rid, _base_result({}))
            return

        if method == "tools/list":
            result = _base_result(
                {"tools": self.toolbox.definitions},
                ttl_ms=300000,
                cache_public=True,
            )
            self._send_result(rid, result)
            return

        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if not isinstance(name, str) or not name:
                self._send_error(rid, -32602, "Invalid params", {"detail": "name must be a string"})
                return
            if arguments is not None and not isinstance(arguments, dict):
                self._send_error(
                    rid, -32602, "Invalid params", {"detail": "arguments must be an object"}
                )
                return
            if name not in self.toolbox.tool_names:
                self._send_error(rid, -32602, f"unknown tool: {name}")
                return
            worker = threading.Thread(
                target=self._run_tool,
                args=(rid, name, arguments),
                name=f"skill-connect-mcp-{rid}",
                daemon=True,
            )
            with self._workers_lock:
                self._workers.add(worker)
            worker.start()
            return

        self._send_error(rid, -32601, f"Method not found: {method}")

    def _run_tool(self, rid: Any, name: str, arguments: dict[str, Any] | None) -> None:
        try:
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    reply = self.toolbox.call(name, arguments)
            except KeyError:
                self._send_error(rid, -32602, f"unknown tool: {name}")
                return
            except Exception:
                logger.exception("tool %s crashed", name)
                self._send_error(rid, -32603, "Internal error")
                return
            limits = getattr(self.toolbox, "limits", None)
            call_result = (
                reply.to_call_result(limits) if limits is not None else reply.to_call_result()
            )
            self._send_result(rid, _base_result(call_result))
        finally:
            with self._workers_lock:
                self._workers.discard(threading.current_thread())

    # ---------- loop ----------

    def _readline_text(self) -> str | None:
        line = self._stdin.readline()
        if line in (b"", ""):
            return None
        if isinstance(line, bytes):
            return line.decode("utf-8", errors="replace")
        return str(line)

    def serve(self) -> int:
        try:
            while True:
                text = self._readline_text()
                if text is None:
                    break
                text = text.strip()
                if not text:
                    continue
                try:
                    message = jsoncodec.loads(text)
                except ValueError:
                    self._send_error(None, -32700, "Parse error")
                    continue
                self.handle(message)
        except KeyboardInterrupt:
            return 0
        self._wait_workers(timeout=5.0)
        return 0

    def _wait_workers(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            with self._workers_lock:
                workers = list(self._workers)
            if not workers:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            for worker in workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                worker.join(timeout=remaining)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="skill-connect-mcp",
        description="MCP stdio adapter exposing skill-connect tools to AI clients.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to skill-connect.toml (default: SKILL_CONNECT_CONFIG or search from cwd).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Default profile name; per-call profile arguments can override it.",
    )
    parser.add_argument(
        "--no-rate-limit",
        action="store_true",
        help="Disable per-tool rate limiting.",
    )
    parser.add_argument(
        "--rate-limit",
        action="append",
        default=[],
        metavar="TOOL=N",
        help="Override a per-minute rate limit for one tool (repeatable; N=0 disables it).",
    )
    parser.add_argument(
        "--max-text-bytes",
        type=_positive_int,
        default=PreviewLimits().max_text_bytes,
        help="Maximum UTF-8 bytes of the text content block.",
    )
    parser.add_argument(
        "--max-structured-bytes",
        type=_positive_int,
        default=PreviewLimits().max_structured_bytes,
        help="Maximum UTF-8 JSON bytes of structuredContent.",
    )
    parser.add_argument(
        "--max-items",
        type=_positive_int,
        default=PreviewLimits().max_items,
        help="Maximum list/dict items before truncation.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.no_rate_limit or str(os.environ.get("SKILL_CONNECT_MCP_UNLIMITED", "")) == "1":
        rate_limits = {}
    else:
        rate_limits = dict(DEFAULT_RATE_LIMITS)
        for item in args.rate_limit:
            name, separator, value = item.partition("=")
            name = name.strip()
            value = value.strip()
            if not separator or not name or not value.isdigit():
                parser.error(f"invalid --rate-limit value {item!r}; expected TOOL=N")
            rate_limits[name] = int(value)
    limits = PreviewLimits(
        max_text_bytes=args.max_text_bytes,
        max_structured_bytes=args.max_structured_bytes,
        max_items=args.max_items,
    )
    runtime = McpRuntime(config_path=args.config, default_profile=args.profile)
    toolbox = Toolbox(runtime, limits=limits, rate_limits=rate_limits)
    server = McpServer(toolbox)
    try:
        return server.serve()
    finally:
        runtime.close()


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return number
