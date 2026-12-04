"""Install the server-side files into ``~/.skill-connect/runtime/versions/<v>``."""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VERSION = "0.1.0"
PROTOCOL_VERSION = 1
ASSETS = Path(__file__).resolve().parent.parent / "assets"
SERVER_FILES = ("agent.py", "bridge.py", "protocol.py", "errors.py", "server_log.py")
MIN_PYTHON = (3, 12)


@dataclass(frozen=True)
class Interpreter:
    """A command prefix that runs Python 3.12+.

    ``argv`` is everything before the script path, so both a plain interpreter
    and ``uv run --python 3.12 python`` fit the same shape.
    """

    argv: tuple[str, ...]
    label: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chmod(path: Path, mode: int) -> None:
    with contextlib.suppress(OSError):
        path.chmod(mode)


def _modes(group_read: bool) -> tuple[int, int, int]:
    """Return modes for directories, regular files and executables.

    默认允许同组读取，方便团队内互相排障；``--no-group-read`` 时退回
    仅属主可访问。任何情况下都不给同组写权限。
    """

    if group_read:
        return 0o750, 0o640, 0o750
    return 0o700, 0o600, 0o700


def _write_wrapper(
    path: Path,
    interpreter: Interpreter,
    script: str,
    *,
    mode: int = 0o750,
    extra_env: dict[str, str] | None = None,
) -> None:
    prefix = " ".join(shlex.quote(part) for part in interpreter.argv)
    env_lines = "".join(
        f"export {key}={shlex.quote(value)}\n" for key, value in (extra_env or {}).items()
    )
    text = (
        "#!/bin/sh\n"
        "set -eu\n"
        f"{env_lines}"
        'DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
        f'exec {prefix} "$DIR/{script}" "$@"\n'
    )
    path.write_text(text, encoding="utf-8", newline="\n")
    _chmod(path, mode)


def _find_uv() -> str | None:
    override = os.environ.get("SKILL_CONNECT_UV")
    candidates = [override, shutil.which("uv"), str(Path.home() / ".local/bin/uv")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate))
    return None


def _uv_python(uv: str, spec: str) -> str:
    """Resolve a uv-managed interpreter to its absolute path.

    ``uv python find`` only selects an interpreter; it never creates a project
    virtual environment, so running it inside a source checkout is safe.
    """

    try:
        completed = subprocess.run(
            [uv, "python", "find", spec],
            check=False,
            capture_output=True,
            text=True,
            timeout=120.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"uv could not resolve Python {spec}: {exc}") from exc
    path = completed.stdout.strip().splitlines()[-1] if completed.stdout.strip() else ""
    if completed.returncode != 0 or not path or not Path(path).is_file():
        detail = (completed.stderr or completed.stdout).strip()
        raise SystemExit(f"uv could not resolve Python {spec}: {detail}")
    return path


