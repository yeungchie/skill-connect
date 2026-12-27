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


def test_run_service_cancel_pending_input_closes_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames: list[Any] = []
    service = RunService(frames.append)
    created: list[Any] = []
    real_temporary_file = run_module.tempfile.TemporaryFile

    def tracking_temporary_file(*args: Any, **kwargs: Any) -> Any:
        stream = real_temporary_file(*args, **kwargs)
        created.append(stream)
        return stream

    monkeypatch.setattr(run_module.tempfile, "TemporaryFile", tracking_temporary_file)
    try:
        service.handle(_run_frame("r_cancel_pending", input_size=4))
        assert len(created) == 1
        assert created[0].closed is False
        assert "r_cancel_pending" in service._pending

        service.handle({"type": protocol.RUN_CANCEL, "request_id": "r_cancel_pending"})

        assert "r_cancel_pending" not in service._pending
        assert created[0].closed is True
        assert frames == [{"type": protocol.RUN_READY, "request_id": "r_cancel_pending"}]
    finally:
        service.close()
        for stream in created:
            if not stream.closed:
                stream.close()


def test_run_service_cancel_running_job_terminates_process(tmp_path: Path) -> None:
    frames: list[Any] = []
    service = RunService(frames.append)
    started = tmp_path / "cancel-started"
    survived = tmp_path / "cancel-survived"
    code = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('started'); "
        "time.sleep(1.0); "
        f"pathlib.Path({str(survived)!r}).write_text('survived')"
    )
    frame = _run_frame("r_cancel_job", input_size=None)
    frame["args"] = [sys.executable, "-c", code]
    try:
        service.handle(frame)
        deadline = time.monotonic() + 5.0
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert started.exists()

        service.handle({"type": protocol.RUN_CANCEL, "request_id": "r_cancel_job"})
        time.sleep(1.2)

        assert not survived.exists()
        assert "r_cancel_job" not in service._jobs
        assert frames == []
    finally:
        service.close()


def test_run_service_cancel_while_spawn_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames: list[Any] = []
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
    frame = _run_frame("r_cancel_spawn", input_size=None)
    frame["args"] = [sys.executable, "-c", "import time; time.sleep(5)"]
    try:
        service.handle(frame)
        assert entered.wait(2.0)
        service.handle({"type": protocol.RUN_CANCEL, "request_id": "r_cancel_spawn"})
        deadline = time.monotonic() + 5.0
        while "r_cancel_spawn" in service._jobs and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "r_cancel_spawn" not in service._jobs
        assert created[0].poll() is not None
        assert frames == []
    finally:
        service.close()
        for child in created:
            if child.poll() is None:
                child.kill()
                child.wait()


def test_run_service_serializes_unicode_start_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames: list[Any] = []
    service = RunService(frames.append)

    def failing_popen(*args: Any, **kwargs: Any) -> Any:
        raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    monkeypatch.setattr("skill_connect.bridge.run.subprocess.Popen", failing_popen)
    try:
        service.handle(_run_frame("r_unicode", input_size=None))
        deadline = time.monotonic() + 2.0
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        service.close()

    assert len(frames) == 1
    error = frames[0]
    assert error["type"] == protocol.ERROR
    assert error["error"]["code"] == "RUN_START_FAILED"
    details = error["error"]["details"]
    assert details["kind"] == "UnicodeEncodeError"
    assert details["encoding"] == "utf-8"
    assert details["object"] == "\ud800"
    assert details["object_kind"] == "str"
    assert details["start"] == 0
    assert details["end"] == 1
    assert details["reason"] == "surrogates not allowed"
    payload = protocol.dumps({"details": details})
    assert protocol.loads(payload) == {"details": details}
