from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
from fakes.fake_agent import FakeAgentServer

from skill_connect import __version__, protocol
from skill_connect.bridge import AgentLink, Bridge, process_alive, process_start_ticks


def _entry(server: FakeAgentServer, **fields: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "instance_id": "ABCD2345",
        "socket": server.address,
        "pid": os.getpid(),
        "ciw_pid": os.getpid(),
    }
    entry.update(fields)
    return entry


def _log_events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_bridge_handshake_exposes_bridge_version_and_logs_client_skew(tmp_path: Path) -> None:
    out = io.BytesIO()
    bridge = Bridge(io.BytesIO(), out, runtime=tmp_path, log_dir=str(tmp_path / "logs"))
    try:
        assert bridge._handle(
            {
                "type": protocol.HELLO,
                "protocol": protocol.PROTOCOL_VERSION,
                "client_version": "0.0.9",
            }
        )
        frame = protocol.FrameReader(io.BytesIO(out.getvalue())).read()
        assert frame is not None
        assert frame["bridge_version"] == __version__
        assert frame["server_version"] == __version__
        events = _log_events(Path(bridge.log.log_file))
        skew = next(event for event in events if event["event"] == "event_version_skew")
        assert skew["client_version"] == "0.0.9"
        assert skew["bridge_version"] == __version__
        assert skew["session_id"] == bridge.session_id
    finally:
        bridge.log.close()


@pytest.mark.parametrize("legacy_version", [False, True])
def test_agent_link_records_agent_version(legacy_version: bool) -> None:
    server = FakeAgentServer(agent_version="0.0.8", legacy_version=legacy_version)
    link = AgentLink(
        _entry(server),
        "s_test",
        4096,
        65536,
        lambda frame: None,
        client_version=__version__,
    )
    try:
        assert link.agent_version == "0.0.8"
        assert server.hello is not None
        assert server.hello["bridge_version"] == __version__
        assert server.hello["client_version"] == __version__
    finally:
        link.close(notify=False)
        server.close()


def test_bridge_logs_agent_version_skew(tmp_path: Path) -> None:
    server = FakeAgentServer(agent_version="0.0.8")
    runtime = tmp_path / "runtime"
    registry = runtime / "instances" / "ABCD2345.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "instance_id": "ABCD2345",
                "socket": server.address,
                "pid": os.getpid(),
                "ciw_pid": os.getpid(),
            }
        ),
        encoding="utf-8",
    )
    bridge = Bridge(io.BytesIO(), io.BytesIO(), runtime=runtime, log_dir=str(tmp_path / "logs"))
    link = None
    try:
        link = bridge._link("ABCD2345", request_id="r_test")
        assert link is not None
        assert link.agent_version == "0.0.8"
        events = _log_events(Path(bridge.log.log_file))
        skew = next(event for event in events if event["event"] == "event_version_skew")
        assert skew["bridge_version"] == __version__
        assert skew["agent_version"] == "0.0.8"
        assert skew["code"] == "ABCD2345"
    finally:
        if link is not None:
            link.close(notify=False)
        bridge.log.close()
        server.close()


def test_process_alive_distinguishes_unknown_and_dead() -> None:
    assert process_alive(None) is None
    assert process_alive(0) is None
    assert process_alive(os.getpid()) is True
    assert process_alive(2**31 - 1) is False


def test_process_start_ticks_detect_reused_pid() -> None:
    ticks = process_start_ticks(os.getpid())
    if ticks is None:
        pytest.skip("process start ticks are not available on this host")
    assert process_alive(os.getpid(), ticks + 1) is False


def test_process_alive_treats_zombie_as_dead() -> None:
    if not Path("/proc").is_dir():
        pytest.skip("POSIX /proc is not available on this host")
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 5.0
        zombie = False
        while time.monotonic() < deadline:
            try:
                text = Path(f"/proc/{proc.pid}/stat").read_text(encoding="ascii")
            except OSError:
                break
            if text.rsplit(")", 1)[1].split()[0] == "Z":
                assert process_alive(proc.pid) is False
                zombie = True
                break
            time.sleep(0.01)
        if not zombie:
            pytest.fail("child process did not become a zombie in time")
    finally:
        proc.wait(timeout=5.0)


def test_agent_link_fails_pending_request_on_eof() -> None:
    server = FakeAgentServer()
    frames: list[dict[str, Any]] = []
    link = AgentLink(_entry(server), "s_test", 4096, 65536, frames.append)
    try:
        link.send(
            {
                "type": protocol.EXEC,
                "request_id": "r_test",
                "instance": "ABCD-2345",
                "code": "1",
            }
        )
        assert server.done.wait(2.0)
        deadline = time.monotonic() + 2.0
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        assert frames
        assert frames[0]["type"] == protocol.ERROR
        assert frames[0]["request_id"] == "r_test"
        assert frames[0]["error"]["code"] == "INSTANCE_GONE"
        assert frames[0]["executed"] is True
    finally:
        link.close(notify=False)
        server.close()


