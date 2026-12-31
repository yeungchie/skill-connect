"""Configuration and process helpers for real end-to-end tests.

The helpers in this module deliberately keep every machine-specific value
outside the repository.  ``.env`` provides defaults for the test process, while
variables already present in the process environment take precedence.
"""

import contextlib
import json
import os
import posixpath
import re
import secrets
import shlex
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from skill_connect import Client
from skill_connect._internal.env import TEST_SERVER_HOME_ENV
from skill_connect.transport.ssh import _build_remote_command

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class E2EConfigError(RuntimeError):
    """Raised when required external E2E configuration is missing or invalid."""


def _dotenv_value(text: str, *, path: Path, line_number: int) -> str:
    if not text:
        return ""
    if text[0] not in {"'", '"'}:
        # Unquoted comments start only at a '#' preceded by whitespace.
        out: List[str] = []
        previous = " "
        for char in text.rstrip():
            if char == "#" and previous.isspace():
                break
            out.append(char)
            previous = char
        return "".join(out).rstrip()

    quote = text[0]
    out = []
    index = 1
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                trailing = text[index + 1 :].strip()
                if trailing and not trailing.startswith("#"):
                    raise E2EConfigError(
                        f"{path}:{line_number}: unexpected text after quoted value"
                    )
                return "".join(out)
            out.append(char)
            index += 1
            continue

        if char == "\\":
            if index + 1 >= len(text):
                raise E2EConfigError(f"{path}:{line_number}: unterminated quoted value")
            escaped = text[index + 1]
            escapes = {
                "n": "\n",
                "r": "\r",
                "t": "\t",
                '"': '"',
                "\\": "\\",
            }
            out.append(escapes.get(escaped, "\\" + escaped))
            index += 2
            continue
        if char == '"':
            trailing = text[index + 1 :].strip()
            if trailing and not trailing.startswith("#"):
                raise E2EConfigError(f"{path}:{line_number}: unexpected text after quoted value")
            return "".join(out)
        out.append(char)
        index += 1
    raise E2EConfigError(f"{path}:{line_number}: unterminated quoted value")


def parse_env_file(path: Path) -> Dict[str, str]:
    """Parse the small dotenv subset used by the E2E configuration."""

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise E2EConfigError(f"cannot read {path}: {exc.strerror or exc}") from exc

    values: Dict[str, str] = {}
    for line_number, raw_line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise E2EConfigError(f"{path}:{line_number}: expected KEY=VALUE")
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not _KEY_PATTERN.match(key):
            raise E2EConfigError(f"{path}:{line_number}: invalid variable name {key!r}")
        values[key] = _dotenv_value(raw_value.lstrip(), path=path, line_number=line_number)
    return values


def _read_setting(values: Mapping[str, str], key: str) -> Optional[str]:
    raw = values.get(key)
    if raw is None:
        return None
    value = str(raw).strip()
    return value if value else None


def _require_setting(values: Mapping[str, str], key: str, env_file: Path) -> str:
    value = _read_setting(values, key)
    if value is None:
        raise E2EConfigError(
            f"missing required E2E setting {key}; set it in the process environment "
            f"or in {env_file}"
        )
    return value


