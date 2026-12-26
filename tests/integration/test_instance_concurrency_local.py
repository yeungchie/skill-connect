from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fakes.fake_ciw import FakeCiw

from skill_connect.agent import Agent
from skill_connect.client import Client
from skill_connect.errors import SessionGone


def _wait_registry(runtime: Path, code: str, timeout: float = 5.0) -> None:
    path = runtime / "instances" / f"{code}.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f"agent {code} did not register")


def _start_agent(runtime: Path, code: str) -> tuple[Agent, FakeCiw]:
    ciw_read, agent_write = os.pipe()
    agent_read, ciw_write = os.pipe()
    ciw = FakeCiw(os.fdopen(ciw_read, "rb", 0), os.fdopen(ciw_write, "wb", 0))
    ciw.start()
    agent = Agent(
        stdin=os.fdopen(agent_read, "rb", 0),
        stdout=os.fdopen(agent_write, "wb", 0),
        runtime=runtime,
        transport="tcp",
        code=code,
        log_dir=str(runtime / "logs"),
    )
    threading.Thread(target=agent.start, daemon=True).start()
    _wait_registry(runtime, code)
    return agent, ciw


def _wait_line(ciw: FakeCiw, prefix: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(line.startswith(prefix) for line in ciw.lines):
            return
        time.sleep(0.01)
    raise AssertionError(f"CIW did not receive {prefix!r}")


def test_local_instances_run_in_parallel(tmp_path: Path) -> None:
    agent_a, ciw_a = _start_agent(tmp_path, "AAAA0001")
    agent_b, ciw_b = _start_agent(tmp_path, "BBBB0002")
    client = Client.local(runtime=tmp_path)
    results: list[int] = []
    errors: list[BaseException] = []
    try:
        sessions = {item.code: item for item in client.sessions}
        inst_a = sessions["AAAA0001"].instance()
        inst_b = sessions["BBBB0002"].instance()
        ciw_a.slow_delay = 0.8

        def slow() -> None:
            try:
                results.append(inst_a.exec("slow", timeout=5.0).value)
            except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
                errors.append(exc)

        worker = threading.Thread(target=slow)
        worker.start()
        _wait_line(ciw_a, "EXEC ")
        started = time.monotonic()
        value = inst_b.exec("5 + 6", timeout=5.0).value
        elapsed = time.monotonic() - started

        assert value == 11
        assert elapsed < 0.6
        worker.join(5.0)
        assert errors == []
        assert results == [1]
        assert inst_a._transport_obj is not inst_b._transport_obj
        assert any(line.startswith("EXEC ") for line in ciw_a.lines)
        assert any(line.startswith("EXEC ") for line in ciw_b.lines)
    finally:
        client.close()
        agent_a._cleanup()
        agent_b._cleanup()
        ciw_a.stop()
        ciw_b.stop()


def test_client_current_binds_env_instance(tmp_path: Path, monkeypatch) -> None:
    agent, ciw = _start_agent(tmp_path, "AAAA0001")
    monkeypatch.setenv("SKILL_CONNECT_CURRENT_CODE", "AAAA-0001")
    monkeypatch.setenv("SKILL_CONNECT_CURRENT_LABEL", "ignored")
    monkeypatch.setenv("SKILL_CONNECT_RUNTIME_DIR", str(tmp_path))
    try:
        with Client.local() as client:
            instance = client.current()
            assert instance.code == "AAAA0001"
            assert instance.exec("5 + 6", timeout=5.0).value == 11
    finally:
        agent._cleanup()
        ciw.stop()


def test_local_client_close_fails_in_flight_request(tmp_path: Path) -> None:
    agent, ciw = _start_agent(tmp_path, "AAAA0001")
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    try:
        instance = client.instance("AAAA0001")

        def hang() -> None:
            try:
                instance.exec("hang", timeout=30.0)
            except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
                errors.append(exc)

        worker = threading.Thread(target=hang)
        worker.start()
        deadline = time.monotonic() + 5.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        client.close()
        worker.join(5.0)
        assert len(errors) == 1
        assert isinstance(errors[0], SessionGone)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_local_instance_close_only_affects_its_own_session(tmp_path: Path) -> None:
    agent_a, ciw_a = _start_agent(tmp_path, "AAAA0001")
    agent_b, ciw_b = _start_agent(tmp_path, "BBBB0002")
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    try:
        inst_a = client.instance("AAAA0001")
        inst_b = client.instance("BBBB0002")

        def hang() -> None:
            try:
                inst_a.exec("hang", timeout=30.0)
            except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
                errors.append(exc)

        worker = threading.Thread(target=hang)
        worker.start()
        deadline = time.monotonic() + 5.0
        while not ciw_a.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw_a.pending
        inst_a.close()
        worker.join(5.0)
        assert len(errors) == 1
        assert isinstance(errors[0], SessionGone)
        assert inst_b.exec("5 + 6", timeout=5.0).value == 11
    finally:
        client.close()
        agent_a._cleanup()
        agent_b._cleanup()
        ciw_a.stop()
        ciw_b.stop()
