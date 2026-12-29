from __future__ import annotations

import json
import time
from pathlib import Path

from skill_connect import __version__
from skill_connect.client import Client


def _events(root: Path) -> list[dict]:
    result: list[dict] = []
    for path in sorted(root.rglob("agent-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            result.append(json.loads(line))
    return result


def test_agent_writes_jsonl_log(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        assert client.instance("ABCD2345").exec("1 + 2").value == 3
    finally:
        client.close()

    events = _events(agent.runtime / "logs")
    names = [event["event"] for event in events]
    assert "event_agent_start" in names
    assert "event_session_start" in names
    assert "event_request_received" in names
    assert "event_request_finish" in names
    session = next(event for event in events if event["event"] == "event_session_start")
    assert session["client_version"] == __version__
    assert session["agent_version"] == __version__
    assert "bridge_version" not in session
    finish = next(
        event
        for event in events
        if event["event"] == "event_request_finish" and event.get("kind") == "EXEC"
    )
    assert finish["status"] == "ok"
    assert finish["result_kind"] == "number"
    assert finish["skill_source"] == "client"

    meta = next((agent.runtime / "logs").rglob("meta.json"))
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["code"] == "ABCD2345"
    assert data["agent_pid"] == agent.pid


def test_code_line_is_clipped(stack) -> None:
    agent, _ = stack
    agent._on_code(
        "r1",
        {
            "expr": "x" * 5000,
            "code": "y" * 5000,
            "source": "generated",
            "execution": "evalstring",
            "op": "attr_get",
        },
    )
    fields = agent._code_logs["r1"]

    assert fields["skill_expr_truncated"] is True
    assert fields["skill_code_truncated"] is True
    assert fields["truncated"] is True
    assert fields["skill_code_len"] == 5000
    assert "<<< skill-connect truncated" in fields["skill_code"]


def test_agent_logs_version_skew_with_component_versions(stack) -> None:
    agent, _ = stack
    deadline = time.monotonic() + 2.0
    while (agent.log is None or not agent.log.enabled) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert agent.log is not None and agent.log.enabled
    agent._log_session_start(
        {
            "client_version": "0.0.9",
            "bridge_version": "0.0.8",
            "bridge_id": "b_test",
        },
        "s_test",
    )

    events = _events(agent.runtime / "logs")
    skew = next(event for event in events if event["event"] == "event_version_skew")
    assert skew["client_version"] == "0.0.9"
    assert skew["bridge_version"] == "0.0.8"
    assert skew["agent_version"] == __version__


def test_log_code_false_omits_exec_body(stack) -> None:
    agent, _ = stack
    agent.log_code = False
    client = Client.local(runtime=agent.runtime)
    try:
        assert client.instance("ABCD2345").exec("1 + 2").status == "ok"
    finally:
        client.close()

    events = _events(agent.runtime / "logs")
    finish = next(
        event
        for event in reversed(events)
        if event["event"] == "event_request_finish" and event.get("kind") == "EXEC"
    )
    assert "skill_expr" not in finish
    assert "skill_code" not in finish
    assert finish["skill_source"] == "client"
