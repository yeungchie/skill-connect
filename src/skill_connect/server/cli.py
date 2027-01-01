"""Configure the server-side entrypoint and generated SKILL loader under ``~/.skill-connect``.

This command no longer copies code or manages versions.  It writes one
generated ``run-python.sh`` entrypoint, creates ``config.toml`` on first use,
and generates ``server/skill/load.il`` which loads ``skill-oo`` and the SKILL assets
from the current checkout.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.util
import os
import platform
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

from .. import PROTOCOL_VERSION
from .. import __version__ as VERSION
from .._internal import runtime as _runtime
from .._internal import toml as _toml
from .._internal.compat import write_text_lf
from .._internal.env import TEST_SERVER_HOME_ENV, test_server_home
from ..i18n import (
    add_language_options,
    detect_language,
    finalize_parser,
    parser_class,
    prescan_language,
    resolve_language,
    strings_for,
)
from .config import (
    ENV_CODE,
    ENV_LABEL,
    ENV_LOG_CODE,
    ENV_LOG_DIR,
    ENV_LOG_LEVEL,
    ENV_LOG_MAX_BYTES,
    ENV_RUNTIME,
    HEADLESS_GUI_SCRIPT_NAME,
    HEADLESS_SCRIPT_NAME,
    VIRTUAL_GUI_LAUNCHER_NAME,
)

MIN_PYTHON = (3, 8)
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ASSETS = PACKAGE_ROOT / "assets"
SOURCE_ROOT = PACKAGE_ROOT.parent
DEFAULT_HOME = "~/.skill-connect"
SERVER_DIR_NAME = "server"
ENTRYPOINT_NAME = "run-python.sh"
TOML_NAME = "config.toml"
SKILL_DIR_NAME = "skill"
SKILL_LOAD_NAME = "load.il"
GUI_WINDOW_MANAGER_CANDIDATES = (
    "metacity",
    "mutter",
    "kwin_x11",
    "openbox",
    "fluxbox",
    "icewm",
    "xfwm4",
)

# 入口统一清理继承的 CPython 环境变量；调用方不再用 env/PYTHONSAFEPATH 前缀。
_PYTHON_ENV_UNSET_GROUPS = (
    ("__PYVENV_LAUNCHER__", "PYTHONEXECUTABLE", "PYTHONHOME", "PYTHONPATH", "PYTHONSAFEPATH"),
    ("PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONNOUSERSITE", "PYTHONCASEOK"),
    ("PYTHONOPTIMIZE", "PYTHONDEBUG", "PYTHONINSPECT", "PYTHONVERBOSE", "PYTHONWARNINGS"),
    ("PYTHONIOENCODING", "PYTHONUTF8", "PYTHONCOERCECLOCALE", "PYTHONHASHSEED"),
    (
        "PYTHONMALLOC",
        "PYTHONFAULTHANDLER",
        "PYTHONTRACEMALLOC",
        "PYTHONDEVMODE",
        "PYTHONPERFSUPPORT",
    ),
    (
        "PYTHONBREAKPOINT",
        "PYTHONPROFILEIMPORTTIME",
        "PYTHONASYNCIODEBUG",
        "PYTHONPYCACHEPREFIX",
    ),
    ("PYTHONINTMAXSTRDIGITS", "PYTHONNODEBUGRANGES", "PYTHONDONTWRITEBYTECODE"),
)


def _install_prefix() -> Path:
    """返回服务端安装根；默认固定 ~/.skill-connect，测试可通过内部标记覆盖。"""

    override = test_server_home()
    if override is not None:
        return override
    return Path(DEFAULT_HOME).expanduser()


def _toml_template(prefix: Path, runtime_dir: Path) -> str:
    """生成首份 ``config.toml``，路径直接使用当前用户的实际位置。"""

    log_dir = prefix / "logs"
    return (
        "# Server-side defaults for skill-connect Agent and Bridge.\n"
        "#\n"
        "# The Python interpreter and module search path are captured by\n"
        "# ./run-python.sh when `skill-connect-server install` runs. Re-run\n"
        "# install from the Python environment you want the server to use.\n"
        "#\n"
        "# Below are generated values/defaults; commented entries are optional overrides.\n"
        "\n"
        "[server]\n"
        f'log_dir = "{log_dir}"\n'
        '# log_level = "info"\n'
        "# log_max_bytes = 52428800\n"
        "# log_code = true\n"
        '# function_cache_prefixes = ["db", "ge"]\n'
        "# x11_screenshot = true\n"
        "# x11_screen_scope = true\n"
        "x11_actions = false\n"
        "# x11_max_pixels = 16777216\n"
        "# x11_max_bytes = 33554432\n"
        f'runtime_dir = "{runtime_dir}"\n'
    )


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


def _snapshot_sys_path() -> list[str]:
    """Capture the installer's absolute sys.path entries in order."""

    entries: list[str] = []
    seen: set[str] = set()
    for raw in sys.path:
        if not isinstance(raw, str):
            continue
        path = os.getcwd() if raw == "" else raw
        normalized = os.path.abspath(path)
        if normalized in seen:
            continue
        seen.add(normalized)
        entries.append(normalized)
    source_root = os.path.abspath(str(SOURCE_ROOT))
    if source_root not in seen:
        entries.append(source_root)
    return entries


