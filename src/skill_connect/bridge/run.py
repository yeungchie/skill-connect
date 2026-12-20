"""Bridge-side command execution for ``Client.run``."""

import contextlib
import locale
import math
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, BinaryIO, cast

from .. import _run, protocol, server_log
from ..errors import FrameTooLarge, WireError


def _log_code_enabled(value: Any) -> bool:
    if value is not None:
        return bool(value)
    env = os.environ.get("SKILL_CONNECT_LOG_CODE", "1").strip().lower()
    return env not in {"0", "false", "no", "off"}


def _text_fields(name: str, value: str) -> dict[str, Any]:
    clipped = server_log.clip_text(value)
    fields: dict[str, Any] = {
        name: clipped["text"],
        f"{name}_len": clipped["len"],
        f"{name}_sha256": clipped["sha256"],
        f"{name}_truncated": clipped["truncated"],
    }
    if clipped["truncated"]:
        fields["truncated"] = True
    return fields


def _command_text(args: Any) -> str:
    if isinstance(args, str):
        return args
    return repr(args)


def _os_error_details(exc: BaseException) -> dict[str, Any]:
    errno = getattr(exc, "errno", None)
    filename = getattr(exc, "filename", None)
    return {
        "kind": type(exc).__name__,
        "errno": errno,
        "filename": os.fsdecode(filename) if isinstance(filename, (str, bytes)) else None,
        "strerror": getattr(exc, "strerror", None),
        "message": str(exc),
    }


def _terminate_process(proc: subprocess.Popen[Any]) -> None:
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


@dataclass
class _RunSpec:
    args: str | bytes | list[str | bytes]
    shell: bool
    timeout: float | None
    cwd: str | bytes | None
    env: dict[str, str] | None


@dataclass
class _PendingRun:
    spec: _RunSpec
    expected: int
    file: BinaryIO
    received: int = 0
    seq: int = 0


@dataclass
class _RunJob:
    request_id: str
    spec: _RunSpec
    input_file: BinaryIO | None
    proc: subprocess.Popen[Any] | None = None


