from __future__ import annotations

import json
from pathlib import Path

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
