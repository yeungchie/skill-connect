"""Configure the server-side entrypoint and linked assets under ``~/.skill-connect``.

This command no longer copies code or manages versions.  It writes one
generated ``run-python.sh`` entrypoint, creates ``config.toml`` on first use,
and links the bash and SKILL asset directories from the current checkout into
``server/``.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import PROTOCOL_VERSION, _runtime, _toml
from . import __version__ as VERSION
from ._compat import write_text_lf
from .i18n import (
    add_language_options,
    detect_language,
    finalize_parser,
    parser_class,
    prescan_language,
    resolve_language,
    strings_for,
)

MIN_PYTHON = (3, 8)
ASSETS = Path(__file__).resolve().parent / "assets"
DEFAULT_PREFIX = "~/.skill-connect"
SERVER_DIR_NAME = "server"
ENTRYPOINT_NAME = "run-python.sh"
TOML_NAME = "config.toml"
BASH_LINK_NAME = "bash"
SKILL_LINK_NAME = "skill"
LINK_NAMES = (BASH_LINK_NAME, SKILL_LINK_NAME)


def _toml_template(prefix: Path, runtime_dir: Path) -> str:
    """生成首份 ``config.toml``，路径直接使用当前用户的实际位置。"""

    log_dir = prefix / "logs"
    return (
        "# Server-side defaults for skill-connect Agent and Bridge.\n"
        "#\n"
        "# The Python interpreter is defined by ./run-python.sh. Change it with:\n"
        "#   skill-connect-server install --python /path/to/python\n"
        "#\n"
        "# Optional values below are commented out; uncomment to override.\n"
        "\n"
        "[server]\n"
        f'log_dir = "{log_dir}"\n'
        '# log_level = "info"\n'
        "# log_max_bytes = 52428800\n"
        "# log_code = true\n"
        '# function_cache_prefixes = ["db", "ge"]\n'
        f'runtime_dir = "{runtime_dir}"\n'
    )


@dataclass(frozen=True)
class Interpreter:
    """A command prefix that runs Python 3.8+.

    ``argv`` is everything before the script path, so both a plain interpreter
    and ``uv run --python 3.8 python`` fit the same shape.
    """

    argv: tuple[str, ...]
    label: str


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


def _find_uv() -> str | None:
    override = os.environ.get("SKILL_CONNECT_UV")
    candidates = [override, shutil.which("uv"), str(Path.home() / ".local/bin/uv")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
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

    ``--no-project`` is required here: the entrypoint inherits the CIW working
    directory, and without it uv would create ``.venv`` next to a stray
    ``pyproject.toml``.  The final ``python`` makes uv run an explicit
    interpreter command instead of treating the Agent entry as a script.
    """

    argv = (uv, "run", "--no-project", "--python", spec, "python")
    return Interpreter(argv=argv, label=f"uv run --no-project --python {spec} python")


def resolve_interpreter(spec: str | None, *, uv_python: str | None = None) -> Interpreter:
    """Resolve ``--python`` to a command that runs Python 3.8+.

    ``auto`` prefers the interpreter running the installer. A version such as
    ``3.8`` or ``3.12`` is resolved through uv to an absolute interpreter path,
    so the generated entrypoint never needs a project environment.
    """

    if uv_python:
        if spec and spec != "auto":
            raise SystemExit("--python and --uv-python are mutually exclusive")
        if not re.fullmatch(r"[A-Za-z0-9._@+-]+", uv_python):
            raise SystemExit(f"--uv-python expects a version such as 3.8, got {uv_python!r}")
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
            # --python 是“解释器”而不是“命令”：像 `uv run --python=3.8`
            # 这样的前缀会写进 entrypoint，多一层进程且依赖运行时 uv，直接拒绝。
            if any(character.isspace() for character in spec):
                raise SystemExit(
                    f"--python expects an interpreter path or version, not a command: {spec!r}; "
                    "use --python 3.8, --uv-python 3.8, or run the installer itself "
                    "with uv (`uv run --no-project --with skill-connect "
                    "--python 3.8 python -m ...`)"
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
            "Pass --python /path/to/python3.8 (or install uv and pass --python 3.8)"
        )
    path = _uv_python(uv, "3.8")
    fallback = Interpreter(argv=(path,), label=f"uv python 3.8 ({path})")
    version = _version_of(fallback)
    if version < MIN_PYTHON:
        raise SystemExit(f"{fallback.label} resolved to Python {version[0]}.{version[1]}")
    return fallback


