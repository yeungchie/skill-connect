"""无头 CIW 的固定脚本注入、进程启动、就绪等待与清理。"""

from __future__ import annotations

import contextlib
import math
import os
import posixpath
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from .._internal import jsoncodec
from .._internal.runtime import normalize_code
from ..errors import ClientClosed, SkillConnectError, SkillTimeout, TransportError
from ..server import config as server_config
from ..server.config import (
    DEFAULT_GUI_SCREEN,
    ENV_CODE,
    ENV_GUI_COMMAND,
    ENV_LABEL,
    ENV_LOG_CODE,
    ENV_LOG_DIR,
    ENV_LOG_LEVEL,
    ENV_LOG_MAX_BYTES,
    ENV_ORIGIN,
    ENV_PREFIX,
    ENV_RUNTIME,
    ENV_SCRIPT_NAME,
    HEADLESS_GUI_SCRIPT_NAME,
    HEADLESS_SCRIPT_NAME,
    VIRTUAL_GUI_LAUNCHER_NAME,
)
from .instance import _validate_exit_timeout
from .instance import _validate_timeout as _validate_instance_timeout

if TYPE_CHECKING:
    from .core import Client
    from .instance import Instance
    from .result import SessionInfo

_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_CODE_PATTERN = re.compile(r"^[A-Za-z0-9]{4,16}$")
_LOG_LEVELS = ("debug", "info", "warning", "error", "off")
_POLL_INTERVAL = 0.1
_LIVENESS_INTERVAL = 1.0
_LOG_TAIL_LIMIT = 8192


@dataclass(frozen=True)
class _GuiLaunchOptions:
    screen: str
    window_manager: str | None
    display: int | None


_REMOTE_LAUNCH_SCRIPT = r"""
import os, shlex, shutil, subprocess, sys, tempfile

try:
    from skill_connect._internal import jsoncodec as json
except ImportError:
    import json

template = sys.argv[1]
extra_env = json.loads(sys.argv[2])
cwd = sys.argv[3] or None
server_home = sys.argv[4] or os.environ.get("SKILL_CONNECT_TEST_SERVER_HOME") or ""
server_runtime = sys.argv[5] if len(sys.argv) > 5 else ""
script_name = extra_env.get("SKILL_CONNECT_HEADLESS_SCRIPT_NAME") or "headless.il"
if os.path.basename(script_name) != script_name:
    raise SystemExit("invalid headless script name: %s" % script_name)
if server_home:
    script_path = os.path.join(server_home, "server", "skill", script_name)
else:
    script_path = os.path.expanduser("~/.skill-connect/server/skill/" + script_name)
if not os.path.isfile(script_path):
    raise SystemExit(
        "headless script not found: %s (re-run skill-connect-server install)" % script_path
    )
rendered = template.replace("{script}", shlex.quote(script_path))
env = os.environ.copy()
for key in list(env):
    if key.startswith("SKILL_CONNECT_HEADLESS_"):
        del env[key]
for key, value in extra_env.items():
    env[str(key)] = str(value)
requested_runtime = env.get("SKILL_CONNECT_HEADLESS_RUNTIME", "")
if requested_runtime:
    candidate = os.path.expanduser(requested_runtime)
    if not os.path.isabs(candidate):
        candidate = os.path.join(cwd or os.getcwd(), candidate)
    candidate = os.path.abspath(candidate)
    if server_runtime and os.path.realpath(candidate) != os.path.realpath(server_runtime):
        raise SystemExit(
            "headless runtime %s does not match bridge runtime %s; "
            "omit runtime or use the same path" % (requested_runtime, server_runtime)
        )
    # 提前固定为绝对路径，避免模板内 cd 后 Start 按另一个 cwd 解析 runtime。
    env["SKILL_CONNECT_HEADLESS_RUNTIME"] = candidate
try:
    log_dir = tempfile.mkdtemp(prefix="skill-connect-headless-")
except OSError as exc:
    raise SystemExit(str(exc)) from None
try:
    os.chmod(log_dir, 0o700)
    log_path = os.path.join(log_dir, "headless.log")
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    log = os.fdopen(fd, "ab", buffering=0)
    try:
        proc = subprocess.Popen(
            ["/bin/sh", "-c", rendered],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
        )
    finally:
        try:
            log.close()
        except OSError:
            pass
except OSError as exc:
    shutil.rmtree(log_dir, ignore_errors=True)
    raise SystemExit(str(exc)) from None
except BaseException:
    shutil.rmtree(log_dir, ignore_errors=True)
    raise
try:
    text = open("/proc/%d/stat" % proc.pid, encoding="ascii", errors="replace").read()
    ticks = int(text.rsplit(")", 1)[1].split()[19])
except Exception:
    ticks = None
print(
    json.dumps(
        {
            "pid": proc.pid,
            # 继承 Bridge.run 给启动器建立的进程组：启动器超时被杀时，
            # 同组的 headless 子进程也会一起回收。
            "pgid": os.getpgrp(),
            "start_ticks": ticks,
            "log_path": log_path,
            "log_dir": log_dir,
        }
    ),
    flush=True,
)
"""