def _entrypoint_text(
    executable: str,
    python_path: list[str],
    *,
    group_read: bool,
    bytecode_cache: bool = False,
) -> str:
    # 服务端源码可能放在只读或共享目录，运行期默认不写 __pycache__；
    # 需要缓存时保持未设置；统一的 unset 已清掉可能从外部继承的开关。
    unset_lines = "".join(f"unset {' '.join(group)}\n" for group in _PYTHON_ENV_UNSET_GROUPS)
    if bytecode_cache:
        cache_lines = "# bytecode cache: enabled\n"
    else:
        cache_lines = (
            "# bytecode cache: disabled (server sources stay read-only)\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
        )
    pythonpath_line = ""
    if python_path:
        # 只使用安装时捕获的精确快照，不拼接运行时继承的 PYTHONPATH；
        # 避免 Agent 与 Bridge 因外部环境不同而加载到不同模块。
        pythonpath = shlex.quote(":".join(python_path))
        pythonpath_line = f"PYTHONPATH={pythonpath}\nexport PYTHONPATH\n"
    return (
        "#!/bin/sh\n"
        "# Generated by skill-connect-server install; re-run install to change.\n"
        f"# interpreter: {executable}\n"
        "set -eu\n"
        "# Clear inherited CPython settings so local and SSH launches stay identical.\n"
        f"{unset_lines}"
        f"export SKILL_CONNECT_LOG_GROUP_READ={'1' if group_read else '0'}\n"
        "export PYTHONSAFEPATH=1\n"
        f"{cache_lines}"
        f"{pythonpath_line}"
        f'exec {shlex.quote(executable)} "$@"\n'
    )


