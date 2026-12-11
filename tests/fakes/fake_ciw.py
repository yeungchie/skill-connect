"""A tiny CIW stand-in for Agent tests.

It speaks the Agent <-> CIW line protocol and evaluates a deliberately small
arithmetic subset; it is not a SKILL interpreter.
"""

import ast
import json
import threading
import time
from typing import Any, BinaryIO

from skill_connect.convert import to_wire
from skill_connect.values import Symbol, WireRef


class FakeCiw:
    def __init__(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.hello: dict[str, Any] | None = None
        self.lines: list[str] = []
        self.variables: dict[str, Any] = {}
        self.args: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, dict[str, Any]] = {}
        self.xfers: dict[str, dict[str, Any]] = {}
        self.slow_delay = 0.4
        self.chunk_delay = 0.0
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _send(self, line: str) -> None:
        self.stdout.write((line + "\n").encode("utf-8"))
        self.stdout.flush()

    def _run(self) -> None:
        for raw in self.stdin:
            if self._stop.is_set():
                break
            line = raw.decode("utf-8").rstrip("\r\n")
            if not line:
                continue
            self.lines.append(line)
            kind, _, rest = line.partition(" ")
            if kind == "HELLO":
                self.hello = json.loads(rest)
            elif kind == "EXEC":
                request_id, _, tail = rest.partition(" ")
                _, _, payload = tail.partition(" ")
                self._exec(request_id, json.loads(payload))
            elif kind == "OP":
                request_id, _, tail = rest.partition(" ")
                _, _, payload = tail.partition(" ")
                self._op(request_id, json.loads(payload))
            elif kind == "ARG_BEGIN":
                arg_id, _, tail = rest.partition(" ")
                arg_kind, _, tail = tail.partition(" ")
                self.args[arg_id] = {
                    "kind": arg_kind,
                    "next": 0,
                    "items": [],
                    "text": "",
                    "entries": [],
                    "done": False,
                }
            elif kind == "ARG_CHUNK":
                arg_id, _, tail = rest.partition(" ")
                seq, _, tail = tail.partition(" ")
                _, _, payload = tail.partition(" ")
                self._arg_chunk(arg_id, int(seq), json.loads(payload))
            elif kind == "ARG_END":
                arg_id = rest.partition(" ")[0]
                entry = self.args[arg_id]
                entry["done"] = True
                self._send(f"ARG_ACK {arg_id} -1")
            elif kind == "RELEASE":
                pass
            elif kind == "XFER_NEXT":
                xfer_id, _, _session = rest.partition(" ")
                self._xfer_next(xfer_id)
            elif kind == "PING":
                self._send(f"PONG {rest.strip()}")

    def _exec(self, request_id: str, payload: dict[str, Any]) -> None:
        code = str(payload.get("code", ""))
        raw = _unwrap(code)
        if raw == "hang":
            self.pending[request_id] = payload
            return
        if raw == "slow":
            time.sleep(self.slow_delay)
            value: Any = 1
            body = {"status": "ok", "value": to_wire(value), "exec_ms": 1}
            self._send(f"RES_DATA {request_id} {json.dumps(body, separators=(',', ':'))}")
            return
        if raw == "chunked":
            xfer_id = "x_chunked"
            self.xfers[xfer_id] = {
                "request_id": request_id,
                "chunks": [
                    {"seq": 0, "items": [1, 2]},
                    {"seq": 1, "items": [3, 4]},
                ],
                "next": 0,
            }
            self._send(f"XFER_BEGIN {request_id} {xfer_id} list 4")
            return
        try:
            value = _evaluate(code)
        except Exception as exc:  # noqa: BLE001 - fake boundary
            body = {
                "status": "error",
                "error": {
                    "code": "SKILL_EVAL_ERROR",
                    "message": str(exc),
                    "repr": f"*Error* {exc}",
                },
            }
            self._send(f"ERR {request_id} {json.dumps(body, separators=(',', ':'))}")
            return
        body = {"status": "ok", "value": to_wire(value), "exec_ms": 1}
        self._send(f"RES_DATA {request_id} {json.dumps(body, separators=(',', ':'))}")

    def respond_late(self, request_id: str, value: Any) -> None:
        body = {"status": "ok", "value": to_wire(value), "exec_ms": 1}
        self._send(f"RES_DATA {request_id} {json.dumps(body, separators=(',', ':'))}")

    def _xfer_next(self, xfer_id: str) -> None:
        entry = self.xfers[xfer_id]
        index = int(entry["next"])
        chunks = entry["chunks"]
        if self.chunk_delay:
            time.sleep(self.chunk_delay)
        if index < len(chunks):
            payload = json.dumps(chunks[index], separators=(",", ":"))
            self._send(f"XFER_DATA {xfer_id} {index} {payload}")
            entry["next"] = index + 1
            return
        self._send(f"XFER_END {xfer_id}")

    def _arg_chunk(self, arg_id: str, seq: int, payload: dict[str, Any]) -> None:
        entry = self.args[arg_id]
        if entry["kind"] == "list":
            entry["items"].extend(_resolve(item, self) for item in payload.get("items", []))
        elif entry["kind"] == "string":
            entry["text"] += str(payload.get("text", ""))
        else:
            for key, value in payload.get("entries", []):
                entry["entries"].append((_resolve(key, self), _resolve(value, self)))
        entry["next"] = seq + 1
        self._send(f"ARG_ACK {arg_id} {seq}")

    def _op(self, request_id: str, payload: dict[str, Any]) -> None:
        op = payload.get("op")
        if op == "namespace_get":
            body = {
                "status": "ok",
                "value": to_wire(payload.get("name") == "ycGeom"),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "set_var":
            self.variables[str(payload.get("name"))] = _resolve(payload.get("value"), self)
            self._send(
                "RES_DATA "
                + request_id
                + " "
                + json.dumps({"status": "ok", "value": to_wire(True)})
            )
            return
        if op == "get_var":
            name = str(payload.get("name"))
            if name not in self.variables:
                body = {
                    "status": "error",
                    "error": {"code": "UNBOUND_VARIABLE", "message": "variable is not bound"},
                }
                self._send(f"ERR {request_id} {json.dumps(body)}")
                return
            body = {"status": "ok", "value": to_wire(self.variables[name])}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "call_func" and payload.get("name") == "list":
            value = [_resolve(item, self) for item in payload.get("args") or []]
            body = {"status": "ok", "value": to_wire(value)}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        body = {
            "status": "error",
            "error": {"code": "SKILL_EVAL_ERROR", "message": f"unsupported OP {op}"},
        }
        self._send(f"ERR {request_id} {json.dumps(body)}")


def _unwrap(code: str) -> str:
    code = code.strip()
    if code.startswith("progn(") and code.endswith(")"):
        return code[len("progn(") : -1].strip()
    return code


def _resolve(value: Any, ciw: FakeCiw) -> Any:
    if isinstance(value, list):
        return [_resolve(item, ciw) for item in value]
    if not isinstance(value, dict):
        return value
    tag = value.get("$t")
    if tag == "t":
        return True
    if tag == "sym":
        return Symbol(str(value.get("v", "")))
    if tag == "table":
        return {_resolve(key, ciw): _resolve(item, ciw) for key, item in value.get("v", [])}
    arg_id = value.get("$arg")
    if arg_id is not None:
        entry = ciw.args[str(arg_id)]
        if entry["kind"] == "list":
            return list(entry["items"])
        if entry["kind"] == "string":
            return entry["text"]
        return dict(entry["entries"])
    if "$ref" in value:
        return WireRef(str(value["$ref"]))
    return {key: _resolve(item, ciw) for key, item in value.items()}


def _evaluate(code: str) -> Any:
    text = _unwrap(code)
    if text == "sym":
        return Symbol("a")
    if text == "nil":
        return []
    if text == "true":
        return True
    if text == "boom":
        raise ValueError("boom")
    tree = ast.parse(text, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(
            node,
            (
                ast.Expression,
                ast.BinOp,
                ast.UnaryOp,
                ast.Constant,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.USub,
                ast.UAdd,
            ),
        ):
            raise ValueError(f"unsupported expression: {text}")
    return eval(compile(tree, "<fake-ciw>", "eval"), {"__builtins__": {}}, {})