_REMOTE_TERMINATE_SCRIPT = r"""
import os, signal, sys, time

pid = int(sys.argv[1])
pgid = int(sys.argv[2])
grace = float(sys.argv[3])
expected = sys.argv[4]
expected = int(expected) if expected else None

def stat_info(process_id):
    try:
        text = open("/proc/%d/stat" % process_id, encoding="ascii", errors="replace").read()
    except OSError:
        return None
    try:
        tail = text.rsplit(")", 1)[1].split()
        return tail[0], int(tail[2]), int(tail[19])
    except (IndexError, ValueError):
        return None

def group_has_live_process():
    try:
        names = os.listdir("/proc")
    except OSError:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    for name in names:
        if not name.isdigit():
            continue
        info = stat_info(int(name))
        if info is None:
            continue
        state, process_group, _ = info
        if process_group == pgid and state not in ("Z", "X", "x"):
            return True
    return False

def target_alive():
    info = stat_info(pid)
    if info is not None:
        state, _, ticks = info
        if expected is not None and ticks != expected:
            return False
        if state not in ("Z", "X", "x"):
            return True
    # 组长先退出时，同进程组里可能仍有子进程；按 pgrp 继续查真实存活成员。
    return group_has_live_process()

if target_alive():
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and target_alive():
        time.sleep(0.05)
if target_alive():
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and target_alive():
        time.sleep(0.05)
"""

_REMOTE_CLEANUP_SCRIPT = r"""
import os, sys

log_dir = sys.argv[1]
if not os.path.basename(log_dir).startswith("skill-connect-headless-"):
    raise SystemExit(0)
try:
    os.remove(os.path.join(log_dir, "headless.log"))
except OSError:
    pass
try:
    os.rmdir(log_dir)
except OSError:
    pass
"""


@dataclass
class _LocalHeadlessProcess:
    proc: subprocess.Popen[Any]
    pid: int
    pgid: int
    log_path: Path
    log_dir: Path

    def alive(self, client: Client) -> bool:
        return self.proc.poll() is None

    def terminate(self, client: Client, *, grace: float = 3.0) -> None:
        if os.name != "posix":
            if self.proc.poll() is None:
                with contextlib.suppress(OSError):
                    self.proc.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(timeout=grace)
            if self.proc.poll() is None:
                with contextlib.suppress(OSError):
                    self.proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(timeout=1.0)
            return
        if self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pgid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=grace)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pgid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=1.0)

    def read_log_tail(self, client: Client, limit: int = _LOG_TAIL_LIMIT) -> str:
        try:
            with self.log_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - limit))
                data = handle.read()
        except OSError:
            return ""
        return data.decode("utf-8", "replace").rstrip()

    def cleanup(self, client: Client) -> None:
        shutil.rmtree(self.log_dir, ignore_errors=True)


