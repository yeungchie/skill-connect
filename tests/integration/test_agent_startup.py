from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from agent_support import wait_for_registry
from fakes.fake_ciw import FakeCiw

from skill_connect._internal import runtime as _runtime
from skill_connect.agent import Agent
from skill_connect.client import Client


def test_starting_registry_is_hidden_until_active(tmp_path: Path) -> None:
    ciw_read, agent_write = os.pipe()
    agent_read, ciw_write = os.pipe()
    ciw = FakeCiw(os.fdopen(ciw_read, "rb", 0), os.fdopen(ciw_write, "wb", 0))
    ciw.start()
    agent = Agent(
        stdin=os.fdopen(agent_read, "rb", 0),
        stdout=os.fdopen(agent_write, "wb", 0),
        runtime=tmp_path,
        transport="tcp",
        code="ABCD2345",
        log_dir=str(tmp_path / "logs"),
    )
    release_listen = threading.Event()
    original_listen = agent._listen

    def gated_listen():
        assert release_listen.wait(5.0)
        return original_listen()

    agent._listen = gated_listen  # type: ignore[method-assign]
    threading.Thread(target=agent.start, daemon=True).start()
    client = Client.local(runtime=tmp_path)
    try:
        path = tmp_path / "instances" / "ABCD2345.json"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            data = _runtime.read_registry(path)
            if data is not None and data.get("state") == "starting":
                break
            time.sleep(0.01)
        else:
            raise AssertionError("agent did not publish a starting placeholder")

        assert client.sessions == ()

        release_listen.set()
        wait_for_registry(tmp_path, "ABCD2345")
        assert [session.code for session in client.sessions] == ["ABCD2345"]
        with client.instance("ABCD2345") as instance:
            assert instance.exec("1 + 2").value == 3
    finally:
        release_listen.set()
        client.close()
        agent._cleanup()
        ciw.stop()


def test_registry_replace_storm_keeps_active_instance_visible(stack) -> None:
    agent, _ = stack
    errors: list[BaseException] = []
    stop = threading.Event()

    def writer() -> None:
        try:
            for _ in range(60):
                agent._write_registry("active")
        except BaseException as exc:  # noqa: BLE001 - worker reports the real failure
            errors.append(exc)
        finally:
            stop.set()

    def reader() -> None:
        client = Client.local(runtime=agent.runtime)
        try:
            while not stop.is_set():
                sessions = client.sessions
                if [session.code for session in sessions] != ["ABCD2345"]:
                    errors.append(AssertionError(f"unexpected sessions: {sessions!r}"))
                    return
                time.sleep(0.001)
        except BaseException as exc:  # noqa: BLE001 - worker reports the real failure
            errors.append(exc)
        finally:
            client.close()

    threads = [threading.Thread(target=reader) for _ in range(3)]
    writer_thread = threading.Thread(target=writer)
    for thread in threads:
        thread.start()
    writer_thread.start()
    writer_thread.join(10.0)
    assert not writer_thread.is_alive()
    stop.set()
    for thread in threads:
        thread.join(5.0)
        assert not thread.is_alive()
    assert not errors


def test_repeated_client_bind_and_close_cycles(stack) -> None:
    agent, ciw = stack
    cycles = 20
    for _ in range(cycles):
        client = Client.local(runtime=agent.runtime)
        try:
            assert client.instance("ABCD2345").exec("1 + 2").value == 3
        finally:
            client.close()

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        releases = sum(line.startswith("RELEASE_SESSION ") for line in ciw.lines)
        if releases >= cycles:
            return
        time.sleep(0.01)
    raise AssertionError("not all client sessions were released")
