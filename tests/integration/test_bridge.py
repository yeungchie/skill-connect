from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fakes.fake_agent import FakeAgentServer

from skill_connect import __version__, protocol
from skill_connect.client import Client
from skill_connect.transport._pump import ReaderPump


class PipeTransport:
    def __init__(self, proc: subprocess.Popen) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self.proc = proc
        self.writer = protocol.FrameWriter(proc.stdin, lock=threading.Lock())
        self.pump = ReaderPump(proc.stdout, magic=True)
        self.pump.start()
        self.stderr: list[str] = []
        if proc.stderr is not None:
            threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.stderr.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, message: dict[str, Any]) -> None:
        self.writer.write(message)

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self.pump.recv(timeout)

    def expect(self, key: str) -> Any:
        return self.pump.expect(key)

    def release(self, key: str) -> None:
        self.pump.release(key)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.write({"type": protocol.BYE})
        try:
            self.proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
        self.pump.join()


def test_bridge_lists_and_forwards(stack, tmp_path: Path) -> None:
    agent, _ = stack
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "skill_connect.bridge",
            "--runtime-dir",
            str(agent.runtime),
            "--log-dir",
            str(tmp_path / "bridge-logs"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    transport = PipeTransport(proc)
    client = Client._for_transport(transport)
    try:
        sessions = client.sessions
        assert [item.code for item in sessions] == ["ABCD2345"]
        assert client.client_version == __version__
        assert client.bridge_version == __version__
        assert sessions[0].agent_version == __version__
        assert sessions[0].origin == "manual"
        instance = client.instance("ABCD2345")
        assert instance.agent_version == __version__
        result = instance.exec("1 + 2", timeout=5.0)
        assert result.ok, transport.stderr
        assert result.value == 3
        instance.close()
    finally:
        client.close()

    logs = list((tmp_path / "bridge-logs").rglob("bridge-*.jsonl"))
    assert logs
    events = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    names = [event["event"] for event in events]
    assert "event_bridge_start" in names
    assert "event_bridge_link_start" in names
    assert any(
        event.get("event") == "event_bridge_link_stop" and event.get("reason") == "client detached"
        for event in events
    )
    agent_logs = list(agent.runtime.rglob("agent-*.jsonl"))
    assert agent_logs
    agent_events = [
        json.loads(line)
        for log in agent_logs
        for line in log.read_text(encoding="utf-8").splitlines()
    ]
    session_event = next(event for event in agent_events if event["event"] == "event_session_start")
    assert session_event["client_version"] == __version__
    assert session_event["bridge_version"] == __version__
    assert session_event["agent_version"] == __version__


def test_bridge_fails_inflight_request_when_agent_disappears(tmp_path: Path) -> None:
    server = FakeAgentServer()
    runtime = tmp_path / "runtime"
    registry = runtime / "instances" / "ABCD2345.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "instance_id": "ABCD2345",
                "display": "ABCD-2345",
                "pid": os.getpid(),
                "ciw_pid": os.getpid(),
                "socket": server.address,
                "state": "active",
                "start_time": time.time(),
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "skill_connect.bridge",
            "--runtime-dir",
            str(runtime),
            "--log-dir",
            str(tmp_path / "bridge-logs"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    transport = PipeTransport(proc)
    client = Client._for_transport(transport)
    try:
        instance = client.instance("ABCD2345")
        started = time.monotonic()
        result = instance._request(
            {
                "type": protocol.EXEC,
                "request_id": protocol.new_request_id(),
                "instance": instance.display,
                "code": "1",
                "expr": "1",
                "wrap": False,
                "timeout": 1.0,
                "queue": True,
            },
            timeout=2.0,
        )
        elapsed = time.monotonic() - started
        assert result.error is not None
        assert result.error.code == "INSTANCE_GONE"
        assert result.executed is True
        assert elapsed < 1.5, transport.stderr
    finally:
        client.close()
        server.close()