def _int_setting(
    values: Mapping[str, str],
    key: str,
    default: Optional[int],
    *,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
) -> Optional[int]:
    raw = _read_setting(values, key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise E2EConfigError(f"{key} must be an integer") from exc
    if minimum is not None and value < minimum:
        raise E2EConfigError(f"{key} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise E2EConfigError(f"{key} must be <= {maximum}")
    return value


def _float_setting(
    values: Mapping[str, str],
    key: str,
    default: float,
    *,
    positive: bool = True,
) -> float:
    raw = _read_setting(values, key)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise E2EConfigError(f"{key} must be a number") from exc
    if positive and value <= 0:
        raise E2EConfigError(f"{key} must be greater than 0")
    return value


def _bool_setting(values: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _read_setting(values, key)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise E2EConfigError(f"{key} must be a boolean (1/0, true/false, yes/no, on/off)")


def _json_string_list(values: Mapping[str, str], key: str) -> Tuple[str, ...]:
    raw = _read_setting(values, key)
    if raw is None:
        return ()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise E2EConfigError(f"{key} must be a JSON array of strings") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise E2EConfigError(f"{key} must be a JSON array of strings")
    return tuple(parsed)


def _load_values(env_file: Path) -> Dict[str, str]:
    file_values = parse_env_file(env_file)
    values: Dict[str, str] = {
        key: value for key, value in file_values.items() if key != "SKILL_CONNECT_E2E_PASSWORD"
    }
    # 进程环境变量优先；密码只能来自交互输入或当前进程环境，不读取 .env。
    for key in list(values):
        if key in os.environ:
            values[key] = os.environ[key]
    for key, value in os.environ.items():
        if key.startswith("SKILL_CONNECT_E2E_") and key != "SKILL_CONNECT_E2E_PASSWORD":
            values[key] = value
    return values


@dataclass(frozen=True)
class E2EConfig:
    host: str
    user: Optional[str]
    port: Optional[int]
    key: Optional[str]
    ssh_options: Tuple[str, ...]
    known_hosts: Optional[str]
    host_key_policy: str
    server_alive_interval: Optional[int]
    server_alive_count_max: Optional[int]
    remote_workdir: str
    skill_oo_load: str
    server_python: Optional[str]
    ciw_command: str
    gui_command: str
    doc_namespace: str
    doc_function: Optional[str]
    start_timeout: float
    request_timeout: float
    serve_seconds: float
    stop_start_window: float
    inline: int
    chunk: int
    keep_temp: bool
    server_home: Optional[str] = None
    password: Optional[str] = field(default=None, repr=False, compare=False)
    env_file: Optional[Path] = field(default=None, repr=False, compare=False)

    @property
    def cli_compatible(self) -> bool:
        # CLI profiles do not expose password, custom known_hosts, or host key policy.
        return (
            self.password is None and self.known_hosts is None and self.host_key_policy == "reject"
        )

    def with_password(self, password: Optional[str]) -> "E2EConfig":
        return replace(self, password=password)

    def build_remote_command(
        self,
        *,
        runtime: Optional[str] = None,
        log_dir: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> str:
        environment: Dict[str, str] = dict(env or {})
        if runtime is not None:
            environment["SKILL_CONNECT_RUNTIME_DIR"] = runtime
        if log_dir is not None:
            environment["SKILL_CONNECT_LOG_DIR"] = log_dir
        return _build_remote_command(server_home=self.server_home, env=environment)

    def make_client(
        self,
        *,
        runtime: Optional[str] = None,
        log_dir: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        inline: Optional[int] = None,
        chunk: Optional[int] = None,
        password: Optional[str] = None,
        remote_command_override: Optional[str] = None,
    ) -> Client:
        remote_command = remote_command_override
        if remote_command is None and (env or runtime is not None or log_dir is not None):
            remote_command = self.build_remote_command(
                runtime=runtime,
                log_dir=log_dir,
                env=env,
            )
        kwargs: Dict[str, Any] = dict(
            host=self.host,
            user=self.user,
            password=password if password is not None else self.password,
            key=self.key,
            port=self.port,
            ssh_options=list(self.ssh_options),
            server_alive_interval=self.server_alive_interval,
            server_alive_count_max=self.server_alive_count_max,
            known_hosts=self.known_hosts,
            host_key_policy=self.host_key_policy,
            inline=inline if inline is not None else self.inline,
            chunk=chunk if chunk is not None else self.chunk,
        )
        if remote_command is None and self.server_home is not None:
            kwargs["_server_home"] = self.server_home
        elif remote_command is not None:
            kwargs["remote_command"] = remote_command
        return Client.host(**kwargs)


def load_config(
    *,
    env_file: Optional[Path] = None,
    require_host: bool = True,
    require_workdir: bool = True,
    require_ciw: bool = True,
    overrides: Optional[Mapping[str, Optional[str]]] = None,
) -> E2EConfig:
    """Load external E2E settings from process env, dotenv, and CLI overrides."""

    chosen_file = env_file
    if chosen_file is None:
        configured = os.environ.get("SKILL_CONNECT_E2E_ENV_FILE")
        chosen_file = Path(configured).expanduser() if configured else DEFAULT_ENV_FILE
    values = _load_values(chosen_file)
    for key, value in (overrides or {}).items():
        if value is not None:
            values[key] = value

    host = (
        _require_setting(values, "SKILL_CONNECT_E2E_HOST", chosen_file)
        if require_host
        else (_read_setting(values, "SKILL_CONNECT_E2E_HOST") or "")
    )
    remote_workdir = (
        _require_setting(values, "SKILL_CONNECT_E2E_REMOTE_WORKDIR", chosen_file)
        if require_workdir
        else (_read_setting(values, "SKILL_CONNECT_E2E_REMOTE_WORKDIR") or "")
    )
    if remote_workdir and not remote_workdir.startswith("/"):
        raise E2EConfigError("SKILL_CONNECT_E2E_REMOTE_WORKDIR must be an absolute path")
    ciw_command = (
        _require_setting(values, "SKILL_CONNECT_E2E_CIW_COMMAND", chosen_file)
        if require_ciw
        else (_read_setting(values, "SKILL_CONNECT_E2E_CIW_COMMAND") or "")
    )
    skill_oo_load = (
        _require_setting(values, "SKILL_CONNECT_E2E_SKILL_OO_LOAD", chosen_file)
        if require_ciw
        else (_read_setting(values, "SKILL_CONNECT_E2E_SKILL_OO_LOAD") or "")
    )
    if ciw_command and "{script}" not in ciw_command:
        raise E2EConfigError("SKILL_CONNECT_E2E_CIW_COMMAND must contain the {script} placeholder")

    host_key_policy = _read_setting(values, "SKILL_CONNECT_E2E_HOST_KEY_POLICY") or "reject"
    if host_key_policy not in {"reject", "auto"}:
        raise E2EConfigError("SKILL_CONNECT_E2E_HOST_KEY_POLICY must be 'reject' or 'auto'")

    doc_namespace = _read_setting(values, "SKILL_CONNECT_E2E_DOC_NAMESPACE") or "IL"
    return E2EConfig(
        host=host,
        user=_read_setting(values, "SKILL_CONNECT_E2E_USER"),
        port=_int_setting(values, "SKILL_CONNECT_E2E_PORT", None, minimum=1, maximum=65535),
        key=_read_setting(values, "SKILL_CONNECT_E2E_KEY"),
        ssh_options=_json_string_list(values, "SKILL_CONNECT_E2E_SSH_OPTIONS"),
        known_hosts=_read_setting(values, "SKILL_CONNECT_E2E_KNOWN_HOSTS"),
        host_key_policy=host_key_policy,
        server_alive_interval=_int_setting(
            values, "SKILL_CONNECT_E2E_SERVER_ALIVE_INTERVAL", None, minimum=0
        ),
        server_alive_count_max=_int_setting(
            values, "SKILL_CONNECT_E2E_SERVER_ALIVE_COUNT_MAX", None, minimum=0
        ),
        remote_workdir=remote_workdir,
        skill_oo_load=skill_oo_load,
        server_python=_read_setting(values, "SKILL_CONNECT_E2E_SERVER_PYTHON"),
        ciw_command=ciw_command,
        gui_command=_read_setting(values, "SKILL_CONNECT_E2E_GUI_COMMAND") or "",
        doc_namespace=doc_namespace,
        doc_function=_read_setting(values, "SKILL_CONNECT_E2E_DOC_FUNCTION"),
        start_timeout=_float_setting(values, "SKILL_CONNECT_E2E_START_TIMEOUT", 60.0),
        request_timeout=_float_setting(values, "SKILL_CONNECT_E2E_REQUEST_TIMEOUT", 20.0),
        serve_seconds=_float_setting(values, "SKILL_CONNECT_E2E_SERVE_SECONDS", 1800.0),
        stop_start_window=_float_setting(values, "SKILL_CONNECT_E2E_STOP_START_WINDOW", 6.0),
        inline=_int_setting(values, "SKILL_CONNECT_E2E_INLINE", 4096, minimum=4096) or 4096,
        chunk=_int_setting(values, "SKILL_CONNECT_E2E_CHUNK", 8192, minimum=4096) or 8192,
        keep_temp=_bool_setting(values, "SKILL_CONNECT_E2E_KEEP_TEMP", False),
        env_file=chosen_file,
    )


def remote_python(
    client: Client,
    code: str,
    *args: Any,
    shim: str,
    cwd: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Any:
    """Run an inline Python program through the installed server entrypoint."""

    argv = ["sh", "-c", shim, "skill-connect-e2e", "-c", code]
    argv.extend(str(arg) for arg in args)
    return client.run(argv, cwd=cwd, timeout=timeout, text=True)


def remote_python_script(
    client: Client,
    script: str,
    *args: Any,
    shim: str,
    cwd: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Any:
    """Run a Python script from stdin through the installed server entrypoint."""

    argv = ["sh", "-c", shim, "skill-connect-e2e", "-"]
    argv.extend(str(arg) for arg in args)
    return client.run(argv, input=script.encode("utf-8"), cwd=cwd, timeout=timeout)


def abort_client_transport(client: Client) -> None:
    """Abruptly drop a live client connection to exercise disconnect handling."""

    transport = client._existing_connection()
    if transport is None:
        return
    process = getattr(transport, "proc", None)
    if process is not None:
        process.kill()
        return
    ssh_client = getattr(transport, "client", None)
    if ssh_client is not None:
        ssh_client.close()
        return
    transport.close()


def _last_line(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def _skill_string(value: str) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


@dataclass
class CiwProcess:
    pid: int
    code: str
    label: str
    script_path: str
    log_path: str


@dataclass
class _RemoteProcessState:
    terminated: bool = False


class Harness:
    """Own an isolated runtime/log directory and remote CIW test processes."""

    _INSTALL_SCRIPT = f"""
import json, os, pathlib, shutil, tempfile
import skill_connect.server as server
root = tempfile.mkdtemp(prefix="skill-connect-e2e-")
try:
    os.environ[{TEST_SERVER_HOME_ENV!r}] = root
    os.environ["SKILL_CONNECT_RUNTIME_DIR"] = os.path.join(root, "runtime")
    result = server.install()
except BaseException:
    shutil.rmtree(root, ignore_errors=True)
    raise
print(json.dumps({{
    "root": root,
    "server_dir": result["server_dir"],
    "entrypoint": result["entrypoint"],
    "load": result["skill"],
}}))
"""

    _RESOLVE_SCRIPT = """
import os, sys
base = os.path.expanduser(sys.argv[1])
value = os.path.expanduser(sys.argv[2])
if not os.path.isabs(value):
    value = os.path.join(base, value)
print(os.path.abspath(value))
"""

    _WRITE_SCRIPT = 'umask 077; cat > "$1"'

    _SPAWN_SCRIPT = """
import json, os, subprocess, sys
command, log_path, cwd = sys.argv[1], sys.argv[2], sys.argv[3]
extra = json.loads(sys.argv[4])
remove = json.loads(sys.argv[5])
env = os.environ.copy()
for key in remove:
    env.pop(key, None)
for key, value in extra.items():
    env[str(key)] = str(value)
with open(log_path, "ab", buffering=0) as log:
    proc = subprocess.Popen(
        ["sh", "-c", command],
        cwd=cwd or None,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
print(proc.pid)
"""

    _READ_SCRIPT = """
import pathlib, sys
path = pathlib.Path(sys.argv[1])
limit = int(sys.argv[2])
try:
    text = path.read_text(encoding="utf-8", errors="replace")
except OSError as exc:
    print("<cannot read log: %s>" % exc)
else:
    print(text[-limit:])
"""

    _ALIVE_SCRIPT = """
import os, sys
pid = int(sys.argv[1])
try:
    os.kill(pid, 0)
except OSError:
    print("0")
    raise SystemExit(0)
try:
    stat = open("/proc/%d/stat" % pid, encoding="ascii").read()
    state = stat.rsplit(")", 1)[1].split()[0]
    if state == "Z":
        print("0")
        raise SystemExit(0)
except OSError:
    pass
print("1")
"""

    _SIGNAL_SCRIPT = """
import os, signal, sys
pid = int(sys.argv[1])
sig = getattr(signal, sys.argv[2])
try:
    if os.getpgid(pid) == pid:
        os.killpg(pid, sig)
    else:
        os.kill(pid, sig)
except ProcessLookupError:
    pass
"""

    _CLEANUP_SCRIPT = """
import json, os, pathlib, shutil, signal, sys, time
root = pathlib.Path(sys.argv[1]).resolve()
if not root.name.startswith("skill-connect-e2e-"):
    raise SystemExit("refusing to remove unexpected path")
instances = root / "runtime" / "instances"
if instances.is_dir():
    for path in sorted(instances.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pid = data.get("agent_pid") or data.get("pid")
        if not isinstance(pid, int) or pid <= 1:
            continue
        try:
            command = pathlib.Path("/proc/%d/cmdline" % pid).read_bytes()
        except OSError:
            continue
        if b"skill_connect.agent" not in command or str(root).encode() not in command:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
time.sleep(0.2)
shutil.rmtree(str(root), ignore_errors=True)
print("removed")
"""

    def __init__(
        self,
        config: E2EConfig,
        *,
        root: str,
        runtime: str,
        logs: str,
        control: Client,
    ) -> None:
        self.config = config
        self.root = root
        self.runtime = runtime
        self.logs = logs
        self.control = control
        self.server_home = root
        self.entrypoint = posixpath.join(root, "server", "run-python.sh")
        self.server_load = posixpath.join(root, "server", "skill", "load.il")
        self.skill_oo_path = self._resolve_path(config.skill_oo_load)
        self._ciws: List[CiwProcess] = []
        self._states: Dict[int, _RemoteProcessState] = {}
        self._script_sequence = 0

    @classmethod
    def create(cls, config: E2EConfig) -> "Harness":
        server_python = config.server_python
        if not server_python:
            raise E2EConfigError(
                "SKILL_CONNECT_E2E_SERVER_PYTHON is required; point it to a Python "
                "interpreter that can import skill_connect and skill_oo"
            )
        removed = " ".join(
            f"-u {name}"
            for name in (
                TEST_SERVER_HOME_ENV,
                "SKILL_CONNECT_RUNTIME_DIR",
                "SKILL_CONNECT_LOG_DIR",
                "SKILL_CONNECT_LOG_LEVEL",
                "SKILL_CONNECT_LOG_MAX_BYTES",
                "SKILL_CONNECT_LOG_CODE",
            )
        )
        # 直接由配置的解释器启动临时 Bridge，避免依赖真实的 ~/.skill-connect 安装。
        bootstrap_command = (
            f"env {removed} SKILL_CONNECT_SERVER_TOML=/dev/null "
            f"{shlex.quote(server_python)} -m skill_connect.bridge --log-level off"
        )
        bootstrap = config.make_client(remote_command_override=bootstrap_command)
        root = ""
        control: Optional[Client] = None
        try:
            result = bootstrap.run(
                [server_python, "-c", cls._INSTALL_SCRIPT],
                cwd=config.remote_workdir,
                timeout=config.start_timeout,
                text=True,
            )
            if result.returncode != 0:
                raise E2EConfigError(
                    f"failed to install isolated skill-connect server with {server_python}: "
                    + (result.stderr or result.stdout).strip()
                )
            payload = json.loads(_last_line(result.stdout or ""))
            root = str(payload.get("root") or "")
            root_name = posixpath.basename(root.rstrip("/"))
            if not root.startswith("/") or not root_name.startswith("skill-connect-e2e-"):
                raise E2EConfigError(f"unexpected isolated server root: {root!r}")
            entrypoint = posixpath.join(root, "server", "run-python.sh")
            if payload.get("entrypoint") != entrypoint:
                raise E2EConfigError(
                    f"unexpected isolated server entrypoint: {payload.get('entrypoint')!r}"
                )
            config = replace(config, server_home=root)
            runtime = posixpath.join(root, "runtime")
            logs = posixpath.join(root, "logs")
            control = config.make_client(runtime=runtime, log_dir=logs)
            control.check_connection()
        except Exception:
            if control is not None:
                with contextlib.suppress(Exception):
                    control.close()
            if root:
                with contextlib.suppress(Exception):
                    bootstrap.run(
                        [server_python, "-c", cls._CLEANUP_SCRIPT, root],
                        cwd=config.remote_workdir,
                        timeout=10.0,
                    )
            with contextlib.suppress(Exception):
                bootstrap.close()
            raise
        bootstrap.close()
        return cls(config, root=root, runtime=runtime, logs=logs, control=control)

    def python_shim(self) -> str:
        return f'exec {shlex.quote(self.entrypoint)} "$@"'

    def remote_python(
        self,
        code: str,
        *args: Any,
        cwd: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        return remote_python(
            self.control,
            code,
            *args,
            shim=self.python_shim(),
            cwd=cwd,
            timeout=timeout,
        )

    def remote_python_script(
        self,
        script: str,
        *args: Any,
        cwd: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        return remote_python_script(
            self.control,
            script,
            *args,
            shim=self.python_shim(),
            cwd=cwd,
            timeout=timeout,
        )

    def _resolve_path(self, value: str) -> str:
        result = self.remote_python(
            self._RESOLVE_SCRIPT,
            self.config.remote_workdir,
            value,
            cwd=self.config.remote_workdir,
            timeout=self.config.request_timeout,
        )
        if result.returncode != 0:
            raise E2EConfigError(
                f"cannot resolve remote path {value!r}: " + (result.stderr or result.stdout).strip()
            )
        return _last_line(result.stdout)

    def _write_file(self, path: str, data: bytes) -> None:
        result = self.control.run(
            ["sh", "-c", self._WRITE_SCRIPT, "skill-connect-e2e", path],
            input=data,
            cwd=self.config.remote_workdir,
            timeout=self.config.request_timeout,
        )
        if result.returncode != 0:
            raise E2EConfigError(
                f"cannot write remote file {path}: "
                + result.stderr.decode("utf-8", "replace").strip()
            )

    def write_text(self, path: str, text: str) -> None:
        self._write_file(path, text.encode("utf-8"))

    def mkdirs(self, *paths: str) -> None:
        code = """
import os, sys
for path in sys.argv[1:]:
    os.makedirs(path, mode=0o700, exist_ok=True)
"""
        result = self.remote_python(
            code,
            *paths,
            cwd=self.config.remote_workdir,
            timeout=self.config.request_timeout,
        )
        if result.returncode != 0:
            raise E2EConfigError(
                "cannot create remote directories: " + (result.stderr or result.stdout).strip()
            )

    def _spawn(
        self,
        command: str,
        *,
        code: str,
        label: str,
        script_path: str,
        log_path: str,
        env: Optional[Mapping[str, str]] = None,
        env_remove: Sequence[str] = (),
    ) -> CiwProcess:
        result = self.remote_python(
            self._SPAWN_SCRIPT,
            command,
            log_path,
            self.config.remote_workdir,
            json.dumps(dict(env or {})),
            json.dumps(list(env_remove)),
            cwd=self.config.remote_workdir,
            timeout=self.config.request_timeout,
        )
        if result.returncode != 0:
            raise E2EConfigError(
                "failed to launch remote CIW: " + (result.stderr or result.stdout).strip()
            )
        try:
            pid = int(_last_line(result.stdout))
        except ValueError as exc:
            raise E2EConfigError(
                f"remote CIW launcher did not return a pid: {result.stdout!r}"
            ) from exc
        process = CiwProcess(
            pid=pid,
            code=code.replace("-", "").replace(" ", "").upper(),
            label=label,
            script_path=script_path,
            log_path=log_path,
        )
        self._ciws.append(process)
        self._states[pid] = _RemoteProcessState()
        return process

    def server_load_line(self) -> str:
        return f"load({_skill_string(self.server_load)})"

    def agent_script(
        self,
        code: str,
        label: str,
        *,
        runtime: Optional[str] = None,
        log_dir: Optional[str] = None,
        serve_seconds: Optional[float] = None,
        config_fallback: bool = False,
    ) -> str:
        lines = [
            f"load({_skill_string(self.skill_oo_path)})",
            self.server_load_line(),
        ]
        if config_fallback:
            lines.append(
                f"ycSkillConnect::Start(?code {_skill_string(code)} ?label {_skill_string(label)})"
            )
        else:
            chosen_runtime = runtime or self.runtime
            chosen_log = log_dir or self.logs
            lines.append(
                f"ycSkillConnect::Start(?code {_skill_string(code)} "
                f"?label {_skill_string(label)} "
                f"?runtime {_skill_string(chosen_runtime)} "
                f"?logDir {_skill_string(chosen_log)})"
            )
        seconds = self.config.serve_seconds if serve_seconds is None else serve_seconds
        lines.append(f"ycSkillConnect::Serve(?timeout {float(seconds):g})")
        return "\n".join(lines) + "\n"

    def start_agent(
        self,
        code: str,
        label: str,
        *,
        runtime: Optional[str] = None,
        log_dir: Optional[str] = None,
        serve_seconds: Optional[float] = None,
        config_fallback: bool = False,
        env: Optional[Mapping[str, str]] = None,
        env_remove: Sequence[str] = (),
    ) -> CiwProcess:
        self._script_sequence += 1
        suffix = f"{self._script_sequence}-{secrets.token_hex(3)}"
        script_path = posixpath.join(self.root, f"agent-{suffix}.il")
        log_path = posixpath.join(self.root, f"ciw-{suffix}.log")
        script = self.agent_script(
            code,
            label,
            runtime=runtime,
            log_dir=log_dir,
            serve_seconds=serve_seconds,
            config_fallback=config_fallback,
        )
        self._write_file(script_path, script.encode("utf-8"))
        command = self.config.ciw_command.replace("{script}", shlex.quote(script_path))
        return self._spawn(
            command,
            code=code,
            label=label,
            script_path=script_path,
            log_path=log_path,
            env=env,
            env_remove=env_remove,
        )

    def start_script(
        self,
        script: str,
        *,
        code: str,
        label: str,
        env: Optional[Mapping[str, str]] = None,
        env_remove: Sequence[str] = (),
    ) -> CiwProcess:
        self._script_sequence += 1
        suffix = f"{self._script_sequence}-{secrets.token_hex(3)}"
        script_path = posixpath.join(self.root, f"script-{suffix}.il")
        log_path = posixpath.join(self.root, f"ciw-{suffix}.log")
        self._write_file(script_path, script.encode("utf-8"))
        command = self.config.ciw_command.replace("{script}", shlex.quote(script_path))
        return self._spawn(
            command,
            code=code,
            label=label,
            script_path=script_path,
            log_path=log_path,
            env=env,
            env_remove=env_remove,
        )

    def pid_alive(self, pid: int) -> bool:
        result = self.remote_python(
            self._ALIVE_SCRIPT,
            pid,
            cwd=self.config.remote_workdir,
            timeout=5.0,
        )
        return _last_line(result.stdout) == "1"

    def signal_process_group(self, pid: int, signal_name: str) -> None:
        result = self.remote_python(
            self._SIGNAL_SCRIPT,
            pid,
            signal_name,
            cwd=self.config.remote_workdir,
            timeout=5.0,
        )
        if result.returncode != 0:
            raise E2EConfigError(
                f"cannot signal remote process {pid}: " + (result.stderr or result.stdout).strip()
            )

    def log_tail(self, process: CiwProcess, limit: int = 8000) -> str:
        result = self.remote_python(
            self._READ_SCRIPT,
            process.log_path,
            limit,
            cwd=self.config.remote_workdir,
            timeout=5.0,
        )
        return result.stdout.rstrip()

    def wait_for_session(
        self,
        client: Client,
        process: CiwProcess,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        deadline = time.monotonic() + (timeout or self.config.start_timeout)
        next_liveness_check = 0.0
        while time.monotonic() < deadline:
            sessions = client.sessions
            for session in sessions:
                if session.code == process.code:
                    return session
            now = time.monotonic()
            if now >= next_liveness_check and not self.pid_alive(process.pid):
                break
            next_liveness_check = now + 1.0
            time.sleep(0.1)
        raise AssertionError(f"agent {process.code} did not become ready\n{self.log_tail(process)}")

    def wait_for_code_gone(
        self,
        client: Client,
        code: str,
        *,
        timeout: float,
    ) -> None:
        normalized = code.replace("-", "").replace(" ", "").upper()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(session.code != normalized for session in client.sessions):
                return
            time.sleep(0.1)
        raise AssertionError(f"instance {normalized} did not disappear within {timeout}s")

    def terminate(
        self,
        process: CiwProcess,
        *,
        force: bool = False,
        timeout: float = 8.0,
    ) -> None:
        state = self._states.setdefault(process.pid, _RemoteProcessState())
        if state.terminated:
            return
        if force:
            self.signal_process_group(process.pid, "SIGKILL")
        elif self.pid_alive(process.pid):
            self.signal_process_group(process.pid, "SIGTERM")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.pid_alive(process.pid):
            time.sleep(0.05)
        if self.pid_alive(process.pid):
            self.signal_process_group(process.pid, "SIGKILL")
            kill_deadline = time.monotonic() + 3.0
            while time.monotonic() < kill_deadline and self.pid_alive(process.pid):
                time.sleep(0.05)
        state.terminated = True

    def close(self) -> None:
        errors = []
        for process in reversed(self._ciws):
            try:
                self.terminate(process)
            except Exception as exc:
                errors.append(exc)
        if not self.config.keep_temp:
            try:
                self.remote_python(
                    self._CLEANUP_SCRIPT,
                    self.root,
                    cwd=self.config.remote_workdir,
                    timeout=10.0,
                )
            except Exception as exc:
                errors.append(exc)
        else:
            print(f"kept remote E2E directory: {self.root}")
        self.control.close()
        if errors:
            raise errors[0]