def _version_of(interpreter: Interpreter, timeout: float = 30.0) -> tuple[int, int]:
    try:
        completed = subprocess.run(
            [
                *interpreter.argv,
                "-c",
                "import sys; print('%d.%d' % sys.version_info[:2])",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"cannot run {interpreter.label}: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise SystemExit(f"{interpreter.label} is not usable: {detail}")
    try:
        major, minor = completed.stdout.strip().split(".")[:2]
        return int(major), int(minor)
    except ValueError as exc:
        raise SystemExit(f"cannot parse the version of {interpreter.label}") from exc


def _uv_runner(uv: str, spec: str) -> Interpreter:
    """Build a command prefix that lets uv pick the interpreter at run time.

    ``--no-project`` is required here: the wrapper inherits the CIW working
    directory, and without it uv would create ``.venv`` next to a stray
    ``pyproject.toml``.  The final ``python`` makes uv run an explicit
    interpreter command instead of treating ``agent.py`` as a script.
    """

    argv = (uv, "run", "--no-project", "--python", spec, "python")
    return Interpreter(argv=argv, label=f"uv run --no-project --python {spec} python")


def resolve_interpreter(spec: str | None, *, uv_python: str | None = None) -> Interpreter:
    """Resolve ``--python`` to a command that runs Python 3.12+.

    ``auto`` prefers the interpreter running the installer. A version such as
    ``3.12`` or ``3.13`` is resolved through uv to an absolute interpreter path,
    so the generated wrapper never needs a project environment.
    """

    if uv_python:
        if spec and spec != "auto":
            raise SystemExit("--python and --uv-python are mutually exclusive")
        if not re.fullmatch(r"[A-Za-z0-9._@+-]+", uv_python):
            raise SystemExit(f"--uv-python expects a version such as 3.12, got {uv_python!r}")
        uv = _find_uv()
        if uv is None:
            raise SystemExit(
                "--uv-python needs uv, but uv was not found; "
                "pass an absolute interpreter path with --python instead"
            )
        interpreter = _uv_runner(uv, uv_python)
        # 首次运行可能触发 uv 下载解释器，给足时间。
        version = _version_of(interpreter, timeout=300.0)
        if version < MIN_PYTHON:
            raise SystemExit(
                f"{interpreter.label} is Python {version[0]}.{version[1]}; "
                f"skill-connect needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"
            )
        return interpreter

    if spec and spec != "auto":
        if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", spec):
            uv = _find_uv()
            if uv is None:
                raise SystemExit(
                    f"--python {spec} needs uv, but uv was not found; "
                    "pass an absolute interpreter path instead"
                )
            path = _uv_python(uv, spec)
            interpreter = Interpreter(argv=(path,), label=f"uv python {spec} ({path})")
        else:
            # --python 是“解释器”而不是“命令”：像 `uv run --python=3.12`
            # 这样的前缀会写进 wrapper，多一层进程且依赖运行时 uv，直接拒绝。
            if any(character.isspace() for character in spec):
                raise SystemExit(
                    f"--python expects an interpreter path or version, not a command: {spec!r}; "
                    "use --python 3.12, --uv-python 3.12, or run the installer itself "
                    "with uv (`uv run --no-project --with skill-connect "
                    "--python 3.12 python -m ...`)"
                )
            interpreter = Interpreter(argv=(spec,), label=spec)
        version = _version_of(interpreter)
        if version < MIN_PYTHON:
            raise SystemExit(
                f"{interpreter.label} is Python {version[0]}.{version[1]}; "
                f"skill-connect needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"
            )
        return interpreter

    current = Interpreter(argv=(sys.executable,), label=sys.executable)
    if sys.version_info[:2] >= MIN_PYTHON:
        return current
    uv = _find_uv()
    if uv is None:
        raise SystemExit(
            f"the installer is running on Python {sys.version_info[0]}.{sys.version_info[1]}; "
            f"skill-connect needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+. "
            "Pass --python /path/to/python3.12 (or install uv and pass --python 3.12)"
        )
    path = _uv_python(uv, "3.12")
    fallback = Interpreter(argv=(path,), label=f"uv python 3.12 ({path})")
    version = _version_of(fallback)
    if version < MIN_PYTHON:
        raise SystemExit(f"{fallback.label} resolved to Python {version[0]}.{version[1]}")
    return fallback


def _switch_current(runtime: Path, version_dir: Path) -> str:
    current = runtime / "current"
    temporary = runtime / ".current.tmp"
    # current 是 runtime 下的相对链接；目标必须写 versions/<v>，
    # 只写版本号会解析成 runtime/<v>。
    target = version_dir.relative_to(runtime)
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    if current.exists() and not current.is_symlink():
        shutil.rmtree(current)
    try:
        os.symlink(target, temporary, target_is_directory=True)
        os.replace(temporary, current)
        return "symlink"
    except OSError:
        if temporary.exists() or temporary.is_symlink():
            temporary.unlink()
        if current.is_symlink() or current.is_file():
            current.unlink()
        elif current.exists():
            shutil.rmtree(current)
        shutil.copytree(version_dir, current)
        return "copy"


def _current_target(runtime: Path, version_dir: Path, mode: str) -> str:
    current = runtime / "current"
    if mode == "symlink":
        return Path(os.readlink(current)).as_posix()
    return version_dir.relative_to(runtime).as_posix()


def install(
    *,
    prefix: Path,
    python: str | None = "auto",
    uv_python: str | None = None,
    force: bool = False,
    group_read: bool = True,
) -> dict[str, Any]:
    interpreter = resolve_interpreter(python, uv_python=uv_python)
    dir_mode, file_mode, exec_mode = _modes(group_read)
    prefix = prefix.expanduser().resolve()
    runtime = prefix / "runtime"
    version_dir = runtime / "versions" / VERSION
    if version_dir.exists():
        if not force:
            raise SystemExit(
                f"{version_dir} already exists; pass --force to reinstall this version"
            )
        shutil.rmtree(version_dir)
    version_dir.mkdir(parents=True)
    _chmod(prefix, dir_mode)
    _chmod(runtime, dir_mode)
    _chmod(runtime / "versions", dir_mode)
    _chmod(version_dir, dir_mode)

    shutil.copytree(ASSETS / "skill", version_dir / "skill")
    for name in SERVER_FILES:
        source = ASSETS.parent / name
        if source.exists():
            shutil.copy2(source, version_dir / name)
    (version_dir / "VERSION").write_text(f"{VERSION}\n", encoding="utf-8")
    log_env = {"SKILL_CONNECT_LOG_GROUP_READ": "1" if group_read else "0"}
    _write_wrapper(
        version_dir / "run-agent.sh",
        interpreter,
        "agent.py",
        mode=exec_mode,
        extra_env=log_env,
    )
    _write_wrapper(
        version_dir / "run-bridge.sh",
        interpreter,
        "bridge.py",
        mode=exec_mode,
        extra_env=log_env,
    )

    for path in version_dir.rglob("*"):
        if path.is_dir():
            _chmod(path, dir_mode)
        elif path.name.startswith("run-") or path.suffix == ".sh":
            _chmod(path, exec_mode)
        else:
            _chmod(path, file_mode)

    files = {}
    for path in sorted(version_dir.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            files[str(path.relative_to(version_dir))] = _sha256(path)
    manifest = {
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "python": interpreter.label,
        "python_argv": list(interpreter.argv),
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "group_read": group_read,
        "log": {
            "default_dir": str(Path.home() / ".skill-connect" / "logs"),
            "default_level": "info",
            "agent_max_bytes": 50 * 1024 * 1024,
            "bridge_max_bytes": 10 * 1024 * 1024,
            "group_read": group_read,
        },
        "files": files,
    }
    (version_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _chmod(version_dir / "manifest.json", file_mode)
    mode = _switch_current(runtime, version_dir)
    return {
        "prefix": str(prefix),
        "version": VERSION,
        "current": mode,
        "current_path": str(runtime / "current"),
        "current_target": _current_target(runtime, version_dir, mode),
        "manifest": manifest,
    }


def status(prefix: Path) -> dict[str, Any]:
    current = prefix.expanduser() / "runtime" / "current"
    manifest_path = current / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"no installed version at {current}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {
        "current": str(current),
        "version": manifest.get("version"),
        "protocol": manifest.get("protocol"),
        "python": manifest.get("python"),
        "installed_at": manifest.get("installed_at"),
        "group_read": manifest.get("group_read"),
    }


def rollback(prefix: Path, version: str) -> dict[str, Any]:
    prefix = prefix.expanduser().resolve()
    runtime = prefix / "runtime"
    version_dir = runtime / "versions" / version
    if not version_dir.is_dir():
        raise SystemExit(f"version not installed: {version_dir}")
    mode = _switch_current(runtime, version_dir)
    return {
        "prefix": str(prefix),
        "version": version,
        "current": mode,
        "current_path": str(runtime / "current"),
        "current_target": _current_target(runtime, version_dir, mode),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m skill_connect.server")
    sub = parser.add_subparsers(dest="command", required=True)

    install_parser = sub.add_parser("install", help="install or reinstall a server version")
    install_parser.add_argument("--prefix", default="~/.skill-connect")
    install_parser.add_argument(
        "--python",
        default="auto",
        help="interpreter path, or a version such as 3.12 to resolve through uv (default: auto)",
    )
    install_parser.add_argument(
        "--uv-python",
        default=None,
        help="run agent/bridge through `uv run --no-project --python <version> python` "
        "instead of a fixed interpreter path",
    )
    install_parser.add_argument("--force", action="store_true")
    install_parser.add_argument(
        "--print-ssh-hardening",
        action="store_true",
        help="print an optional authorized_keys forced-command example (disabled by default)",
    )
    install_parser.add_argument(
        "--no-group-read",
        dest="group_read",
        action="store_false",
        help="keep server files private to the owner instead of group-readable",
    )

    status_parser = sub.add_parser("status", help="show the current server version")
    status_parser.add_argument("--prefix", default="~/.skill-connect")

    rollback_parser = sub.add_parser("rollback", help="switch to an installed version")
    rollback_parser.add_argument("--prefix", default="~/.skill-connect")
    rollback_parser.add_argument("--version", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 8):  # noqa: UP036 - only the installer needs to start
        raise SystemExit("run the installer with Python 3.8 or newer")
    args = build_parser().parse_args(argv)
    if args.command == "install":
        result = install(
            prefix=Path(args.prefix),
            python=args.python,
            uv_python=args.uv_python,
            force=args.force,
            group_read=args.group_read,
        )
        print(f"installed skill-connect {result['version']} at {result['prefix']}")
        if result["current"] == "symlink":
            print(f"{result['current_path']} -> {result['current_target']}")
        else:
            print(f"{result['current_path']} (copy of {result['current_target']})")
        print(f'CIW: load("{result["prefix"]}/runtime/current/skill/load.il")')
        if args.print_ssh_hardening:
            print(
                "optional authorized_keys hardening "
                '(opt-in; do not apply to your normal login key): command="'
                + result["prefix"]
                + '/runtime/current/run-bridge.sh",no-pty,no-port-forwarding <public-key>'
            )
        return 0
    if args.command == "status":
        info = status(Path(args.prefix))
        for key, value in info.items():
            print(f"{key}: {value}")
        return 0
    if args.command == "rollback":
        result = rollback(Path(args.prefix), args.version)
        if result["current"] == "symlink":
            print(f"{result['current_path']} -> {result['current_target']}")
        else:
            print(f"{result['current_path']} (copy of {result['current_target']})")
        return 0
    return 2
