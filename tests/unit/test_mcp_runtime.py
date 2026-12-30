from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from skill_connect import BusyStatus, Result, SessionInfo
from skill_connect.client.job import Job
from skill_connect.errors import (
    AmbiguousInstance,
    InstanceNotFound,
    SkillConnectError,
)
from skill_connect.mcp.runtime import MAX_JOBS, JobLimitExceeded, JobNotFound, McpRuntime


class FakeInstance:
    def __init__(self, client: FakeClient, code: str) -> None:
        self.client = client
        self.code = code
        self.display = code
        self.closed = False
        self.exec_calls: list[tuple[str, object]] = []
        self.busy_calls: list[float] = []
        self.query_calls: list[str] = []
        self._result_factory = client.backend.result_factory
        self._block = client.backend.exec_block

    def exec(self, skill_code: str, *, timeout: float | None = None) -> Result:
        self.exec_calls.append((skill_code, timeout))
        if self._block is not None:
            self._block.wait(5.0)
        return self._result_factory(skill_code)

    def busy(self, timeout: float = 1.0) -> BusyStatus:
        self.busy_calls.append(timeout)
        return BusyStatus(state="idle")

    def query(self, request_id: str) -> Result:
        self.query_calls.append(request_id)
        return Result(status="ok", value=request_id, request_id=request_id, instance=self.code)

    def close(self) -> None:
        self.closed = True


class FakeX11:
    def __init__(self, code: str) -> None:
        self.code = code
        self.closed = False

    def close(self) -> None:
        self.closed = True


class ControlledJob:
    def __init__(self, job_id: str, state: str) -> None:
        self.job_id = job_id
        self.state = state
        self.close_calls = 0

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(state=self.state, done=self.state != "running")

    def close(self) -> None:
        self.close_calls += 1
        self.state = "closed"


class FakeClient:
    def __init__(self, profile: str, backend: FakeBackend) -> None:
        self.profile = profile
        self.backend = backend
        self.closed = False
        self.instance_calls: list[tuple[str, bool]] = []
        self.x11_calls: list[str] = []
        self.submit_calls: list[tuple[object, tuple, dict]] = []

    @property
    def sessions(self) -> tuple[SessionInfo, ...]:
        self.backend.session_queries += 1
        return tuple(self.backend.sessions)

    def check_connection(self, timeout: float = 10.0) -> None:
        self.backend.connection_checks.append(timeout)

    def instance(self, code: str, *, lazy_init: bool = False, timeout: float | None = None):
        self.instance_calls.append((code, lazy_init))
        return FakeInstance(self, code)

    def x11(self, code: str | None = None, *, label: str | None = None):
        self.x11_calls.append(str(code))
        return FakeX11(str(code))

    def submit(self, fn, *args, **kwargs) -> Job:
        self.submit_calls.append((fn, args, kwargs))
        if self.backend.submit_factory is not None:
            return self.backend.submit_factory(fn, *args, **kwargs)
        return Job(fn, *args, **kwargs)

    def close(self) -> None:
        self.closed = True


class FakeBackend:
    def __init__(self) -> None:
        self.clients: list[FakeClient] = []
        self.session_queries = 0
        self.connection_checks: list[float] = []
        self.sessions = [
            SessionInfo(code="AAAA1111", label="main#1"),
            SessionInfo(code="BBBB2222", label="dup"),
            SessionInfo(code="CCCC3333", label="dup"),
        ]
        self.exec_block: threading.Event | None = None
        self.submit_factory = None
        self.result_factory = lambda skill_code: Result(
            status="ok", value=skill_code, request_id="r_1", instance="AAAA1111"
        )

    def factory(self, profile: str) -> FakeClient:
        client = FakeClient(profile, self)
        self.clients.append(client)
        return client


def test_profile_client_is_cached_and_uses_default_profile() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    profile, first = runtime.profile_client()
    profile2, second = runtime.profile_client("dev")

    assert profile == profile2 == "dev"
    assert first is second
    assert len(backend.clients) == 1
    assert backend.clients[0].profile == "dev"


def test_explicit_profile_overrides_default() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    profile, client = runtime.profile_client("lab")

    assert profile == "lab"
    assert client.profile == "lab"


def test_exec_and_probe_use_distinct_clients_per_instance() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    profile, code, exec_client, exec_instance = runtime.exec_instance(code="ab-cd")
    same = runtime.exec_instance("dev", code="ABCD")
    probe_profile, probe_code, probe_client, probe_instance = runtime.probe_instance(code="ABCD")

    assert (profile, code) == ("dev", "ABCD")
    assert same[2] is exec_client
    assert same[3] is exec_instance
    assert probe_profile == "dev"
    assert probe_code == "ABCD"
    assert probe_client is not exec_client
    assert probe_instance is not exec_instance
    assert len(backend.clients) == 2
    assert exec_client.instance_calls == [("ABCD", True)]
    assert probe_client.instance_calls == [("ABCD", True)]


def test_resolve_target_by_label_and_rejects_ambiguity() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    assert runtime.resolve_target(label="main#1") == ("dev", "AAAA1111")
    with pytest.raises(AmbiguousInstance):
        runtime.resolve_target(label="dup")
    with pytest.raises(InstanceNotFound):
        runtime.resolve_target(label="missing")
    with pytest.raises(SkillConnectError) as excinfo:
        runtime.resolve_target()
    assert excinfo.value.code == "INVALID_ARGUMENT"
    with pytest.raises(SkillConnectError):
        runtime.resolve_target(code="AAAA1111", label="main#1")


def test_x11_session_uses_profile_client_without_binding_instance() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    profile, code, x11 = runtime.x11_session(label="main#1")

    assert (profile, code) == ("dev", "AAAA1111")
    assert isinstance(x11, FakeX11)
    assert backend.clients[0].instance_calls == []
    assert backend.clients[0].x11_calls == ["AAAA1111"]


