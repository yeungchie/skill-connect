"""Client-side background jobs."""

from __future__ import annotations

import math
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..errors import JobClosed, JobRunning


@dataclass(frozen=True)
class JobStatus:
    """Immutable snapshot of a background job."""

    job_id: str
    state: str
    done: bool
    started_at: float
    finished_at: float | None = None
    duration_ms: int | None = None
    error_type: str | None = None
    error_code: str | None = None
    error_message: str | None = None


def _validate_wait_timeout(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a non-negative finite number or None")
    value = float(timeout)
    if not math.isfinite(value) or value < 0:
        raise ValueError("timeout must be a non-negative finite number or None")
    return value


class Job:
    """Handle for a callable running in a daemon worker thread.

    A job is local to the Python process. It does not create a new connection
    or change the session/Instance used by the callable.
    """

    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        if not callable(fn):
            raise TypeError("fn must be callable")
        self.job_id = "j_" + secrets.token_hex(8)
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._state = "running"
        self._value: Any = None
        self._exception: BaseException | None = None
        self._traceback: Any = None
        self._started_at = time.time()
        self._started_mono = time.monotonic()
        self._finished_at: float | None = None
        self._duration_ms: int | None = None
        self._error_type: str | None = None
        self._error_code: str | None = None
        self._error_message: str | None = None
        thread = threading.Thread(
            target=self._run,
            args=(fn, args, kwargs),
            name=f"skill-connect-{self.job_id}",
            daemon=True,
        )
        thread.start()

    def _run(
        self,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> None:
        try:
            value = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - report the worker failure to the caller
            finished_at = time.time()
            duration_ms = max(0, int((time.monotonic() - self._started_mono) * 1000))
            try:
                raw_code = getattr(exc, "code", None)
            except BaseException:
                raw_code = None
            try:
                error_message = str(exc)
            except BaseException:
                error_message = f"<unprintable {type(exc).__name__}>"
            with self._lock:
                self._state = "failed"
                self._exception = exc
                self._traceback = exc.__traceback__
                self._finished_at = finished_at
                self._duration_ms = duration_ms
                self._error_type = type(exc).__name__
                self._error_code = raw_code if isinstance(raw_code, str) else None
                self._error_message = error_message
                self._done.set()
        else:
            finished_at = time.time()
            duration_ms = max(0, int((time.monotonic() - self._started_mono) * 1000))
            with self._lock:
                self._state = "finished"
                self._value = value
                self._finished_at = finished_at
                self._duration_ms = duration_ms
                self._done.set()

    def status(self) -> JobStatus:
        """Return a thread-safe snapshot of the job state."""

        with self._lock:
            return JobStatus(
                job_id=self.job_id,
                state=self._state,
                done=self._state != "running",
                started_at=self._started_at,
                finished_at=self._finished_at,
                duration_ms=self._duration_ms,
                error_type=self._error_type,
                error_code=self._error_code,
                error_message=self._error_message,
            )

    def wait(self, timeout: float | None = None) -> bool:
        """Wait up to ``timeout`` seconds; return whether the job is done."""

        value = _validate_wait_timeout(timeout)
        return self._done.wait(value)

    def result(self, timeout: float | None = None) -> Any:
        """Return the job's return value, or re-raise the exception it raised.

        ``timeout`` only limits how long this call waits; it never cancels the
        background work.
        """

        value = _validate_wait_timeout(timeout)
        if not self._done.wait(value):
            raise TimeoutError(f"job {self.job_id} is still running")
        with self._lock:
            if self._state == "closed":
                raise JobClosed(f"job {self.job_id} is closed")
            if self._state == "failed":
                exc = self._exception
                if exc is None:
                    raise RuntimeError(f"job {self.job_id} failed without an exception")
                raise exc.with_traceback(self._traceback)
            return self._value

    def close(self) -> None:
        """Release a finished job's result and exception.

        Running jobs cannot be cancelled; closing one raises ``JobRunning``.
        """

        with self._lock:
            if self._state == "running":
                raise JobRunning(
                    f"job {self.job_id} is still running; it cannot be cancelled or closed"
                )
            if self._state == "closed":
                return
            self._value = None
            self._exception = None
            self._traceback = None
            self._state = "closed"

    def __repr__(self) -> str:
        with self._lock:
            state = self._state
        return f"Job(job_id={self.job_id!r}, state={state!r})"
