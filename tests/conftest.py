import os
import threading
import time
from pathlib import Path

import pytest
from fakes.fake_ciw import FakeCiw

from skill_connect.agent import Agent


def pytest_addoption(parser):
    parser.addoption(
        "--run-e2e",
        action="store_true",
        default=False,
        help=(
            "run real end-to-end tests using the external configuration in .env or the environment"
        ),
    )


def _wait_for_registry(runtime: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if list((runtime / "instances").glob("*.json")):
            return
        time.sleep(0.02)
    raise AssertionError("agent did not register")


@pytest.fixture()
def stack(tmp_path: Path):
    ciw_read, agent_write = os.pipe()
    agent_read, ciw_write = os.pipe()
    agent_stdin = os.fdopen(agent_read, "rb", 0)
    agent_stdout = os.fdopen(agent_write, "wb", 0)
    ciw = FakeCiw(os.fdopen(ciw_read, "rb", 0), os.fdopen(ciw_write, "wb", 0))
    ciw.start()
    agent = Agent(
        stdin=agent_stdin,
        stdout=agent_stdout,
        runtime=tmp_path,
        transport="tcp",
        code="ABCD2345",
        log_dir=str(tmp_path / "logs"),
    )
    threading.Thread(target=agent.start, daemon=True).start()
    _wait_for_registry(tmp_path)
    yield agent, ciw
    agent._cleanup()
    ciw.stop()
