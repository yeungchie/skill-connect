"""Client, instance, job and target management for the optional MCP adapter."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable

from .._internal.runtime import normalize_code
from ..client import config as client_config
from ..errors import (
    AmbiguousInstance,
    InstanceNotFound,
    SkillConnectError,
)

MAX_JOBS = 256


class JobNotFound(SkillConnectError):
    code = "JOB_NOT_FOUND"


class JobLimitExceeded(SkillConnectError):
    code = "JOB_LIMIT"
    retryable = True


@dataclass
class JobEntry:
    job_id: str
    profile: str
    code: str
    job: Any
    created_at: float


class McpRuntime:
    """Hold MCP-owned connections without changing skill-connect core semantics.

    Discovery uses one client per profile. Execution and probe operations each
    use their own client per ``(profile, instance code)`` so that a long-running
    ``skill_exec`` / job holding the execution instance's lock cannot block
    ``instance_busy`` or ``query_request`` on the same instance.
    """

    def __init__(
        self,
        *,
        config_path: str | os.PathLike[str] | None = None,
        default_profile: str | None = None,
        client_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config_path = os.fspath(config_path) if config_path is not None else None
        self._default_profile = default_profile
        self._client_factory = client_factory
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._key_locks: dict[Any, threading.Lock] = {}
        self._profile_clients: dict[str, Any] = {}
        self._exec_clients: dict[tuple[str, str], Any] = {}
        self._exec_instances: dict[tuple[str, str], Any] = {}
        self._probe_clients: dict[tuple[str, str], Any] = {}
        self._probe_instances: dict[tuple[str, str], Any] = {}
        self._x11_sessions: dict[tuple[str, str], Any] = {}
        self._jobs: OrderedDict[str, JobEntry] = OrderedDict()
        self._pending_jobs = 0
        self._closed = False

    # ---------- configuration and target resolution ----------

    def effective_profile(self, profile: str | None = None) -> str:
        if profile is not None:
            if not isinstance(profile, str) or not profile:
                raise SkillConnectError(
                    "profile must be a non-empty string", code="INVALID_ARGUMENT"
                )
            return profile
        if self._default_profile:
            return self._default_profile
        path = client_config.config_path(self._config_path)
        if path is None:
            raise SkillConnectError(
                "skill-connect.toml not found; pass --config or set SKILL_CONNECT_CONFIG, "
                "or run skill-connect init .",
                code="CONFIG_NOT_FOUND",
            )
        config = client_config.read_config(path)
        current = config.get("current")
        name = current.get("profile") if isinstance(current, dict) else None
        if not isinstance(name, str) or not name:
            raise SkillConnectError(
                "no profile selected in skill-connect.toml; "
                "run skill-connect config profile use <name> or pass profile",
                code="PROFILE_NOT_SELECTED",
            )
        return name

    def _make_client(self, profile: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(profile)
        return client_config.load_client(self._config_path, profile=profile)

    def _ensure_open(self) -> None:
        if self._closed:
            raise SkillConnectError("MCP runtime is closed", code="CLIENT_CLOSED")

    def _key_lock(self, key: Any) -> threading.Lock:
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def profile_client(self, profile: str | None = None) -> tuple[str, Any]:
        effective = self.effective_profile(profile)
        lock = self._key_lock(("profile", effective))
        with lock:
            with self._lock:
                self._ensure_open()
                cached = self._profile_clients.get(effective)
            if cached is not None:
                return effective, cached
            client = self._make_client(effective)
            with self._lock:
                self._profile_clients[effective] = client
            return effective, client

    def resolve_target(
        self,
        profile: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
    ) -> tuple[str, str]:
        if (code is None) == (label is None):
            raise SkillConnectError(
                "exactly one of 'code' or 'label' is required",
                code="INVALID_ARGUMENT",
            )
        effective = self.effective_profile(profile)
        if code is not None:
            if not isinstance(code, str):
                raise SkillConnectError("code must be a string", code="INVALID_ARGUMENT")
            normalized = normalize_code(code)
            if not normalized:
                raise SkillConnectError("instance code must not be empty", code="INVALID_ARGUMENT")
            return effective, normalized
        if not isinstance(label, str):
            raise SkillConnectError("label must be a string", code="INVALID_ARGUMENT")
        _, client = self.profile_client(effective)
        matches = [item for item in client.sessions if getattr(item, "label", "") == label]
        if not matches:
            raise InstanceNotFound(f"no live instance matched label {label!r}")
        if len(matches) > 1:
            codes = ", ".join(str(getattr(item, "code", "")) for item in matches)
            raise AmbiguousInstance(
                f"{len(matches)} instances share label {label!r}; use the code ({codes})"
            )
        return effective, normalize_code(str(matches[0].code))

    # ---------- instance/client pools ----------

    def _instance(
        self,
        kind: str,
        profile: str | None,
        *,
        code: str | None,
        label: str | None,
    ) -> tuple[str, str, Any, Any]:
        effective, resolved_code = self.resolve_target(profile, code=code, label=label)
        key = (effective, resolved_code)
        lock = self._key_lock((kind, key))
        with lock:
            with self._lock:
                self._ensure_open()
                if kind == "exec":
                    instance = self._exec_instances.get(key)
                    client = self._exec_clients.get(key)
                else:
                    instance = self._probe_instances.get(key)
                    client = self._probe_clients.get(key)
            if instance is not None and not getattr(instance, "_closed", False):
                return effective, resolved_code, client, instance
            client = self._make_client(effective)
            instance_timeout = 15.0 if kind == "probe" else None
            try:
                instance = client.instance(resolved_code, lazy_init=True, timeout=instance_timeout)
            except BaseException:
                with contextlib.suppress(Exception):
                    client.close()
                raise
            previous_client = None
            with self._lock:
                if kind == "exec":
                    previous_client = self._exec_clients.get(key)
                    self._exec_clients[key] = client
                    self._exec_instances[key] = instance
                else:
                    previous_client = self._probe_clients.get(key)
                    self._probe_clients[key] = client
                    self._probe_instances[key] = instance
            if previous_client is not None and previous_client is not client:
                with contextlib.suppress(Exception):
                    previous_client.close()
            return effective, resolved_code, client, instance

    def exec_instance(
        self,
        profile: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
    ) -> tuple[str, str, Any, Any]:
        return self._instance("exec", profile, code=code, label=label)

    def probe_instance(
        self,
        profile: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
    ) -> tuple[str, str, Any, Any]:
        return self._instance("probe", profile, code=code, label=label)

    def x11_session(
        self,
        profile: str | None = None,
        *,
        code: str | None = None,
        label: str | None = None,
    ) -> tuple[str, str, Any]:
        effective, resolved_code = self.resolve_target(profile, code=code, label=label)
        key = (effective, resolved_code)
        lock = self._key_lock(("x11", key))
        with lock:
            with self._lock:
                self._ensure_open()
                cached = self._x11_sessions.get(key)
            if cached is not None:
                return effective, resolved_code, cached
            _, client = self.profile_client(effective)
            session = client.x11(resolved_code)
            with self._lock:
                self._x11_sessions[key] = session
            return effective, resolved_code, session

    # ---------- background jobs ----------

    def _reserve_job_slot(self) -> None:
        with self._lock:
            self._ensure_open()
            overflow = len(self._jobs) + self._pending_jobs + 1 - MAX_JOBS
            if overflow > 0:
                evictable = sum(
                    1 for entry in self._jobs.values() if entry.job.status().state != "running"
                )
                if evictable < overflow:
                    running = len(self._jobs) - evictable
                    raise JobLimitExceeded(
                        f"MCP job limit reached: {running + self._pending_jobs} active jobs "
                        f"(limit {MAX_JOBS}); wait for a job to finish",
                        details={
                            "limit": MAX_JOBS,
                            "running": running,
                            "pending": self._pending_jobs,
                        },
                    )
            self._pending_jobs += 1

    def submit_job(
        self,
        *,
        profile: str | None = None,
        code: str | None = None,
        label: str | None = None,
        skill_code: str,
        timeout: float | None = None,
    ) -> JobEntry:
        effective, resolved_code, client, instance = self.exec_instance(
            profile, code=code, label=label
        )
        self._reserve_job_slot()
        reserved = True
        try:
            created_at = float(self._clock())
            job = client.submit(instance.exec, skill_code, timeout=timeout)
            entry = JobEntry(
                job_id=str(job.job_id),
                profile=effective,
                code=resolved_code,
                job=job,
                created_at=created_at,
            )
            with self._lock:
                previous = list(self._jobs.items())
                self._jobs[entry.job_id] = entry
                self._pending_jobs -= 1
                reserved = False
                evicted: list[Any] = []
                for oldest_id, oldest in previous:
                    if len(self._jobs) <= MAX_JOBS:
                        break
                    if oldest.job.status().state == "running":
                        continue
                    self._jobs.pop(oldest_id)
                    evicted.append(oldest.job)
        except BaseException:
            if reserved:
                with self._lock:
                    self._pending_jobs -= 1
            raise
        for evicted_job in evicted:
            with contextlib.suppress(Exception):
                evicted_job.close()
        return entry

    def get_job(self, job_id: str) -> JobEntry:
        if not isinstance(job_id, str) or not job_id:
            raise SkillConnectError("job_id must be a non-empty string", code="INVALID_ARGUMENT")
        with self._lock:
            entry = self._jobs.get(job_id)
        if entry is None:
            raise JobNotFound(f"job not found: {job_id}")
        return entry

    # ---------- lifecycle ----------

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            clients = list(self._profile_clients.values())
            clients.extend(self._exec_clients.values())
            clients.extend(self._probe_clients.values())
            instances = list(self._exec_instances.values())
            instances.extend(self._probe_instances.values())
            x11_sessions = list(self._x11_sessions.values())
            seen_clients: dict[int, Any] = {}
            for client in clients:
                seen_clients.setdefault(id(client), client)
            self._profile_clients.clear()
            self._exec_clients.clear()
            self._exec_instances.clear()
            self._probe_clients.clear()
            self._probe_instances.clear()
            self._x11_sessions.clear()
        for instance in instances:
            with contextlib.suppress(Exception):
                instance.close()
        for session in x11_sessions:
            close = getattr(session, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
        for client in seen_clients.values():
            with contextlib.suppress(Exception):
                client.close()

    def __enter__(self) -> McpRuntime:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
