from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from skill_connect import BusyStatus, Result, SessionInfo
from skill_connect.errors import (
    AmbiguousInstance,
    InstanceNotFound,
    SkillConnectError,
)
from skill_connect.job import Job
from skill_connect.mcp.runtime import JobNotFound, McpRuntime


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


def test_job_limit_keeps_new_job_when_all_previous_running() -> None:
    backend = FakeBackend()
    jobs: list[ControlledJob] = []

    def make_job(fn, *args, **kwargs) -> ControlledJob:
        index = len(jobs)
        job = ControlledJob(
            f"j_{index:03d}",
            "finished" if index == 256 else "running",
        )
        jobs.append(job)
        return job

    backend.submit_factory = make_job
    runtime = McpRuntime(default_profile="dev", client_factory=backend.factory)
    entries = [runtime.submit_job(code="AAAA1111", skill_code=str(index)) for index in range(257)]

    assert len(runtime._jobs) == 257
    assert runtime.get_job("j_256") is entries[-1]
    assert all(job.close_calls == 0 for job in jobs)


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
