from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from skill_connect import protocol
from skill_connect.bridge import run as run_module
from skill_connect.bridge.run import RunService


def _run_frame(request_id: str, *, input_size: int | None) -> dict[str, Any]:
    return {
        "type": protocol.RUN,
        "request_id": request_id,
        "args": ["echo"],
        "shell": False,
        "timeout": None,
        "cwd": None,
        "env": None,
        "input_size": input_size,
    }


def test_run_service_rejects_duplicate_request_id_against_pending_input() -> None:
    frames: list[dict[str, Any]] = []
    service = RunService(frames.append)
    try:
        service.handle(_run_frame("r_pending", input_size=4))
        service.handle(_run_frame("r_pending", input_size=4))
        service.handle(_run_frame("r_pending", input_size=0))
    finally:
        service.close()

    errors = [frame for frame in frames if frame.get("type") == protocol.ERROR]
    assert len(errors) == 2
    assert all(error["error"]["code"] == "PROTOCOL_ERROR" for error in errors)


def test_run_service_rejects_unrepresentable_timeout() -> None:
    frames: list[dict[str, Any]] = []
    service = RunService(frames.append)
    frame = _run_frame("r_huge_timeout", input_size=None)
    frame["timeout"] = 10**400
    try:
        service.handle(frame)
    finally:
        service.close()

    errors = [frame for frame in frames if frame.get("type") == protocol.ERROR]
    assert len(errors) == 1
    assert errors[0]["error"]["code"] == "PROTOCOL_ERROR"
    assert "timeout must be finite" in errors[0]["error"]["message"]


def test_run_service_close_waits_for_inflight_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames: list[dict[str, Any]] = []
    service = RunService(frames.append)
    entered = threading.Event()
    created: list[subprocess.Popen[Any]] = []
    real_popen = subprocess.Popen

    def delayed_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        proc = real_popen(*args, **kwargs)
        created.append(proc)
        entered.set()
        time.sleep(0.3)
        return proc

    monkeypatch.setattr("skill_connect.bridge.run.subprocess.Popen", delayed_popen)
    service.handle(
        {
            "type": protocol.RUN,
            "request_id": "r_close_race",
            "args": [sys.executable, "-c", "import time; time.sleep(5)"],
            "shell": False,
            "timeout": None,
            "cwd": None,
            "env": None,
            "input_size": None,
        }
    )
    try:
        assert entered.wait(2.0)
        child = created[0]
        service.close()
        assert child.poll() is not None
    finally:
        service.close()
        for child in created:
            if child.poll() is None:
                child.kill()
                child.wait()


def test_run_service_read_at_uses_pread_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"abcdefghij"
    path = tmp_path / "snapshot.bin"
    path.write_bytes(data)
    calls: list[tuple[int, int]] = []

    def fake_pread(fd: int, size: int, offset: int) -> bytes:
        del fd
        calls.append((size, offset))
        return data[offset : offset + min(size, 3)]

    with monkeypatch.context() as patch:
        patch.setattr(run_module.os, "pread", fake_pread, raising=False)
        with path.open("rb") as stream:
            assert run_module._read_at(stream, 2, 5) == b"cdefg"
            assert stream.tell() == 0

    assert calls == [(5, 2), (2, 5)]


def test_run_service_error_details_escape_surrogate_filename() -> None:
    exc = FileNotFoundError(2, "missing", "bad\udcffname")
    details = run_module._os_error_details(exc)

    assert details["errno"] == 2
    assert details["filename"] == "bad\\udcffname"
    assert protocol.dumps({"details": details})