@dataclass
class _RemoteHeadlessProcess:
    pid: int
    pgid: int
    start_ticks: int | None
    log_path: str
    log_dir: str

    def alive(self, client: Client) -> bool:
        try:
            result = client.run(
                [
                    "sh",
                    "-c",
                    'if [ -r "/proc/$1/stat" ]; then\n'
                    '    IFS= read -r line < "/proc/$1/stat" || exit 0\n'
                    '    printf "%s\\n" "${line##*) }"\n'
                    "fi",
                    "skill-connect-headless",
                    str(self.pid),
                ],
                text=True,
                timeout=5.0,
            )
        except subprocess.TimeoutExpired:
            # 探活结果未知时不能判死，交给调用方的启动/清理 deadline 决定。
            return True
        if result.returncode != 0 or not result.stdout.strip():
            return False
        fields = result.stdout.strip().split()
        try:
            state = fields[0]
            ticks = int(fields[19])
        except (IndexError, ValueError):
            return False
        if state in ("Z", "X", "x"):
            return False
        return not (self.start_ticks is not None and ticks != self.start_ticks)

    def terminate(self, client: Client, *, grace: float = 3.0) -> None:
        expected = "" if self.start_ticks is None else str(self.start_ticks)
        _run_remote_python(
            client,
            _REMOTE_TERMINATE_SCRIPT,
            str(self.pid),
            str(self.pgid),
            f"{grace:g}",
            expected,
            timeout=grace + 5.0,
        )

    def read_log_tail(self, client: Client, limit: int = _LOG_TAIL_LIMIT) -> str:
        try:
            result = client.run(
                ["tail", "-c", str(limit), "--", self.log_path],
                text=False,
                timeout=5.0,
            )
        except Exception:
            return ""
        if result.returncode != 0:
            return ""
        data = result.stdout if isinstance(result.stdout, bytes) else str(result.stdout).encode()
        return data.decode("utf-8", "replace").rstrip()

    def cleanup(self, client: Client) -> None:
        _run_remote_python(client, _REMOTE_CLEANUP_SCRIPT, self.log_dir, timeout=5.0)


def _remote_python_argv(client: Client) -> list[str]:
    home = client._server_home
    if home is not None:
        return [posixpath.join(home, "server", "run-python.sh")]
    return [
        "sh",
        "-c",
        'home="${SKILL_CONNECT_TEST_SERVER_HOME:-$HOME/.skill-connect}"; '
        'exec "$home/server/run-python.sh" "$@"',
        "skill-connect-headless",
    ]


def _run_remote_python(
    client: Client,
    script: str,
    *args: str,
    timeout: float,
) -> subprocess.CompletedProcess[Any]:
    argv = _remote_python_argv(client) + ["-c", script, *args]
    return client.run(argv, text=True, timeout=timeout)


def _validate_startup_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("startup_timeout must be a positive finite number")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError("startup_timeout must be a positive finite number")
    return result


def _optional_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string or None")
    return value