def _entrypoint_text(
    interpreter: Interpreter,
    *,
    group_read: bool,
    bytecode_cache: bool = False,
) -> str:
    parts = " ".join(shlex.quote(part) for part in interpreter.argv)
    # 服务端源码可能放在只读或共享目录，运行期默认不写 __pycache__；
    # 需要缓存时才显式放开，并清掉可能从外部继承的禁用开关。
    if bytecode_cache:
        cache_lines = "# bytecode cache: enabled\nunset PYTHONDONTWRITEBYTECODE\n"
    else:
        cache_lines = (
            "# bytecode cache: disabled (server sources stay read-only)\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
        )
    return (
        "#!/bin/sh\n"
        "# Generated by skill-connect-server install; re-run install to change.\n"
        f"# interpreter: {interpreter.label}\n"
        "set -eu\n"
        f"export SKILL_CONNECT_LOG_GROUP_READ={'1' if group_read else '0'}\n"
        f"{cache_lines}"
        f'exec {parts} "$@"\n'
    )


def _write_entrypoint(
    path: Path,
    interpreter: Interpreter,
    *,
    group_read: bool,
    mode: int,
    bytecode_cache: bool = False,
) -> None:
    write_text_lf(
        path,
        _entrypoint_text(
            interpreter,
            group_read=group_read,
            bytecode_cache=bytecode_cache,
        ),
    )
    _chmod(path, mode)


def _entrypoint_argv(text: str) -> list[str]:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("exec "):
            continue
        parts = shlex.split(stripped[5:])
        if parts and parts[-1] == "$@":
            parts.pop()
        return parts
    return []


def _link_asset(source: Path, link: Path) -> Path:
    """把 server/ 下的入口链接到当前 checkout 的对应资产。"""

    if not source.exists():
        raise SystemExit(f"missing server asset: {source}")
    target = source.resolve()
    if link.is_symlink():
        try:
            current = Path(os.readlink(link))
        except OSError:
            current = None
        if current is not None:
            if not current.is_absolute():
                current = link.parent / current
            if current.resolve() == target:
                return target
        link.unlink()
    elif link.exists():
        if link.is_dir():
            raise SystemExit(f"cannot replace directory with a symlink: {link}")
        link.unlink()
    try:
        os.symlink(target, link)
    except OSError as exc:
        raise SystemExit(
            f"cannot create symlink {link} -> {target}: {exc}; "
            "the server directory must support symlinks"
        ) from exc
    return target


def _ensure_server_toml(path: Path, text: str, mode: int) -> bool:
    if path.exists():
        return False
    write_text_lf(path, text)
    _chmod(path, mode)
    return True


def load_line(prefix: Path) -> str:
    path = prefix.expanduser().resolve() / SERVER_DIR_NAME / SKILL_LINK_NAME / "load.il"
    return f'SKILL: load("{path}")'


def install(
    *,
    prefix: Path,
    python: str | None = "auto",
    uv_python: str | None = None,
    group_read: bool = True,
    bytecode_cache: bool = False,
) -> dict[str, Any]:
    interpreter = resolve_interpreter(python, uv_python=uv_python)
    dir_mode, file_mode, exec_mode = _modes(group_read)
    prefix = prefix.expanduser().resolve()
    server_dir = prefix / SERVER_DIR_NAME
    server_dir.mkdir(parents=True, exist_ok=True)
    _chmod(prefix, dir_mode)
    _chmod(server_dir, dir_mode)

    entrypoint = server_dir / ENTRYPOINT_NAME
    _write_entrypoint(
        entrypoint,
        interpreter,
        group_read=group_read,
        bytecode_cache=bytecode_cache,
        mode=exec_mode,
    )

    toml_path = server_dir / TOML_NAME
    toml_created = _ensure_server_toml(
        toml_path,
        _toml_template(prefix, _runtime.runtime_dir()),
        file_mode,
    )

    links: dict[str, str] = {}
    for name in LINK_NAMES:
        links[name] = str(_link_asset(ASSETS / name, server_dir / name))

    return {
        "prefix": str(prefix),
        "server_dir": str(server_dir),
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "entrypoint": str(entrypoint),
        "interpreter": list(interpreter.argv),
        "bytecode_cache": bytecode_cache,
        "toml": str(toml_path),
        "toml_created": toml_created,
        "links": links,
        "load": load_line(prefix),
    }


def _read_server_table(path: Path) -> dict[str, Any]:
    try:
        document = _toml.loads(path.read_text(encoding="utf-8"))
    except (OSError, _toml.TOMLDecodeError):
        return {}
    section = document.get("server")
    return section if isinstance(section, dict) else {}