def test_submit_job_and_lookup() -> None:
    backend = FakeBackend()
    backend.exec_block = threading.Event()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)

    entry = runtime.submit_job(code="AAAA1111", skill_code="1+1", timeout=30.0)
    assert entry.job_id.startswith("j_")
    assert entry.code == "AAAA1111"
    assert entry.profile == "dev"
    assert runtime.get_job(entry.job_id) is entry
    with pytest.raises(JobNotFound):
        runtime.get_job("j_missing")
    backend.exec_block.set()
    assert entry.job.result(timeout=2.0).value == "1+1"


def test_job_limit_evicts_finished_jobs_past_running_oldest() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(
            f"j_{index:03d}",
            "running" if index == 0 else "finished",
        )
        jobs.append(job)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    entries = [runtime.submit_job(code="AAAA1111", skill_code=str(index)) for index in range(258)]

    assert len(runtime._jobs) == 256
    assert runtime.get_job("j_000") is entries[0]
    for evicted in entries[1:3]:
        with pytest.raises(JobNotFound):
            runtime.get_job(evicted.job_id)
        assert evicted.job.close_calls == 1
        assert evicted.job.state == "closed"
    assert jobs[0].close_calls == 0
    assert all(job.close_calls == 0 for job in jobs[3:])


def test_job_limit_rejects_when_all_jobs_are_running() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(f"j_{index:03d}", "running")
        jobs.append(job)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    entries = [
        runtime.submit_job(code="AAAA1111", skill_code=str(index)) for index in range(MAX_JOBS)
    ]

    with pytest.raises(JobLimitExceeded) as excinfo:
        runtime.submit_job(code="AAAA1111", skill_code="rejected")

    assert excinfo.value.code == "JOB_LIMIT"
    assert excinfo.value.retryable is True
    assert excinfo.value.details == {
        "limit": MAX_JOBS,
        "running": MAX_JOBS,
        "pending": 0,
    }
    assert len(jobs) == MAX_JOBS
    assert len(runtime._jobs) == MAX_JOBS
    assert runtime.get_job(entries[-1].job_id) is entries[-1]
    assert all(job.close_calls == 0 for job in jobs)


def test_job_limit_allows_submission_after_running_job_finishes() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(f"j_{index:03d}", "running")
        jobs.append(job)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    for index in range(MAX_JOBS):
        runtime.submit_job(code="AAAA1111", skill_code=str(index))

    jobs[0].state = "finished"
    entry = runtime.submit_job(code="AAAA1111", skill_code="replacement")

    assert len(runtime._jobs) == MAX_JOBS
    with pytest.raises(JobNotFound):
        runtime.get_job("j_000")
    assert runtime.get_job(entry.job_id) is entry
    assert jobs[0].close_calls == 1


def test_job_limit_reserves_slot_for_in_flight_submission() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []
    entered = threading.Event()
    release = threading.Event()

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(f"j_{index:03d}", "running")
        jobs.append(job)
        if index == MAX_JOBS - 1:
            entered.set()
            release.wait(5.0)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    for index in range(MAX_JOBS - 1):
        runtime.submit_job(code="AAAA1111", skill_code=str(index))

    submitted: list[object] = []

    def submit_first() -> None:
        try:
            submitted.append(runtime.submit_job(code="AAAA1111", skill_code="first"))
        except BaseException as exc:  # noqa: BLE001 - include unexpected thread failures
            submitted.append(exc)

    thread = threading.Thread(target=submit_first)
    thread.start()
    try:
        assert entered.wait(2.0)
        with pytest.raises(JobLimitExceeded):
            runtime.submit_job(code="AAAA1111", skill_code="second")
        assert len(jobs) == MAX_JOBS
    finally:
        release.set()
        thread.join(2.0)

    assert not thread.is_alive()
    assert len(submitted) == 1
    entry = submitted[0]
    assert not isinstance(entry, BaseException)
    assert len(runtime._jobs) == MAX_JOBS
    assert runtime.get_job(entry.job_id) is entry


def test_job_limit_releases_reservation_when_submit_fails() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(f"j_{index:03d}", "running")
        jobs.append(job)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    for index in range(MAX_JOBS - 1):
        runtime.submit_job(code="AAAA1111", skill_code=str(index))

    def fail_submit(fn, *args, **kwargs):
        raise SkillConnectError("submit failed", code="SUBMIT_FAILED")

    backend.submit_factory = fail_submit
    with pytest.raises(SkillConnectError) as excinfo:
        runtime.submit_job(code="AAAA1111", skill_code="fails")
    assert excinfo.value.code == "SUBMIT_FAILED"
    assert runtime._pending_jobs == 0
    assert len(jobs) == MAX_JOBS - 1

    backend.submit_factory = make_job
    entry = runtime.submit_job(code="AAAA1111", skill_code="retry")
    assert runtime._pending_jobs == 0
    assert len(runtime._jobs) == MAX_JOBS
    assert runtime.get_job(entry.job_id) is entry


def test_close_closes_owned_clients_and_instances() -> None:
    backend = FakeBackend()
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    _, client = runtime.profile_client()
    _, _, _, exec_instance = runtime.exec_instance(code="AAAA1111")
    _, _, _, probe_instance = runtime.probe_instance(code="AAAA1111")

    runtime.close()
    runtime.close()

    assert client.closed is True
    assert exec_instance.closed is True
    assert probe_instance.closed is True
    assert all(item.closed for item in backend.clients)
    with pytest.raises(SkillConnectError) as excinfo:
        runtime.profile_client()
    assert excinfo.value.code == "CLIENT_CLOSED"
