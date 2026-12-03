import contextlib
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from skill_connect import protocol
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
        sessions = client.sessions()
        assert [item.code for item in sessions] == ["ABCD2345"]
        result = client.instance("ABCD2345").exec("1 + 2", timeout=5.0)
        assert result.ok, transport.stderr
        assert result.value == 3
    finally:
        client.close()

    logs = list((tmp_path / "bridge-logs").rglob("bridge-*.jsonl"))
    assert logs
    events = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    names = [event["event"] for event in events]
    assert "event_bridge_start" in names
    assert "event_bridge_link_start" in names