def status(prefix: Path) -> dict[str, Any]:
    prefix = prefix.expanduser().resolve()
    server_dir = prefix / SERVER_DIR_NAME
    entrypoint = server_dir / ENTRYPOINT_NAME
    toml_path = server_dir / TOML_NAME
    if not entrypoint.is_file():
        raise SystemExit(f"no server entrypoint at {entrypoint}; run install first")
    text = entrypoint.read_text(encoding="utf-8")
    argv = _entrypoint_argv(text)
    links: dict[str, str] = {}
    for name in LINK_NAMES:
        link = server_dir / name
        if link.is_symlink():
            target = os.readlink(link)
            resolved = Path(target)
            if not resolved.is_absolute():
                resolved = link.parent / resolved
            suffix = "" if resolved.exists() else " (missing target)"
            links[name] = f"{target}{suffix}"
        elif link.exists():
            links[name] = f"{link} (not a symlink)"
        else:
            links[name] = "missing"
    return {
        "prefix": str(prefix),
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "entrypoint": str(entrypoint),
        "interpreter": " ".join(shlex.quote(part) for part in argv),
        # 旧版入口没有写入禁用语句，按允许缓存处理，如实反映当前行为。
        "bytecode_cache": "export PYTHONDONTWRITEBYTECODE=1" not in text,
        "toml": str(toml_path),
        "config": _read_server_table(toml_path) if toml_path.is_file() else {},
        "links": links,
        "load": load_line(prefix),
    }


def build_parser(lang: str | None = None) -> argparse.ArgumentParser:
    lang = lang or detect_language()
    strings = strings_for(lang)
    parsers: list[argparse.ArgumentParser] = []

    def add_subparser(
        parent_sub: Any,
        name: str,
        *,
        help_key: str,
        description_key: str,
    ) -> argparse.ArgumentParser:
        child = parent_sub.add_parser(
            name,
            help=strings[help_key],
            description=strings[description_key],
        )
        parsers.append(child)
        return child

    parser = parser_class(lang)(
        prog="python -m skill_connect.server",
        description=strings["server_description"],
    )
    sub = parser.add_subparsers(dest="command", required=True, title=strings["commands"])

    install_parser = add_subparser(
        sub,
        "install",
        help_key="server_install_help",
        description_key="server_install_description",
    )
    install_parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=strings["server_prefix"],
    )
    install_parser.add_argument(
        "--python",
        default="auto",
        help=strings["server_python"],
    )
    install_parser.add_argument(
        "--uv-python",
        default=None,
        help=strings["server_uv_python"],
    )
    install_parser.add_argument(
        "--print-ssh-hardening",
        action="store_true",
        help=strings["server_print_ssh_hardening"],
    )
    install_parser.add_argument(
        "--no-group-read",
        dest="group_read",
        action="store_false",
        help=strings["server_no_group_read"],
    )
    install_parser.add_argument(
        "--allow-bytecode-cache",
        dest="bytecode_cache",
        action="store_true",
        help=strings["server_allow_bytecode_cache"],
    )

    status_parser = add_subparser(
        sub,
        "status",
        help_key="server_status_help",
        description_key="server_status_description",
    )
    status_parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=strings["server_prefix"],
    )

    path_parser = add_subparser(
        sub,
        "path",
        help_key="server_path_help",
        description_key="server_path_description",
    )
    path_parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=strings["server_prefix"],
    )

    add_language_options(parser, strings)
    finalize_parser(parser, strings, positional_title=strings["commands"])
    for child in parsers:
        add_language_options(child, strings, suppress_default=True)
        finalize_parser(child, strings, positional_title=strings["positional"])
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < MIN_PYTHON:
        raise SystemExit(f"run the installer with Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer")
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser(prescan_language(arguments))
    args = parser.parse_args(arguments)
    resolve_language(args, parser)
    if args.command == "install":
        result = install(
            prefix=Path(args.prefix),
            python=args.python,
            uv_python=args.uv_python,
            group_read=args.group_read,
            bytecode_cache=args.bytecode_cache,
        )
        print(f"installed skill-connect {result['version']} at {result['server_dir']}")
        interpreter = " ".join(shlex.quote(part) for part in result["interpreter"])
        print(f"entrypoint: {result['entrypoint']} -> {interpreter}")
        for name, target in result["links"].items():
            print(f"{name}: {target}")
        print(result["load"])
        if args.print_ssh_hardening:
            print(
                "optional authorized_keys hardening "
                '(opt-in; do not apply to your normal login key): command="'
                + result["prefix"]
                + '/server/bash/run-bridge.sh",no-pty,no-port-forwarding <public-key>'
            )
        return 0
    if args.command == "status":
        info = status(Path(args.prefix))
        for key in ("prefix", "version", "protocol", "entrypoint", "interpreter"):
            print(f"{key}: {info[key]}")
        print(f"bytecode_cache: {'enabled' if info['bytecode_cache'] else 'disabled'}")
        print(f"config.toml: {info['toml']}")
        config = info["config"]
        if config:
            print("config: " + ", ".join(f"{key}={value}" for key, value in config.items()))
        else:
            print("config: (defaults)")
        for name, target in info["links"].items():
            print(f"{name}: {target}")
        print(info["load"])
        return 0
    if args.command == "path":
        print(load_line(Path(args.prefix)))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