def _write_entrypoint(
    path: Path,
    executable: str,
    python_path: list[str],
    *,
    group_read: bool,
    mode: int,
    bytecode_cache: bool = False,
) -> None:
    write_text_lf(
        path,
        _entrypoint_text(
            executable,
            python_path,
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


def _skill_oo_dir() -> Path:
    """返回随依赖安装的 skill-oo 包目录，供服务端 SKILL 入口加载。"""

    try:
        skill_oo = importlib.import_module("skill_oo")
    except ModuleNotFoundError as exc:
        if exc.name != "skill_oo":
            raise
        raise SystemExit(
            "skill-oo package is not installed; install skill-connect with its dependencies"
        ) from None
    package_file = getattr(skill_oo, "__file__", None)
    if not package_file:
        raise SystemExit("skill-oo package has no files on disk")
    package_dir = Path(package_file).resolve().parent
    if not (package_dir / SKILL_LOAD_NAME).is_file():
        raise SystemExit(f"skill-oo package does not contain load.il: {package_dir}")
    return package_dir


def _skill_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _skill_loader_text(skill_oo_dir: Path, prefix: Path | None = None) -> str:
    """生成服务端 SKILL 入口：依次加载 skill-oo 与当前源码的 skill-connect。"""

    skill_oo_load = skill_oo_dir / SKILL_LOAD_NAME
    skill_connect_load = (ASSETS / SKILL_DIR_NAME / SKILL_LOAD_NAME).resolve()
    lines = ["; Generated by skill-connect-server install; re-run install to change."]
    default_home = Path(DEFAULT_HOME).expanduser().resolve()
    if prefix is not None:
        resolved_prefix = prefix.expanduser().resolve()
        if resolved_prefix != default_home:
            lines.append(
                f'setShellEnvVar("{TEST_SERVER_HOME_ENV}" "{_skill_escape(str(resolved_prefix))}")'
            )
    lines.append(f'load("{_skill_escape(str(skill_oo_load))}")')
    lines.append(f'load("{_skill_escape(str(skill_connect_load))}")')
    return "\n".join(lines) + "\n"


def _headless_skill_text(
    load_path: Path,
    *,
    serve: bool,
    stop_first: bool,
    suppress_display_save: bool = False,
) -> str:
    parts = [
        "; Generated by skill-connect-server install; re-run install to change.\n"
        "\n"
        "; .cdsinit or another startup script may have loaded skill-connect already.\n"
        'unless(findNamespace("ycSkillConnect")\n'
        f'    load("{_skill_escape(str(load_path))}")\n'
        ")\n"
        "\n"
        "let((code label runtime logDir logLevel logMaxBytes logCode)\n"
        f'    code = getShellEnvVar("{ENV_CODE}")\n'
        '    when(code && code == ""\n'
        "        code = nil\n"
        "    )\n"
        f'    label = getShellEnvVar("{ENV_LABEL}")\n'
        '    when(label && label == ""\n'
        "        label = nil\n"
        "    )\n"
        f'    runtime = getShellEnvVar("{ENV_RUNTIME}")\n'
        '    when(runtime && runtime == ""\n'
        "        runtime = nil\n"
        "    )\n"
        f'    logDir = getShellEnvVar("{ENV_LOG_DIR}")\n'
        '    when(logDir && logDir == ""\n'
        "        logDir = nil\n"
        "    )\n"
        f'    logLevel = getShellEnvVar("{ENV_LOG_LEVEL}")\n'
        '    when(logLevel && logLevel == ""\n'
        "        logLevel = nil\n"
        "    )\n"
        f'    logMaxBytes = getShellEnvVar("{ENV_LOG_MAX_BYTES}")\n'
        '    if(logMaxBytes && logMaxBytes != ""\n'
        "    then\n"
        "        logMaxBytes = atoi(logMaxBytes)\n"
        "    else\n"
        "        logMaxBytes = nil\n"
        "    )\n"
        f'    logCode = getShellEnvVar("{ENV_LOG_CODE}")\n'
        '    if(logCode && logCode == "0"\n'
        "    then\n"
        "        logCode = nil\n"
        "    else\n"
        "        logCode = t\n"
        "    )\n"
    ]
    if stop_first:
        parts.append("    ycSkillConnect::Stop()\n")
    if suppress_display_save:
        parts.append(
            "    ; 退出时显示资源若被视为已改动，Virtuoso 会弹 Save Display Information\n"
            "    ; 模态框阻塞 exit()；headless_gui 不需要保留显示资源改动，按官方开关丢弃。\n"
            '    envSetVal("layout" "drmSuppressSaveDialogBox" \'boolean t)\n'
        )
    parts.append(
        "    ycSkillConnect::Start(\n"
        "        ?code code\n"
        "        ?label label\n"
        "        ?runtime runtime\n"
        "        ?logDir logDir\n"
        "        ?logLevel logLevel\n"
        "        ?logMaxBytes logMaxBytes\n"
        "        ?logCode logCode\n"
        "    )\n"
    )
    if serve:
        parts.append("    ycSkillConnect::Serve()\n")
    parts.append(")\n\n; END\n")
    return "".join(parts)


def _headless_text(load_path: Path) -> str:
    """生成固定无头入口：按需加载服务端代码并透传环境变量参数。"""

    return _headless_skill_text(load_path, serve=True, stop_first=False)


def _headless_gui_text(load_path: Path) -> str:
    """生成 GUI 模式入口：只启动 Agent，由 GUI 事件循环泵 IPC。"""

    return _headless_skill_text(
        load_path,
        serve=False,
        stop_first=True,
        suppress_display_save=True,
    )


def _virtual_gui_launcher_text() -> str:
    """生成固定虚拟 GUI 启动器；Xvfb/窗口管理器在显式调用时才检查。"""

    return (
        "#!/bin/sh\n"
        "# Generated by skill-connect-server install; re-run install to change.\n"
        "set -eu\n"
        'here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
        'exec "$here/run-python.sh" -m skill_connect.server.virtual_gui "$@"\n'
    )


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _gui_capabilities(config: dict[str, Any]) -> dict[str, Any]:
    from ..agent.x11 import X11Config

    x11_config = X11Config.from_mapping(config)
    return {
        "x11": {
            "python_xlib": _module_available("Xlib"),
            "display": os.environ.get("DISPLAY") or None,
            "xauthority": os.environ.get("XAUTHORITY") or None,
            "screenshot": x11_config.screenshot_enabled,
            "screen_scope": x11_config.screen_scope_enabled,
            "actions": x11_config.actions_enabled,
        },
        "virtual_gui": {
            "xvfb": shutil.which("Xvfb"),
            "xvfb_run": shutil.which("xvfb-run"),
            "window_managers": [
                name for name in GUI_WINDOW_MANAGER_CANDIDATES if shutil.which(name)
            ],
        },
    }


def _ensure_server_toml(path: Path, text: str, mode: int) -> bool:
    if path.exists():
        return False
    write_text_lf(path, text)
    _chmod(path, mode)
    return True


def load_line(prefix: Path) -> str:
    path = prefix.expanduser().resolve() / SERVER_DIR_NAME / SKILL_DIR_NAME / SKILL_LOAD_NAME
    return f'SKILL: load("{_skill_escape(str(path))}")'


def install(
    *,
    group_read: bool = True,
    bytecode_cache: bool = False,
) -> dict[str, Any]:
    if sys.version_info[:2] < MIN_PYTHON:
        raise SystemExit(
            f"the installer is running on Python {sys.version_info[0]}.{sys.version_info[1]}; "
            f"skill-connect needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"
        )
    skill_oo_dir = _skill_oo_dir()
    executable = os.path.abspath(sys.executable)
    python_path = _snapshot_sys_path()
    dir_mode, file_mode, exec_mode = _modes(group_read)
    prefix = _install_prefix().resolve()
    server_dir = prefix / SERVER_DIR_NAME
    server_dir.mkdir(parents=True, exist_ok=True)
    _chmod(prefix, dir_mode)
    _chmod(server_dir, dir_mode)

    # 旧布局在 server/ 下维护 skill 软链接；升级时替换为生成的目录。
    skill_dir = server_dir / SKILL_DIR_NAME
    if skill_dir.is_symlink():
        skill_dir.unlink()
    skill_dir.mkdir(parents=True, exist_ok=True)
    _chmod(skill_dir, dir_mode)
    skill_load = skill_dir / SKILL_LOAD_NAME
    write_text_lf(skill_load, _skill_loader_text(skill_oo_dir, prefix))
    _chmod(skill_load, file_mode)
    headless_file = skill_dir / HEADLESS_SCRIPT_NAME
    write_text_lf(headless_file, _headless_text(skill_load))
    _chmod(headless_file, file_mode)
    headless_gui_file = skill_dir / HEADLESS_GUI_SCRIPT_NAME
    write_text_lf(headless_gui_file, _headless_gui_text(skill_load))
    _chmod(headless_gui_file, file_mode)
    virtual_gui_file = server_dir / VIRTUAL_GUI_LAUNCHER_NAME
    write_text_lf(virtual_gui_file, _virtual_gui_launcher_text())
    _chmod(virtual_gui_file, exec_mode)

    entrypoint = server_dir / ENTRYPOINT_NAME
    _write_entrypoint(
        entrypoint,
        executable,
        python_path,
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

    return {
        "prefix": str(prefix),
        "server_dir": str(server_dir),
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "entrypoint": str(entrypoint),
        "interpreter": executable,
        "bytecode_cache": bytecode_cache,
        "toml": str(toml_path),
        "toml_created": toml_created,
        "skill": str(skill_load),
        "headless": str(headless_file),
        "headless_gui": str(headless_gui_file),
        "virtual_gui": str(virtual_gui_file),
        "load": load_line(prefix),
    }


def _read_server_table(path: Path) -> dict[str, Any]:
    try:
        document = _toml.loads(path.read_text(encoding="utf-8"))
    except (OSError, _toml.TOMLDecodeError):
        return {}
    section = document.get("server")
    return section if isinstance(section, dict) else {}


def status() -> dict[str, Any]:
    prefix = _install_prefix().resolve()
    server_dir = prefix / SERVER_DIR_NAME
    entrypoint = server_dir / ENTRYPOINT_NAME
    toml_path = server_dir / TOML_NAME
    skill_load = server_dir / SKILL_DIR_NAME / SKILL_LOAD_NAME
    headless_file = server_dir / SKILL_DIR_NAME / HEADLESS_SCRIPT_NAME
    if not entrypoint.is_file():
        raise SystemExit(f"no server entrypoint at {entrypoint}; run install first")
    text = entrypoint.read_text(encoding="utf-8")
    argv = _entrypoint_argv(text)
    skill_status = str(skill_load)
    if not skill_load.is_file():
        skill_status += " (missing)"
    headless_status = str(headless_file)
    if not headless_file.is_file():
        headless_status += " (missing)"
    headless_gui_file = server_dir / SKILL_DIR_NAME / HEADLESS_GUI_SCRIPT_NAME
    headless_gui_status = str(headless_gui_file)
    if not headless_gui_file.is_file():
        headless_gui_status += " (missing)"
    virtual_gui_file = server_dir / VIRTUAL_GUI_LAUNCHER_NAME
    virtual_gui_status = str(virtual_gui_file)
    if not virtual_gui_file.is_file():
        virtual_gui_status += " (missing)"
    config = _read_server_table(toml_path) if toml_path.is_file() else {}
    return {
        "prefix": str(prefix),
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "python": platform.python_version(),
        "entrypoint": str(entrypoint),
        "interpreter": " ".join(shlex.quote(part) for part in argv),
        # 旧版入口没有写入禁用语句，按允许缓存处理，如实反映当前行为。
        "bytecode_cache": "export PYTHONDONTWRITEBYTECODE=1" not in text,
        "toml": str(toml_path),
        "config": config,
        "skill": skill_status,
        "headless": headless_status,
        "headless_gui": headless_gui_status,
        "virtual_gui": virtual_gui_status,
        "capabilities": _gui_capabilities(config),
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

    add_subparser(
        sub,
        "status",
        help_key="server_status_help",
        description_key="server_status_description",
    )
    add_subparser(
        sub,
        "path",
        help_key="server_path_help",
        description_key="server_path_description",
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
            group_read=args.group_read,
            bytecode_cache=args.bytecode_cache,
        )
        print(f"installed skill-connect {result['version']} at {result['server_dir']}")
        print(f"entrypoint: {result['entrypoint']} -> {result['interpreter']}")
        print(f"skill: {result['skill']}")
        print(f"headless: {result['headless']}")
        print(f"headless-gui: {result['headless_gui']}")
        print(f"virtual-gui: {result['virtual_gui']}")
        print(result["load"])
        if args.print_ssh_hardening:
            command = f"{shlex.quote(result['entrypoint'])} -m skill_connect.bridge"
            print(
                "optional authorized_keys hardening "
                '(opt-in; do not apply to your normal login key): command="'
                + command
                + '",no-pty,no-port-forwarding <public-key>'
            )
        return 0
    if args.command == "status":
        info = status()
        for key in ("prefix", "version", "protocol", "python", "entrypoint", "interpreter"):
            print(f"{key}: {info[key]}")
        print(f"bytecode_cache: {'enabled' if info['bytecode_cache'] else 'disabled'}")
        print(f"config.toml: {info['toml']}")
        config = info["config"]
        if config:
            print("config: " + ", ".join(f"{key}={value}" for key, value in config.items()))
        else:
            print("config: (defaults)")
        print(f"skill: {info['skill']}")
        print(f"headless: {info['headless']}")
        print(f"headless-gui: {info['headless_gui']}")
        print(f"virtual-gui: {info['virtual_gui']}")
        x11 = info["capabilities"]["x11"]
        x11_summary = (
            "x11: python-xlib={} display={} xauthority={} screenshot={} screen-scope={} actions={}"
        )
        print(
            x11_summary.format(
                "available" if x11["python_xlib"] else "unavailable",
                x11["display"] or "(unset)",
                x11["xauthority"] or "(unset)",
                "on" if x11["screenshot"] else "off",
                "on" if x11["screen_scope"] else "off",
                "on" if x11["actions"] else "off",
            )
        )
        gui = info["capabilities"]["virtual_gui"]
        print(
            "virtual-gui deps: Xvfb={} xvfb-run={} window-managers={}".format(
                gui["xvfb"] or "not found",
                gui["xvfb_run"] or "not found",
                ",".join(gui["window_managers"]) or "none",
            )
        )
        print(info["load"])
        return 0
    if args.command == "path":
        print(load_line(_install_prefix()))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
