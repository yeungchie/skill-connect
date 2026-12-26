from __future__ import annotations

import threading

import pytest

from skill_connect import Client, Job, JobStatus
from skill_connect.errors import ClientClosed, JobClosed, JobRunning, SkillConnectError


def test_submit_runs_callable_and_returns_job() -> None:
    release = threading.Event()
    with Client.local() as client:
        job = client.submit(
            lambda value, *, step=1: (release.wait(2.0), value + step)[1],
            2,
            step=3,
        )
        assert isinstance(job, Job)
        assert job.job_id.startswith("j_")
        status = job.status()
        assert isinstance(status, JobStatus)
        assert status.job_id == job.job_id
        assert status.state == "running"
        assert status.done is False
        assert job.wait(0) is False
        with pytest.raises(TimeoutError):
            job.result(timeout=0)

        release.set()
        assert job.wait(2.0) is True
        assert job.result() == 5
        final = job.status()
        assert final.state == "finished"
        assert final.done is True
        assert final.finished_at is not None
        assert final.duration_ms is not None
        assert final.error_type is None

        job.close()
        assert job.status().state == "closed"
        with pytest.raises(JobClosed):
            job.result()
        job.close()


def test_submit_propagates_exception_and_status() -> None:
    def fail() -> None:
        raise SkillConnectError("broken", code="CUSTOM")

    with Client.local() as client:
        job = client.submit(fail)
        with pytest.raises(SkillConnectError, match="broken") as excinfo:
            job.result(timeout=2.0)
        assert excinfo.value.code == "CUSTOM"
        assert excinfo.value.__traceback__ is not None
        status = job.status()
        assert status.state == "failed"
        assert status.done is True
        assert status.error_type == "SkillConnectError"
        assert status.error_code == "CUSTOM"
        assert status.error_message == "broken"
        job.close()
        assert job.status().state == "closed"
        assert job.status().error_type == "SkillConnectError"


def test_submit_handles_exception_with_broken_str() -> None:
    class BrokenMessage(Exception):
        def __str__(self) -> str:
            raise RuntimeError("cannot format")

    with Client.local() as client:
        job = client.submit(lambda: (_ for _ in ()).throw(BrokenMessage()))
        assert job.wait(2.0) is True
        try:
            job.result()
        except BrokenMessage:
            pass
        else:
            raise AssertionError("BrokenMessage was not re-raised")
        status = job.status()
        assert status.state == "failed"
        assert status.error_type == "BrokenMessage"
        assert status.error_code is None
        assert status.error_message == "<unprintable BrokenMessage>"


def test_close_rejects_running_job() -> None:
    release = threading.Event()
    with Client.local() as client:
        job = client.submit(release.wait, 2.0)
        with pytest.raises(JobRunning):
            job.close()
        release.set()
        assert job.wait(2.0) is True
        job.close()


def test_submit_validates_callable_and_client_state() -> None:
    client = Client.local()
    try:
        with pytest.raises(TypeError, match="callable"):
            client.submit(123)  # type: ignore[arg-type]
    finally:
        client.close()
    with pytest.raises(ClientClosed):
        client.submit(lambda: None)


def test_wait_and_result_validate_timeout() -> None:
    with Client.local() as client:
        job = client.submit(lambda: 1)
        assert job.wait(2.0) is True
        for value in (True, "1", object()):
            with pytest.raises(TypeError):
                job.wait(value)  # type: ignore[arg-type]
            with pytest.raises(TypeError):
                job.result(value)  # type: ignore[arg-type]
        for value in (-0.1, float("inf"), float("nan")):
            with pytest.raises(ValueError):
                job.wait(value)
            with pytest.raises(ValueError):
                job.result(value)