def test_agent_link_fails_pending_exit_on_eof() -> None:
    server = FakeAgentServer()
    frames: list[dict[str, Any]] = []
    link = AgentLink(_entry(server), "s_test", 4096, 65536, frames.append)
    try:
        link.send(
            {
                "type": protocol.EXIT,
                "request_id": "r_exit",
                "instance": "ABCD-2345",
                "timeout": 1.0,
            }
        )
        assert server.done.wait(2.0)
        deadline = time.monotonic() + 2.0
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        assert frames
        assert frames[0]["type"] == protocol.ERROR
        assert frames[0]["request_id"] == "r_exit"
        assert frames[0]["error"]["code"] == "INSTANCE_GONE"
        assert frames[0]["executed"] is True
    finally:
        link.close(notify=False)
        server.close()


def test_agent_link_reports_dead_agent_pid() -> None:
    server = FakeAgentServer(agent_pid=2**31 - 1)
    link = AgentLink(
        _entry(server, pid=2**31 - 1),
        "s_test",
        4096,
        65536,
        lambda frame: None,
    )
    try:
        reason = link.dead_reason()
        assert reason is not None
        assert "agent pid" in reason
    finally:
        link.close(notify=False)
        server.close()


def test_agent_link_fails_pending_argument_upload() -> None:
    server = FakeAgentServer()
    frames: list[dict[str, Any]] = []
    link = AgentLink(_entry(server), "s_test", 4096, 65536, frames.append)
    try:
        link.send(
            {
                "type": protocol.ARG_CHUNK,
                "arg_id": "a_test",
                "instance": "ABCD-2345",
                "seq": 0,
                "data": {"items": [1]},
            }
        )
        assert server.done.wait(2.0)
        deadline = time.monotonic() + 2.0
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        assert frames
        assert frames[0]["request_id"] == "a_test"
        assert frames[0]["error"]["code"] == "INSTANCE_GONE"
        assert frames[0]["executed"] is False
        assert "argument upload interrupted" in frames[0]["error"]["message"]
    finally:
        link.close(notify=False)
        server.close()


class _DeadLink:
    code = "ABCD2345"

    def __init__(self) -> None:
        self.closed = False

    def pending_count(self) -> int:
        return 1

    def dead_reason(self) -> str | None:
        return "ciw pid 123 exited"

    def close(self, *, notify: bool, say_bye: bool, reason: str) -> None:
        self.closed = True
        self.notify = notify
        self.say_bye = say_bye
        self.reason = reason


def test_bridge_watchdog_drops_dead_link(tmp_path: Path) -> None:
    bridge = Bridge(io.BytesIO(), io.BytesIO(), runtime=tmp_path, log_dir=str(tmp_path / "logs"))
    link = _DeadLink()
    bridge.links["ABCD2345"] = cast(AgentLink, link)
    try:
        bridge._watchdog_once()
        assert "ABCD2345" not in bridge.links
        assert link.closed is True
        assert link.reason == "ciw pid 123 exited"
    finally:
        bridge.log.close()


@pytest.mark.parametrize(
    "kind",
    [protocol.ARG_BEGIN, protocol.ARG_CHUNK, protocol.ARG_END, protocol.ARG_ABORT],
)
def test_bridge_arg_error_carries_arg_id(tmp_path: Path, kind: str) -> None:
    out = io.BytesIO()
    bridge = Bridge(io.BytesIO(), out, runtime=tmp_path, log_dir=str(tmp_path / "logs"))
    try:
        message = {"type": kind, "arg_id": "a_test", "instance": "ABCD-2345"}
        if kind == protocol.ARG_BEGIN:
            message.update({"kind": "list", "total": 1})
        assert bridge._handle(message)
        frame = protocol.FrameReader(io.BytesIO(out.getvalue())).read()
        assert frame is not None
        assert frame["type"] == protocol.ERROR
        assert frame["request_id"] == "a_test"
        assert frame["arg_id"] == "a_test"
    finally:
        bridge.log.close()


def test_bridge_rejects_protocol_mismatch(tmp_path: Path) -> None:
    out = io.BytesIO()
    bridge = Bridge(io.BytesIO(), out, runtime=tmp_path, log_dir=str(tmp_path / "logs"))
    try:
        assert not bridge._handle(
            {
                "type": protocol.HELLO,
                "protocol": protocol.PROTOCOL_VERSION + 1,
            }
        )
        frame = protocol.FrameReader(io.BytesIO(out.getvalue())).read()
        assert frame is not None
        assert frame["error"]["code"] == "PROTOCOL_ERROR"
    finally:
        bridge.log.close()