def _optional_path(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        raise TypeError(f"{name} must be a path or None")
    try:
        result = os.fspath(value)
    except TypeError as exc:
        raise TypeError(f"{name} must be a path or None") from exc
    if isinstance(result, bytes):
        raise TypeError(f"{name} must be a path or None")
    if not result:
        raise ValueError(f"{name} must not be empty")
    return result


def _resolve_command(client: Client, command: str | None) -> str:
    chosen = command if command is not None else client._headless_command
    if chosen is None:
        raise SkillConnectError(
            "no headless command configured; pass command=... or set profile 'headless_command'"
        )
    chosen = _optional_str(chosen, "command")
    assert chosen is not None
    if not chosen:
        raise ValueError("headless command must not be empty")
    if "{script}" not in chosen:
        raise ValueError("headless command template must contain '{script}'")
    return chosen


def _resolve_gui_command(client: Client, command: str | None) -> str:
    chosen = command if command is not None else client._headless_gui_command
    if chosen is None:
        raise SkillConnectError(
            "no headless GUI command configured; pass command=... or set profile "
            "'headless_gui_command'"
        )
    chosen = _optional_str(chosen, "command")
    assert chosen is not None
    if not chosen.strip():
        raise ValueError("headless GUI command must not be empty")
    return chosen


def _validate_code(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("code must be a string or None")
    bare = value.replace("-", "")
    if not _CODE_PATTERN.fullmatch(bare):
        raise ValueError("code must be 4-16 letters or digits (hyphens allowed)")
    return normalize_code(value)


def _generate_code(existing: set[str]) -> str:
    for _ in range(32):
        candidate = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
        if candidate not in existing:
            return candidate
    raise SkillConnectError("could not generate a unique headless instance code")


def _validate_log_level(value: str | None) -> str | None:
    value = _optional_str(value, "log_level")
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized not in _LOG_LEVELS:
        raise ValueError("log_level must be one of: debug, info, warning, error, off")
    return normalized


def _validate_log_max_bytes(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("log_max_bytes must be a positive integer or None")
    if value <= 0:
        raise ValueError("log_max_bytes must be a positive integer")
    return value


def _validate_log_code(value: bool | None) -> bool | None:
    if value is not None and not isinstance(value, bool):
        raise TypeError("log_code must be a boolean or None")
    return value


def _validate_screen(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("screen must be a string")
    from ..server.virtual_gui import parse_screen

    return parse_screen(value)


def _validate_window_manager(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("window_manager must be a string or None")
    normalized = value.strip()
    if not normalized:
        raise ValueError("window_manager must not be empty")
    return normalized


def _validate_display(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("display must be a non-negative integer or None")
    if value < 0:
        raise ValueError("display must be a non-negative integer")
    return value


def _build_environment(
    code: str,
    *,
    label: str | None,
    runtime: str | None,
    log_dir: str | None,
    log_level: str | None,
    log_max_bytes: int | None,
    log_code: bool | None,
) -> dict[str, str]:
    # 七个键始终写入：省略的可选参数用空串覆盖继承环境，避免被外层同名变量误开启。
    values = {
        ENV_CODE: code,
        ENV_LABEL: label or "",
        ENV_RUNTIME: runtime or "",
        ENV_LOG_DIR: log_dir or "",
        ENV_LOG_LEVEL: log_level or "",
        ENV_LOG_MAX_BYTES: "" if log_max_bytes is None else str(log_max_bytes),
        ENV_LOG_CODE: "" if log_code is None else ("1" if log_code else "0"),
    }
    if log_code is not None:
        # Start 的 t/nil 无法区分“保持服务端配置”和“显式开启”；
        # 同时写 Agent 自身的环境变量，让显式 true/false 压过 config.toml。
        values["SKILL_CONNECT_LOG_CODE"] = "1" if log_code else "0"
    return values


def _local_script_path(script_name: str = HEADLESS_SCRIPT_NAME) -> Path:
    return (server_config.home() / "server" / "skill" / script_name).resolve()


def _local_virtual_gui_path() -> Path:
    return (server_config.home() / "server" / VIRTUAL_GUI_LAUNCHER_NAME).resolve()


def _gui_launcher_template(client: Client, options: _GuiLaunchOptions) -> str:
    if client.is_local:
        wrapper = _local_virtual_gui_path()
        if not wrapper.is_file():
            raise SkillConnectError(
                f"virtual GUI launcher not found: {wrapper}; run skill-connect-server install"
            )
        command = shlex.quote(str(wrapper))
    else:
        home = client._server_home
        if home is not None:
            command = shlex.quote(posixpath.join(home, "server", VIRTUAL_GUI_LAUNCHER_NAME))
        else:
            command = (
                '"${SKILL_CONNECT_TEST_SERVER_HOME:-$HOME/.skill-connect}/server/'
                f'{VIRTUAL_GUI_LAUNCHER_NAME}"'
            )
    parts = [command, "--screen", shlex.quote(options.screen)]
    if options.display is not None:
        parts.extend(["--display", str(options.display)])
    if options.window_manager is not None:
        parts.extend(["--window-manager", shlex.quote(options.window_manager)])
    parts.extend(["--script", "{script}"])
    return " ".join(parts)


def _local_runtime(client: Client, runtime: str | None) -> str:
    actual = Path(os.path.abspath(os.path.expanduser(os.fspath(client._runtime))))
    if runtime is not None:
        wanted = Path(os.path.abspath(os.path.expanduser(runtime)))
        if wanted != actual:
            raise SkillConnectError(
                f"LocalClient runtime is {actual}; headless runtime cannot be {wanted}"
            )
    return str(actual)


def _launch_local(
    template: str,
    script_path: Path,
    env_vars: dict[str, str],
    cwd: str | None,
) -> _LocalHeadlessProcess:
    if not script_path.is_file():
        raise SkillConnectError(
            f"headless script not found: {script_path}; run skill-connect-server install"
        )
    rendered = template.replace("{script}", shlex.quote(str(script_path)))
    try:
        log_dir = Path(tempfile.mkdtemp(prefix="skill-connect-headless-"))
    except OSError as exc:
        raise SkillConnectError(f"cannot start headless process: {exc}") from exc
    log_path = log_dir / "headless.log"
    env = {key: value for key, value in os.environ.items() if not key.startswith(ENV_PREFIX)}
    env.update(env_vars)
    try:
        with contextlib.suppress(OSError):
            log_dir.chmod(0o700)
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        log = os.fdopen(fd, "ab", buffering=0)
        try:
            proc = subprocess.Popen(
                ["/bin/sh", "-c", rendered],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            with contextlib.suppress(OSError):
                log.close()
    except OSError as exc:
        shutil.rmtree(log_dir, ignore_errors=True)
        raise SkillConnectError(f"cannot start headless process: {exc}") from exc
    except BaseException:
        shutil.rmtree(log_dir, ignore_errors=True)
        raise
    return _LocalHeadlessProcess(
        proc=proc,
        pid=proc.pid,
        pgid=proc.pid,
        log_path=log_path,
        log_dir=log_dir,
    )


def _launch_remote(
    client: Client,
    template: str,
    env_vars: dict[str, str],
    cwd: str | None,
    *,
    timeout: float,
) -> _RemoteHeadlessProcess:
    server_home = client._server_home or ""
    args = [
        template,
        jsoncodec.dumps(env_vars),
        cwd or "",
        server_home,
        client._server_runtime or "",
    ]
    try:
        result = _run_remote_python(client, _REMOTE_LAUNCH_SCRIPT, *args, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise SkillTimeout(f"headless launcher timed out after {timeout:g}s") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SkillConnectError(f"cannot start headless process: {detail}")
    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    try:
        payload = jsoncodec.loads(lines[-1])
        pid = int(payload["pid"])
        pgid = int(payload["pgid"])
        start_ticks = payload.get("start_ticks")
        start_ticks = int(start_ticks) if start_ticks is not None else None
        log_path = str(payload["log_path"])
        log_dir = str(payload["log_dir"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise SkillConnectError(f"invalid headless launcher output: {result.stdout!r}") from exc
    return _RemoteHeadlessProcess(
        pid=pid,
        pgid=pgid,
        start_ticks=start_ticks,
        log_path=log_path,
        log_dir=log_dir,
    )


def _terminate_silently(client: Client, launch: Any, *, grace: float = 3.0) -> None:
    with contextlib.suppress(Exception):
        launch.terminate(client, grace=grace)


def _format_launch_failure(
    client: Client,
    launch: Any,
    message: str,
) -> str:
    tail = ""
    with contextlib.suppress(Exception):
        tail = launch.read_log_tail(client)
    lines = [message, f"log: {launch.log_path}"]
    if tail:
        lines.extend(["--- log tail ---", tail])
    return "\n".join(lines)


def _launch_alive(client: Client, launch: Any) -> bool:
    try:
        return bool(launch.alive(client))
    except subprocess.TimeoutExpired:
        # 探活超时只说明结果未知，不能据此判死；由上层 deadline 决定后续动作。
        return True


def _expire_startup(
    client: Client,
    launch: Any,
    code: str,
    timeout: float,
    *,
    launch_kind: str = "headless",
) -> NoReturn:
    if not _launch_alive(client, launch):
        raise SkillConnectError(
            _format_launch_failure(
                client,
                launch,
                f"{launch_kind} process exited before instance {code} became ready",
            )
        )
    raise SkillTimeout(
        _format_launch_failure(
            client,
            launch,
            f"{launch_kind} instance {code} did not become ready within {timeout:g}s",
        )
    )


def _wait_for_session(
    client: Client,
    launch: Any,
    code: str,
    deadline: float,
    timeout: float,
    *,
    launch_kind: str = "headless",
) -> SessionInfo:
    next_liveness = 0.0
    while True:
        now = time.monotonic()
        if deadline - now <= 0:
            _expire_startup(client, launch, code, timeout, launch_kind=launch_kind)
        try:
            sessions = client._sessions_until(deadline)
        except TransportError as exc:
            if time.monotonic() >= deadline and "timed out" in str(exc).lower():
                raise SkillTimeout(
                    _format_launch_failure(
                        client,
                        launch,
                        f"{launch_kind} instance {code} did not become ready within {timeout:g}s",
                    )
                ) from exc
            raise
        now = time.monotonic()
        for session in sessions:
            if session.code == code:
                if now <= deadline:
                    return session
                _expire_startup(client, launch, code, timeout, launch_kind=launch_kind)
        if now >= deadline:
            _expire_startup(client, launch, code, timeout, launch_kind=launch_kind)
        if now >= next_liveness:
            if not _launch_alive(client, launch):
                message = _format_launch_failure(
                    client,
                    launch,
                    f"{launch_kind} process exited before instance {code} became ready",
                )
                raise SkillConnectError(message)
            next_liveness = now + _LIVENESS_INTERVAL
        remaining = deadline - now
        if remaining <= 0:
            _expire_startup(client, launch, code, timeout, launch_kind=launch_kind)
        time.sleep(min(_POLL_INTERVAL, remaining))


def _bind_headless(
    client: Client,
    session: SessionInfo,
    launch: Any,
    *,
    timeout: float | None = None,
    exit_timeout: float = 30.0,
) -> Instance:
    with client._bind_lock:
        if client._closed:
            raise ClientClosed("client is closed")
        existing = client._active.get(session.code)
        if existing is not None and not existing._closed:
            raise SkillConnectError(f"instance code {session.code!r} is already active")
        client._reject_other_active(session.code)
        instance = client._bind_session(session, timeout=timeout)
        instance._headless = launch
        instance._exit_timeout = exit_timeout
        with client._instances_lock:
            client._headless_instances.add(instance)
        return instance


def _start_headless_locked(
    client: Client,
    command: str | None,
    *,
    code: str | None,
    label: str | None,
    runtime: str | os.PathLike[str] | None,
    log_dir: str | os.PathLike[str] | None,
    log_level: str | None,
    log_max_bytes: int | None,
    log_code: bool | None,
    cwd: str | os.PathLike[str] | None,
    startup_timeout: float,
    timeout: float | None,
    gui: _GuiLaunchOptions | None = None,
    exit_timeout: float = 30.0,
) -> Instance:
    extra_env: dict[str, str] = {
        ENV_ORIGIN: "headless_gui" if gui is not None else "headless",
    }
    if gui is not None:
        extra_env[ENV_GUI_COMMAND] = _resolve_gui_command(client, command)
        extra_env[ENV_SCRIPT_NAME] = HEADLESS_GUI_SCRIPT_NAME
        template = _gui_launcher_template(client, gui)
    else:
        template = _resolve_command(client, command)
    label_value = _optional_str(label, "label")
    if label_value == "":
        label_value = None
    runtime_value = _optional_path(runtime, "runtime")
    log_dir_value = _optional_path(log_dir, "log_dir")
    log_level_value = _validate_log_level(log_level)
    log_max_value = _validate_log_max_bytes(log_max_bytes)
    log_code_value = _validate_log_code(log_code)
    cwd_value = _optional_path(cwd, "cwd")

    if client.is_local:
        runtime_value = _local_runtime(client, runtime_value)

    code_value = _validate_code(code) if code is not None else None
    sessions = client.sessions
    if not client.is_local and runtime_value is None:
        # Bridge 的 runtime 可能来自 CLI、相对路径或配置；对齐实际值才能被同一 Bridge 发现。
        runtime_value = client._server_runtime
    existing_codes = {session.code for session in sessions}
    if code_value is None:
        code_value = _generate_code(existing_codes)
    else:
        if code_value in existing_codes:
            raise SkillConnectError(f"instance code {code_value!r} is already in use")

    with client._bind_lock:
        if client._closed:
            raise ClientClosed("client is closed")
        if not client.allow_multiple_instances:
            client._reject_other_active(code_value)

    env_vars = _build_environment(
        code_value,
        label=label_value,
        runtime=runtime_value,
        log_dir=log_dir_value,
        log_level=log_level_value,
        log_max_bytes=log_max_value,
        log_code=log_code_value,
    )
    env_vars.update(extra_env)
    launch_kind = "virtual GUI" if gui is not None else "headless"
    deadline = time.monotonic() + startup_timeout
    if client.is_local:
        script_name = HEADLESS_GUI_SCRIPT_NAME if gui is not None else HEADLESS_SCRIPT_NAME
        launch: Any = _launch_local(template, _local_script_path(script_name), env_vars, cwd_value)
    else:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SkillTimeout(f"{launch_kind} startup timed out after {startup_timeout:g}s")
        launch = _launch_remote(
            client,
            template,
            env_vars,
            cwd_value,
            timeout=remaining,
        )
    try:
        session = _wait_for_session(
            client,
            launch,
            code_value,
            deadline,
            startup_timeout,
            launch_kind=launch_kind,
        )
        return _bind_headless(
            client,
            session,
            launch,
            timeout=timeout,
            exit_timeout=exit_timeout,
        )
    except BaseException:
        _terminate_silently(client, launch)
        raise


def start_headless(
    client: Client,
    command: str | None = None,
    *,
    code: str | None = None,
    label: str | None = None,
    runtime: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
    log_level: str | None = None,
    log_max_bytes: int | None = None,
    log_code: bool | None = None,
    cwd: str | os.PathLike[str] | None = None,
    startup_timeout: float = 60.0,
    timeout: float | None = None,
) -> Instance:
    startup_value = _validate_startup_timeout(startup_timeout)
    instance_timeout = _validate_instance_timeout(timeout)
    with client._headless_lock:
        if client._closed:
            raise ClientClosed("client is closed")
        return _start_headless_locked(
            client,
            command,
            code=code,
            label=label,
            runtime=runtime,
            log_dir=log_dir,
            log_level=log_level,
            log_max_bytes=log_max_bytes,
            log_code=log_code,
            cwd=cwd,
            startup_timeout=startup_value,
            timeout=instance_timeout,
        )


def start_headless_gui(
    client: Client,
    command: str | None = None,
    *,
    code: str | None = None,
    label: str | None = None,
    runtime: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
    log_level: str | None = None,
    log_max_bytes: int | None = None,
    log_code: bool | None = None,
    cwd: str | os.PathLike[str] | None = None,
    screen: str = DEFAULT_GUI_SCREEN,
    window_manager: str | None = None,
    display: int | None = None,
    startup_timeout: float = 60.0,
    timeout: float | None = None,
    exit_timeout: float = 30.0,
) -> Instance:
    startup_value = _validate_startup_timeout(startup_timeout)
    instance_timeout = _validate_instance_timeout(timeout)
    exit_value = _validate_exit_timeout(exit_timeout)
    screen_value = _validate_screen(screen)
    window_manager_value = _validate_window_manager(window_manager)
    display_value = _validate_display(display)
    with client._headless_lock:
        if client._closed:
            raise ClientClosed("client is closed")
        if client.is_local:
            launcher = _local_virtual_gui_path()
            if not launcher.is_file():
                raise SkillConnectError(
                    f"virtual GUI launcher not found: {launcher}; run skill-connect-server install"
                )
        return _start_headless_locked(
            client,
            command,
            code=code,
            label=label,
            runtime=runtime,
            log_dir=log_dir,
            log_level=log_level,
            log_max_bytes=log_max_bytes,
            log_code=log_code,
            cwd=cwd,
            startup_timeout=startup_value,
            timeout=instance_timeout,
            exit_timeout=exit_value,
            gui=_GuiLaunchOptions(
                screen=screen_value,
                window_manager=window_manager_value,
                display=display_value,
            ),
        )


def finish_headless_exit(client: Client, launch: Any) -> None:
    """优雅退出后确保 launcher 进程组消失并清理日志。"""

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            if not launch.alive(client):
                break
        time.sleep(0.05)
    _terminate_silently(client, launch)
    with contextlib.suppress(Exception):
        launch.cleanup(client)


def fail_headless_exit(client: Client, launch: Any) -> None:
    """优雅退出失败时兜底杀进程组并清理临时文件。"""

    _terminate_silently(client, launch)
    with contextlib.suppress(Exception):
        launch.cleanup(client)
