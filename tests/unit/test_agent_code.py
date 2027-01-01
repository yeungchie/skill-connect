import io
import json
import os
import threading
import time
from pathlib import Path

import pytest

from skill_connect import protocol
from skill_connect.agent import Agent, AgentStartError, process_start_ticks
from skill_connect.agent import core as agent_module
from skill_connect.agent.core import Job, _integer_field, _number_field


def _write_registry(runtime: Path, code: str, **fields: object) -> Path:
    path = runtime / "instances" / f"{code}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "instance_id": code,
        "pid": os.getpid(),
        "agent_start_ticks": process_start_ticks(os.getpid()),
        "state": "active",
        "created_at": time.time(),
        "start_time": time.time(),
        "socket": str(runtime / "sockets" / f"{code}.sock"),
    }
    data.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_ciw_channel_escapes_lone_surrogates_in_json_lines() -> None:
    from skill_connect.agent.core import CiwChannel

    output = io.BytesIO()
    channel = CiwChannel(io.BytesIO(), output)
    channel.send_exec(
        "r_1",
        "0",
        {"code": "bad\udcffname", "wrap": False, "session": "s_1"},
    )
    line = output.getvalue().decode("utf-8")
    assert "bad\\udcffname" in line
    assert json.loads(line.split(" ", 3)[3])["code"] == "bad\udcffname"


def test_explicit_code_in_use_is_rejected(tmp_path: Path) -> None:
    _write_registry(tmp_path, "ABCD2345")
    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD-2345")

    with pytest.raises(AgentStartError) as exc:
        agent._resolve_code_locked()

    assert exc.value.code == "CODE_IN_USE"
    assert agent.code == "ABCD2345"


def test_invalid_explicit_code_is_rejected(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp", code="AB")

    with pytest.raises(AgentStartError) as exc:
        agent._resolve_code_locked()

    assert exc.value.code == "INVALID_CODE"


def test_stale_registry_is_removed_before_reuse(tmp_path: Path) -> None:
    path = _write_registry(tmp_path, "ABCD2345", pid=2**31 - 1)
    socket = tmp_path / "sockets" / "ABCD2345.sock"
    socket.parent.mkdir(parents=True, exist_ok=True)
    socket.write_text("stale", encoding="utf-8")

    agent = Agent(runtime=tmp_path, transport="unix", code="ABCD2345")
    agent._resolve_code_locked()

    assert agent.code == "ABCD2345"
    assert not path.exists()
    assert not socket.exists()


def test_auto_code_retries_until_unique(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_registry(tmp_path, "AAAA0001")
    candidates = iter(["AAAA0001", "AAAA0002"])
    monkeypatch.setattr(agent_module, "make_code", lambda: next(candidates))

    agent = Agent(runtime=tmp_path, transport="tcp")
    agent._resolve_code_locked()

    assert agent.code == "AAAA0002"


def test_stale_transfer_cursor_is_cleaned(tmp_path: Path) -> None:
    class FakeCiw:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def send_line(self, line: str) -> None:
            self.lines.append(line)

    agent = Agent(runtime=tmp_path, transport="tcp")
    fake = FakeCiw()
    agent.ciw = fake  # type: ignore[assignment]
    agent._transfers["t_old"] = {"session": object(), "started": 0.0}
    agent._transfers["t_new"] = {"session": object(), "started": time.monotonic()}

    agent._clean_transfers()

    assert "t_old" not in agent._transfers
    assert "t_new" in agent._transfers
    assert fake.lines == ["CANCEL_XFER t_old"]


def test_client_number_and_integer_fields_are_validated() -> None:
    assert _integer_field("3", default=0, field="seq") == 3
    assert _number_field("1.5", default=0.0, field="timeout") == 1.5
    with pytest.raises(ValueError):
        _integer_field("bad", default=0, field="seq")
    with pytest.raises(ValueError):
        _number_field("inf", default=0.0, field="timeout")


def test_worker_reports_malformed_job_and_keeps_running(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp")
    replies: list[dict[str, object]] = []

    class FakeSession:
        session_id = "s_bad"
        closed = threading.Event()

    session = FakeSession()
    job = Job(
        session=session,  # type: ignore[arg-type]
        message={"type": protocol.EXEC, "request_id": "r_bad", "timeout": "not-a-number"},
        received_at=time.time(),
        received_mono=time.monotonic(),
        reply=replies.append,
    )
    worker = threading.Thread(target=agent._worker, daemon=True)
    worker.start()
    agent.jobs.put(job)
    agent.jobs.put(None)
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert replies and replies[0]["request_id"] == "r_bad"
    assert replies[0]["error"]["code"] == "PROTOCOL_ERROR"


def test_handle_rejects_malformed_argument_sequence(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp")

    class FakeSession:
        session_id = "s_bad"

    with pytest.raises(ValueError):
        agent.handle(
            FakeSession(),  # type: ignore[arg-type]
            {
                "type": protocol.ARG_CHUNK,
                "arg_id": "a_bad",
                "seq": "not-a-number",
                "data": {},
            },
        )


def test_pid_reuse_with_different_start_ticks_is_stale(tmp_path: Path) -> None:
    ticks = process_start_ticks(os.getpid())
    if ticks is None:
        pytest.skip("process start ticks are not available on this host")
    _write_registry(tmp_path, "ABCD2345", agent_start_ticks=ticks + 1)

    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    agent._resolve_code_locked()

    assert agent.code == "ABCD2345"


def test_ciw_pid_reuse_is_detected(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp", ciw_pid=os.getpid())
    assert agent._ciw_alive() is True
    ticks = process_start_ticks(os.getpid())
    if ticks is None:
        pytest.skip("process start ticks are not available on this host")
    agent._ciw_start_ticks = ticks + 1
    assert agent._ciw_alive() is False


def test_cleanup_leaves_registry_owned_by_another_process(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    agent._set_code("ABCD2345")
    path = _write_registry(tmp_path, "ABCD2345", pid=2**31 - 1)

    agent._cleanup()

    assert path.exists()


def test_open_instance_publishes_active_state(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    agent._open_instance()
    try:
        assert agent._instance_file is not None
        data = json.loads(agent._instance_file.read_text(encoding="utf-8"))
        assert data["state"] == "active"
        assert data["instance_id"] == "ABCD2345"
        assert data["socket"].startswith("tcp:")
        assert "ciw_start_ticks" in data
    finally:
        agent._cleanup()


def test_agent_records_origin_from_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SKILL_CONNECT_HEADLESS_ORIGIN", raising=False)
    manual = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    assert manual.origin == "manual"

    monkeypatch.setenv("SKILL_CONNECT_HEADLESS_ORIGIN", "headless_gui")
    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    assert agent.origin == "headless_gui"
    agent._open_instance()
    try:
        data = json.loads(agent._instance_file.read_text(encoding="utf-8"))
        assert data["origin"] == "headless_gui"
    finally:
        agent._cleanup()

    monkeypatch.setenv("SKILL_CONNECT_HEADLESS_ORIGIN", "unexpected")
    assert Agent(runtime=tmp_path, transport="tcp", code="ABCD2345").origin == "manual"


def test_agent_cleanup_wakes_ciw_watch(tmp_path: Path) -> None:
    agent = Agent(runtime=tmp_path, transport="tcp", code="ABCD2345")
    agent._cleanup()
    assert agent.stopping.is_set()
    assert agent._watch_wake.is_set()

    other = Agent(runtime=tmp_path, transport="tcp", code="EFGH6789")
    other._finish_exit_shutdown()
    assert other.stopping.is_set()
    assert other._watch_wake.is_set()