class RunService:
    """Execute Client.run requests without involving the Agent or CIW."""

    def __init__(
        self,
        emit: Callable[[dict[str, Any]], None],
        *,
        logger: server_log.Logger | None = None,
        log_code: bool | None = None,
    ) -> None:
        self.emit = emit
        self.log = logger
        self.log_code = _log_code_enabled(log_code)
        self.encoding = locale.getpreferredencoding(False)
        self.inline = protocol.DEFAULT_INLINE_BUDGET
        self.chunk = protocol.DEFAULT_CHUNK_SIZE
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._closed = False
        self._pending: dict[str, _PendingRun] = {}
        self._jobs: dict[str, _RunJob] = {}

    def configure(self, *, inline: int, chunk: int) -> None:
        self.inline = protocol.clamp_inline_budget(inline)
        self.chunk = protocol.clamp_chunk_size(chunk)

    def handle(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == protocol.RUN:
            self._accept_run(message)
        elif kind == protocol.RUN_INPUT:
            self._accept_input(message)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            pending = list(self._pending.values())
            self._pending.clear()
            jobs = list(self._jobs.values())
        for item in pending:
            with contextlib.suppress(OSError):
                item.file.close()
        for job in jobs:
            proc = job.proc
            if proc is not None and proc.poll() is None:
                _terminate_process(proc)

    def _emit(self, frame: dict[str, Any]) -> bool:
        if self._closed:
            return False
        try:
            self.emit(frame)
            return True
        except (OSError, FrameTooLarge, WireError):
            return False

    def _error(
        self,
        request_id: str | None,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        error: dict[str, Any] = {
            "code": code,
            "message": message,
            "repr": message,
            "retryable": False,
        }
        if details:
            error["details"] = details
        self._emit(
            {
                "type": protocol.ERROR,
                "request_id": request_id,
                "status": protocol.STATUS_ERROR,
                "error": error,
            }
        )

    def _event(self, event: str, level: str = "info", **fields: Any) -> None:
        if self.log is None:
            return
        with self._log_lock:
            self.log.event(event, level=level, **fields)

    def _parse_spec(self, message: dict[str, Any]) -> _RunSpec:
        args = _run.unwire_args(message.get("args"))
        shell_value = message.get("shell", False)
        if not isinstance(shell_value, bool):
            raise TypeError("shell must be a boolean")
        cwd = _run.unwire_cwd(message.get("cwd"))
        raw_env = message.get("env")
        env: dict[str, str] | None
        if raw_env is None:
            env = None
        else:
            if not isinstance(raw_env, dict):
                raise TypeError("env must be an object")
            if any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in raw_env.items()
            ):
                raise TypeError("env keys and values must be strings")
            env = dict(raw_env)
        raw_timeout = message.get("timeout")
        if raw_timeout is None:
            timeout = None
        else:
            if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
                raise TypeError("timeout must be a number or null")
            timeout = float(raw_timeout)
            if not math.isfinite(timeout):
                raise ValueError("timeout must be finite")
        return _RunSpec(
            args=args,
            shell=shell_value,
            timeout=timeout,
            cwd=cwd,
            env=env,
        )

    def _accept_run(self, message: dict[str, Any]) -> None:
        raw_id = message.get("request_id")
        request_id = raw_id if isinstance(raw_id, str) and raw_id else None
        if request_id is None:
            self._error(None, "PROTOCOL_ERROR", "RUN frame has no request_id")
            return
        try:
            spec = self._parse_spec(message)
        except (TypeError, ValueError) as exc:
            self._error(request_id, "PROTOCOL_ERROR", f"invalid RUN request: {exc}")
            return
        input_size = message.get("input_size")
        if input_size is None:
            self._start_job(request_id, spec, None)
            return
        if isinstance(input_size, bool) or not isinstance(input_size, int) or input_size < 0:
            self._error(request_id, "PROTOCOL_ERROR", "input_size must be a non-negative integer")
            return
        try:
            input_file = cast(
                "BinaryIO",
                tempfile.TemporaryFile(  # noqa: SIM115 - owned by pending/worker
                    prefix="skill-connect-run-in-"
                ),
            )
        except OSError as exc:
            self._error(
                request_id,
                "RUN_START_FAILED",
                str(exc),
                details=_os_error_details(exc),
            )
            return
        if input_size == 0:
            input_file.seek(0)
            self._start_job(request_id, spec, input_file)
            return
        created = False
        with self._lock:
            if self._closed:
                with contextlib.suppress(OSError):
                    input_file.close()
                return
            if request_id in self._pending or request_id in self._jobs:
                with contextlib.suppress(OSError):
                    input_file.close()
                duplicate = True
            else:
                duplicate = False
                self._pending[request_id] = _PendingRun(
                    spec=spec,
                    expected=input_size,
                    file=input_file,
                )
                created = True
        if duplicate:
            self._error(request_id, "PROTOCOL_ERROR", "duplicate RUN request_id")
            return
        if created:
            self._emit(
                {
                    "type": protocol.RUN_READY,
                    "request_id": request_id,
                }
            )

    def _accept_input(self, message: dict[str, Any]) -> None:
        raw_id = message.get("request_id")
        request_id = raw_id if isinstance(raw_id, str) and raw_id else None
        if request_id is None:
            self._error(None, "PROTOCOL_ERROR", "RUN_INPUT frame has no request_id")
            return
        with self._lock:
            pending = self._pending.get(request_id)
        if pending is None:
            # 请求已被拒绝、超时或清理时，忽略仍在途的输入块，避免逐块刷错误响应。
            return
        try:
            seq = message.get("seq")
            if isinstance(seq, bool) or not isinstance(seq, int) or seq != pending.seq:
                raise ValueError("RUN_INPUT sequence mismatch")
            data = _run.decode_bytes(message.get("data"))
            if pending.received + len(data) > pending.expected:
                raise ValueError("RUN_INPUT exceeds declared input_size")
            pending.file.write(data)
        except (OSError, ValueError) as exc:
            with self._lock:
                self._pending.pop(request_id, None)
            with contextlib.suppress(OSError):
                pending.file.close()
            self._error(
                request_id,
                "RUN_START_FAILED" if isinstance(exc, OSError) else "PROTOCOL_ERROR",
                str(exc),
                details=_os_error_details(exc) if isinstance(exc, OSError) else None,
            )
            return
        pending.received += len(data)
        pending.seq += 1
        if pending.received != pending.expected:
            return
        with self._lock:
            if self._pending.pop(request_id, None) is not pending:
                return
        pending.file.seek(0)
        self._start_job(request_id, pending.spec, pending.file)

    def _start_job(
        self,
        request_id: str,
        spec: _RunSpec,
        input_file: BinaryIO | None,
    ) -> None:
        job = _RunJob(request_id=request_id, spec=spec, input_file=input_file)
        with self._lock:
            if self._closed:
                if input_file is not None:
                    with contextlib.suppress(OSError):
                        input_file.close()
                return
            if request_id in self._pending or request_id in self._jobs:
                if input_file is not None:
                    with contextlib.suppress(OSError):
                        input_file.close()
                duplicate = True
            else:
                duplicate = False
                self._jobs[request_id] = job
        if duplicate:
            self._error(request_id, "PROTOCOL_ERROR", "duplicate RUN request_id")
            return
        thread = threading.Thread(
            target=self._execute,
            args=(job,),
            name=f"run-{request_id}",
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError as exc:
            with self._lock:
                self._jobs.pop(request_id, None)
            if input_file is not None:
                with contextlib.suppress(OSError):
                    input_file.close()
            self._error(
                request_id,
                "RUN_START_FAILED",
                str(exc),
                details={"kind": type(exc).__name__, "message": str(exc)},
            )

    def _execute(self, job: _RunJob) -> None:
        out_file: BinaryIO | None = None
        err_file: BinaryIO | None = None
        proc: subprocess.Popen[Any] | None = None
        started = time.monotonic()
        try:
            if self._closed:
                return
            try:
                out_file = cast(
                    "BinaryIO",
                    tempfile.TemporaryFile(  # noqa: SIM115 - closed in finally
                        prefix="skill-connect-run-out-"
                    ),
                )
                err_file = cast(
                    "BinaryIO",
                    tempfile.TemporaryFile(  # noqa: SIM115 - closed in finally
                        prefix="skill-connect-run-err-"
                    ),
                )
            except OSError as exc:
                self._error(
                    job.request_id,
                    "RUN_START_FAILED",
                    str(exc),
                    details=_os_error_details(exc),
                )
                return
            kwargs: dict[str, Any] = {
                "shell": job.spec.shell,
                "stdin": job.input_file if job.input_file is not None else subprocess.DEVNULL,
                "stdout": out_file,
                "stderr": err_file,
                "cwd": job.spec.cwd,
                "env": job.spec.env,
            }
            if os.name == "posix":
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(job.spec.args, **kwargs)
            except OSError as exc:
                self._error(
                    job.request_id,
                    "RUN_START_FAILED",
                    str(exc),
                    details=_os_error_details(exc),
                )
                return
            except (IndexError, TypeError, ValueError) as exc:
                self._error(
                    job.request_id,
                    "RUN_START_FAILED",
                    str(exc),
                    details={"kind": type(exc).__name__, "message": str(exc)},
                )
                return
            assert proc is not None
            assert out_file is not None and err_file is not None
            job.proc = proc
            if self._closed:
                _terminate_process(proc)
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
                return
            start_fields: dict[str, Any] = {
                "request_id": job.request_id,
                "shell": job.spec.shell,
                "pid": proc.pid,
                "timeout": job.spec.timeout,
                "input_bytes": (
                    os.fstat(job.input_file.fileno()).st_size if job.input_file is not None else 0
                ),
            }
            if self.log_code:
                start_fields.update(_text_fields("command", _command_text(job.spec.args)))
            self._event("event_bridge_run_start", **start_fields)
            timed_out = False
            try:
                returncode = proc.wait(timeout=job.spec.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process(proc)
                try:
                    returncode = proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        proc.wait(timeout=1.0)
                    returncode = proc.returncode if proc.returncode is not None else -1
            if self._closed:
                return
            out_file.seek(0, os.SEEK_END)
            out_size = out_file.tell()
            out_file.seek(0)
            err_file.seek(0, os.SEEK_END)
            err_size = err_file.tell()
            err_file.seek(0)
            duration_ms = int((time.monotonic() - started) * 1000)
            self._event(
                "event_bridge_run_finish",
                request_id=job.request_id,
                returncode=returncode,
                timed_out=timed_out,
                duration_ms=duration_ms,
                stdout_bytes=out_size,
                stderr_bytes=err_size,
            )
            self._send_result(
                request_id=job.request_id,
                returncode=returncode,
                timed_out=timed_out,
                out_file=out_file,
                out_size=out_size,
                err_file=err_file,
                err_size=err_size,
            )
        except Exception as exc:  # noqa: BLE001 - worker must always answer
            if proc is not None and proc.poll() is None:
                _terminate_process(proc)
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
            self._error(
                job.request_id,
                "RUN_FAILED",
                str(exc),
                details=_os_error_details(exc),
            )
        finally:
            with self._lock:
                self._jobs.pop(job.request_id, None)
            for stream in (out_file, err_file, job.input_file):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()

    def _send_result(
        self,
        *,
        request_id: str,
        returncode: int,
        timed_out: bool,
        out_file: BinaryIO,
        out_size: int,
        err_file: BinaryIO,
        err_size: int,
    ) -> None:
        metadata = {
            "returncode": returncode,
            "timed_out": timed_out,
            "encoding": self.encoding,
        }
        inline_limit = min(
            self.inline,
            (protocol.DEFAULT_MAX_FRAME - 16 * 1024) * 3 // 4,
        )
        if out_size + err_size <= inline_limit:
            out_data = out_file.read(out_size)
            err_data = err_file.read(err_size)
            self._emit(
                {
                    "type": protocol.RUN_RESULT,
                    "request_id": request_id,
                    **metadata,
                    "stdout": _run.encode_bytes(out_data),
                    "stderr": _run.encode_bytes(err_data),
                }
            )
            return
        begin = {
            "type": protocol.RUN_BEGIN,
            "request_id": request_id,
            **metadata,
            "stdout_size": out_size,
            "stderr_size": err_size,
        }
        if not self._emit(begin):
            return
        chunk_size = max(
            protocol.MIN_CHUNK_SIZE,
            min(self.chunk, protocol.MAX_CHUNK_SIZE),
        )
        chunks = 0
        for stream_name, stream, size in (
            ("stdout", out_file, out_size),
            ("stderr", err_file, err_size),
        ):
            if size == 0:
                continue
            seq = 0
            remaining = size
            while remaining > 0:
                piece = stream.read(min(chunk_size, remaining))
                if not piece:
                    break
                remaining -= len(piece)
                frame = {
                    "type": protocol.RUN_CHUNK,
                    "request_id": request_id,
                    "stream": stream_name,
                    "seq": seq,
                    "data": _run.encode_bytes(piece),
                }
                if not self._emit(frame):
                    return
                seq += 1
                chunks += 1
        self._emit(
            {
                "type": protocol.RUN_END,
                "request_id": request_id,
                "chunks": chunks,
            }
        )
