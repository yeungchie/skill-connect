"""A tiny CIW stand-in for Agent tests.

It speaks the Agent <-> CIW line protocol and evaluates a deliberately small
arithmetic subset; it is not a SKILL interpreter.
"""

from __future__ import annotations

import ast
import contextlib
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
        self.live_lists = False
        self._list_objects: dict[str, list[Any]] = {}
        self._iter_objects: dict[str, list[Any]] = {}
        self._next_iter = 0
        self.args: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, dict[str, Any]] = {}
        self.xfers: dict[str, dict[str, Any]] = {}
        self.help_docs: dict[str, str] = {}
        self.help_requests: list[dict[str, Any]] = []
        self.describe_docs: dict[str, str] = {}
        self.describe_requests: list[dict[str, Any]] = []
        self.arglists: dict[str, list[Any]] = {}
        self.arglist_requests: list[dict[str, Any]] = []
        self.form_requests: list[dict[str, Any]] = []
        self.official_functions: list[str] = []
        self.exec_deadlines: list[str] = []
        self.op_deadlines: list[str] = []
        self.slow_delay = 0.4
        self.chunk_delay = 0.0
        self.ignore_exit = False
        self.exit_delay = 0.0
        self.auto_page_size = 256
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
                deadline, _, payload = tail.partition(" ")
                self.exec_deadlines.append(deadline)
                self._exec(request_id, json.loads(payload))
            elif kind == "OP":
                request_id, _, tail = rest.partition(" ")
                deadline, _, payload = tail.partition(" ")
                self.op_deadlines.append(deadline)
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
            elif kind == "EXIT_PREPARE":
                if not self.ignore_exit:
                    self._send(f"EXIT_READY {rest.strip()}")
            elif kind == "EXIT_GO" and self._handle_exit():
                break

    def _handle_exit(self) -> bool:
        if self.ignore_exit:
            return False
        if self.exit_delay:
            time.sleep(self.exit_delay)
        self._stop.set()
        # 模拟 CIW 进程退出：关闭两端管道，让 Agent 看到 EOF。
        with contextlib.suppress(OSError):
            self.stdout.close()
        with contextlib.suppress(OSError):
            self.stdin.close()
        return True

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
            value = _evaluate(code, self)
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
        if op == "official_functions":
            body = {
                "status": "ok",
                "value": to_wire(self.official_functions),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body, separators=(',', ':'))}")
            return
        if op == "function_help":
            self.help_requests.append(payload)
            name = str(payload.get("name", ""))
            namespace = str(payload.get("namespace") or "")
            key = f"{namespace}::{name}" if namespace and namespace != "IL" else name
            body = {
                "status": "ok",
                "value": to_wire(self.help_docs.get(key, "")),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "function_describe":
            self.describe_requests.append(payload)
            name = str(payload.get("name", ""))
            namespace = str(payload.get("namespace") or "")
            key = f"{namespace}::{name}" if namespace and namespace != "IL" else name
            body = {
                "status": "ok",
                "value": to_wire(self.describe_docs.get(key, "")),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "function_arglist":
            self.arglist_requests.append(payload)
            name = str(payload.get("name", ""))
            namespace = str(payload.get("namespace") or "")
            key = f"{namespace}::{name}" if namespace and namespace != "IL" else name
            body = {
                "status": "ok",
                "value": to_wire(self.arglists.get(key, [])),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "call_form":
            self.form_requests.append(payload)
            body = {
                "status": "ok",
                "value": to_wire(payload.get("form", "")),
            }
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "namespace_get":
            body = {
                "status": "ok",
                "value": to_wire(payload.get("name") in {"IL", "ycGeom"}),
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
            body = {"status": "ok", "value": self._wire_variable(self.variables[name])}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "list_len":
            value = self._list_objects[str(payload.get("ref", ""))]
            body = {"status": "ok", "value": len(value)}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "list_get":
            value = self._list_objects[str(payload.get("ref", ""))]
            index = int((payload.get("args") or [0])[0])
            item = value[index]
            wire = self._list_ref(item) if self.live_lists else to_wire(item)
            body = {"status": "ok", "value": wire}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "list_slice":
            value = self._list_objects[str(payload.get("ref", ""))]
            start, stop, step = (payload.get("args") or [None, None, 1])[:3]
            items = value[slice(start, stop, step)]
            wire = [self._list_ref(item) for item in items] if self.live_lists else to_wire(items)
            body = {"status": "ok", "value": wire}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "list_deep_copy":
            value = self._list_objects[str(payload.get("ref", ""))]
            body = {"status": "ok", "value": self._list_ref(value, deep=True)}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "list_iter_begin":
            ref = str(payload.get("ref", ""))
            self._next_iter += 1
            iter_id = f"i{self._next_iter}"
            self._iter_objects[iter_id] = [ref, 0]
            body = {"status": "ok", "value": to_wire(iter_id)}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op in ("list_iter_next", "list_iter_next_deep"):
            iter_id = str(payload.get("ref", ""))
            entry = self._iter_objects[iter_id]
            value = self._list_objects[str(entry[0])]
            position = int(entry[1])
            limit = int((payload.get("args") or [256])[0])
            page = value[position : position + limit]
            entry[1] = position + len(page)
            more = 1 if entry[1] < len(value) else 0
            if op == "list_iter_next_deep":
                wire = [self._list_ref(page, deep=True), more]
            elif self.live_lists:
                wire = [[self._list_ref(item) for item in page], more]
            else:
                wire = to_wire([page, more])
            body = {"status": "ok", "value": wire}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op in ("list_iter_next_page", "list_iter_next_page_deep"):
            iter_id = str(payload.get("ref", ""))
            entry = self._iter_objects[iter_id]
            value = self._list_objects[str(entry[0])]
            position = int(entry[1])
            limit = int((payload.get("args") or [64])[0])
            count = min(limit, self.auto_page_size)
            page = value[position : position + count]
            entry[1] = position + len(page)
            more = 1 if position + len(page) < len(value) else 0
            if op == "list_iter_next_page_deep":
                wire = [self._list_ref(page, deep=True), more]
            elif self.live_lists:
                wire = [[self._list_ref(item) for item in page], more]
            else:
                wire = to_wire([page, more])
            body = {"status": "ok", "value": wire}
            self._send(f"RES_DATA {request_id} {json.dumps(body)}")
            return
        if op == "call_func":
            name = payload.get("name")
            if name == "slow":
                time.sleep(self.slow_delay)
                body = {"status": "ok", "value": to_wire(1)}
                self._send(f"RES_DATA {request_id} {json.dumps(body)}")
                return
            if name == "list":
                value = [_resolve(item, self) for item in payload.get("args") or []]
                body = {"status": "ok", "value": to_wire(value)}
                self._send(f"RES_DATA {request_id} {json.dumps(body)}")
                return
        body = {
            "status": "error",
            "error": {"code": "SKILL_EVAL_ERROR", "message": f"unsupported OP {op}"},
        }
        self._send(f"ERR {request_id} {json.dumps(body)}")

    def _wire_variable(self, value: Any) -> Any:
        # 打开 live_lists 后按远端 SKILL 的行为返回 $ref，
        # 让客户端把变量值绑定成 SkillList 而不是内联快照。
        if self.live_lists and isinstance(value, list):
            return self._list_ref(value)
        return to_wire(value)

    def _list_ref(self, value: Any, *, deep: bool = False) -> Any:
        if isinstance(value, list):
            if deep:
                return [self._list_ref(item, deep=True) for item in value]
            if self.live_lists:
                ref = next(
                    (name for name, item in self._list_objects.items() if item is value),
                    None,
                )
                if ref is None:
                    ref = f"r{len(self._list_objects) + 1}"
                    self._list_objects[ref] = value
                return {
                    "$ref": ref,
                    "kind": "list",
                    "type": "list",
                    "repr": "",
                    "repr_live": True,
                }
        return to_wire(value)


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
    loc = value.get("$loc")
    if isinstance(loc, dict) and loc.get("kind") == "variable":
        name = str(loc.get("name"))
        if name not in ciw.variables:
            raise KeyError(name)
        return ciw.variables[name]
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
        ref = str(value["$ref"])
        if ref in ciw._list_objects:
            return ciw._list_objects[ref]
        return WireRef(ref)
    return {key: _resolve(item, ciw) for key, item in value.items()}


def _evaluate(code: str, ciw: FakeCiw | None = None) -> Any:
    text = _unwrap(code)
    if ciw is not None and text.startswith("eq(") and text.endswith(")"):
        names = text[3:-1].split()
        if len(names) == 2 and all(name.isidentifier() for name in names):
            left, right = names
            if left in ciw.variables and right in ciw.variables:
                return ciw.variables[left] is ciw.variables[right]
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
