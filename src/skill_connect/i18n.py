"""Help-text language detection and translations for skill-connect CLIs."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from typing import Any, NoReturn

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "usage": "Usage: ",
        "positional": "Positional Arguments",
        "options": "Options",
        "commands": "Commands",
        "help": "show this help message and exit",
        "force_zh": "Force Chinese help.",
        "force_en": "Force English help.",
        "error_label": "error",
        "language_conflict": "--zh and --en are mutually exclusive",
        # skill-connect client
        "client_description": "Connect to SKILL instances and run commands.",
        "client_config": (
            "path to skill-connect.toml (default: search upward from current directory)"
        ),
        "client_profile": "profile name in the config file (default: current.profile)",
        "client_command_init": "create skill-connect.toml",
        "client_init_description": "Create a skill-connect.toml config file.",
        "client_init_directory": (
            "directory in which to create skill-connect.toml (default: current directory)"
        ),
        "client_host": ("SSH destination: host name, IP, or Host alias from ~/.ssh/config"),
        "client_host_bypass": (
            "SSH destination: host name, IP, or Host alias from ~/.ssh/config "
            "(bypasses config file)"
        ),
        "client_user_target": "SSH user for --host",
        "client_user_init": "SSH user for the remote server",
        "client_user_profile": "SSH user for this server",
        "client_key": "SSH private key path",
        "client_local_init": "create a local-mode profile instead of SSH",
        "client_local_target": "use local transport without reading a config file",
        "client_init_force": "overwrite an existing skill-connect.toml",
        "client_command_sessions": "list live instances",
        "client_sessions_description": "List live SKILL instances on the selected server.",
        "client_sessions_json": "print instances as JSON",
        "client_command_exec": "execute SKILL in the selected instance",
        "client_exec_description": "Execute SKILL code in the selected instance.",
        "client_exec_skill_code": "SKILL expression or code to execute",
        "client_exec_timeout": "execution timeout in seconds (default: 30)",
        "client_exec_no_queue": "reject immediately when the instance is busy instead of queuing",
        "client_exec_json": "print detailed result as JSON",
        "client_exec_verbose": "print detailed result information",
        "client_exec_output": "write the output to a file instead of stdout",
        "client_command_run": "run a command on the selected server",
        "client_run_description": "Run a command on the selected server.",
        "client_run_command": "command and arguments to execute",
        "client_run_timeout": "execution timeout in seconds (default: none)",
        "client_run_shell": "execute a single command string through the server shell",
        "client_run_text": "decode command output as text",
        "client_run_encoding": "text encoding for command I/O (implies text mode)",
        "client_run_errors": "text decoding error handler (implies text mode)",
        "client_run_cwd": "working directory on the server",
        "client_trace": "print protocol trace frames to stderr",
        "client_command_status": "show config and selection",
        "client_status_description": (
            "Show the effective local configuration and selected instance."
        ),
        "client_status_json": "print status as JSON",
        "client_command_busy": "query the selected instance",
        "client_busy_description": "Query whether the selected instance is busy.",
        "client_busy_timeout": "liveness probe timeout in seconds (default: 1)",
        "client_busy_json": "print busy status as JSON",
        "client_command_query": "query a request receipt",
        "client_query_description": "Query a request receipt by request ID.",
        "client_query_request_id": "request ID to look up",
        "client_query_json": "print the receipt as JSON",
        "client_query_full": "print the full result value instead of a preview",
        "client_query_output": "write the result value to a file instead of stdout",
        "client_command_config": "manage skill-connect.toml",
        "client_config_description": (
            "Manage profiles and instance selection in skill-connect.toml."
        ),
        "client_command_profile": "manage server profiles",
        "client_profile_description": "Manage server profiles in skill-connect.toml.",
        "client_profile_add_help": "add or replace a profile",
        "client_profile_add_description": "Add or replace a profile.",
        "client_profile_name": "profile name",
        "client_inline": "inline result budget in bytes (default: 256 KiB)",
        "client_chunk": "result chunk size in bytes (default: 64 KiB)",
        "client_local_profile": "use local transport instead of SSH",
        "client_profile_list_help": "list profiles",
        "client_profile_list_description": "List profiles.",
        "client_profile_remove_help": "remove a profile",
        "client_profile_remove_description": "Remove a profile.",
        "client_profile_remove_name": "profile name to remove",
        "client_profile_use_help": "select the active profile",
        "client_profile_use_description": "Select the active profile.",
        "client_profile_use_name": "profile name to activate",
        "client_command_instance": "manage the selected instance",
        "client_instance_description": "Manage the selected instance in skill-connect.toml.",
        "client_instance_use_help": "select the instance code for the current profile",
        "client_instance_use_description": "Select the instance code for the current profile.",
        "client_instance_code": "instance code (hyphens are optional)",
        "client_instance_clear_help": "clear the selected instance for the current profile",
        "client_instance_clear_description": (
            "Clear the selected instance for the current profile."
        ),
        "client_target_code": "target instance code (overrides config)",
        "client_target_label": "target instance label (overrides config)",
        # skill-connect-server
        "server_description": "Install or inspect the skill-connect server runtime.",
        "server_install_help": (
            "write run-python.sh and link the server assets and shims (no code is copied)"
        ),
        "server_install_description": (
            "Write run-python.sh, create config.toml, and link the server assets and shims."
        ),
        "server_prefix": "installation root (default: ~/.skill-connect)",
        "server_python": (
            "interpreter path, or a version such as 3.8 to resolve through uv (default: auto)"
        ),
        "server_uv_python": (
            "run agent/bridge through `uv run --no-project --python <version> python` "
            "instead of a fixed interpreter path"
        ),
        "server_print_ssh_hardening": (
            "print an optional authorized_keys forced-command example (disabled by default)"
        ),
        "server_no_group_read": (
            "keep server files private to the owner instead of group-readable"
        ),
        "server_allow_bytecode_cache": (
            "allow Python to write __pycache__ next to server sources (disabled by default)"
        ),
        "server_status_help": "show the configured entrypoint and links",
        "server_status_description": "Show the configured entrypoint, links, and server config.",
        "server_path_help": "print the installed load() line",
        "server_path_description": "Print the SKILL load() line for the installed server.",
        # agent / bridge shared options
        "runtime_dir_help": "runtime directory (default: config.toml or per-user runtime)",
        "log_dir_help": "log root directory (default: ~/.skill-connect/logs)",
        "log_level_help": "log level: debug, info, warning, error, or off",
        "log_max_bytes_help": "maximum size of each log file in bytes",
        # agent
        "agent_description": "skill-connect Agent",
        "agent_transport": "agent transport backend (choices: unix)",
        "agent_label": "instance label shown to clients",
        "agent_code": "instance code (generated by the agent when omitted)",
        "agent_ciw_pid": "Virtuoso CIW process ID (default: parent PID)",
        "agent_log_code": "record generated SKILL code in the server log (default: on)",
        # bridge
        "bridge_description": "skill-connect Bridge",
        "bridge_no_group_read": "make Bridge logs owner-only instead of group-readable",
        "bridge_log_code": "record Client.run commands in the server log (default: on)",
    },
    "zh": {
        "usage": "用法: ",
        "positional": "位置参数",
        "options": "选项",
        "commands": "命令",
        "help": "显示此帮助并退出",
        "force_zh": "强制显示中文帮助。",
        "force_en": "强制显示英文帮助。",
        "error_label": "错误",
        "language_conflict": "--zh 与 --en 互斥",
        # skill-connect client
        "client_description": "连接 SKILL 实例并执行命令。",
        "client_config": "skill-connect.toml 的路径（默认从当前目录向上查找）",
        "client_profile": "配置文件中的 profile 名称（默认 current.profile）",
        "client_command_init": "创建 skill-connect.toml",
        "client_init_description": "创建 skill-connect.toml 配置文件。",
        "client_init_directory": "生成 skill-connect.toml 的目录（默认当前目录）",
        "client_host": "SSH 目标：主机名、IP 或 ~/.ssh/config 中的 Host 别名",
        "client_host_bypass": (
            "SSH 目标：主机名、IP 或 ~/.ssh/config 中的 Host 别名（绕过配置文件）"
        ),
        "client_user_target": "--host 使用的 SSH 用户",
        "client_user_init": "远程服务器的 SSH 用户",
        "client_user_profile": "该服务器的 SSH 用户",
        "client_key": "SSH 私钥路径",
        "client_local_init": "创建本机模式 profile，不使用 SSH",
        "client_local_target": "使用本机传输，不读取配置文件",
        "client_init_force": "覆盖已存在的 skill-connect.toml",
        "client_command_sessions": "列出存活实例",
        "client_sessions_description": "列出所选服务器上的存活 SKILL 实例。",
        "client_sessions_json": "以 JSON 输出实例列表",
        "client_command_exec": "在所选实例中执行 SKILL",
        "client_exec_description": "在所选实例中执行 SKILL 代码。",
        "client_exec_skill_code": "要执行的 SKILL 表达式或代码",
        "client_exec_timeout": "执行超时时间，秒（默认 30）",
        "client_exec_no_queue": "实例忙碌时立即拒绝而不排队",
        "client_exec_json": "以 JSON 输出详细结果",
        "client_exec_verbose": "输出多行详细结果信息",
        "client_exec_output": "将输出写入文件而不是 stdout",
        "client_command_run": "在所选服务器上执行命令",
        "client_run_description": "在所选服务器上执行命令。",
        "client_run_command": "要执行的命令及参数",
        "client_run_timeout": "执行超时时间，秒（默认不限制）",
        "client_run_shell": "通过服务端 shell 执行单条命令字符串",
        "client_run_text": "将命令输出解码为文本",
        "client_run_encoding": "命令输入输出使用的文本编码（隐含文本模式）",
        "client_run_errors": "文本解码错误处理方式（隐含文本模式）",
        "client_run_cwd": "服务端工作目录",
        "client_trace": "向 stderr 输出协议跟踪帧",
        "client_command_status": "显示配置与当前选择",
        "client_status_description": "显示当前生效的本地配置与实例选择。",
        "client_status_json": "以 JSON 输出状态",
        "client_command_busy": "查询所选实例是否忙碌",
        "client_busy_description": "查询所选实例是否忙碌。",
        "client_busy_timeout": "存活探测超时时间，秒（默认 1）",
        "client_busy_json": "以 JSON 输出忙碌状态",
        "client_command_query": "查询请求回执",
        "client_query_description": "按请求 ID 查询请求回执。",
        "client_query_request_id": "要查询的请求 ID",
        "client_query_json": "以 JSON 输出回执",
        "client_query_full": "输出完整结果值而不是预览",
        "client_query_output": "将结果值写入文件而不是 stdout",
        "client_command_config": "管理 skill-connect.toml",
        "client_config_description": "管理 skill-connect.toml 中的 profile 与实例选择。",
        "client_command_profile": "管理服务器 profile",
        "client_profile_description": "管理 skill-connect.toml 中的服务器 profile。",
        "client_profile_add_help": "添加或替换 profile",
        "client_profile_add_description": "添加或替换 profile。",
        "client_profile_name": "profile 名称",
        "client_inline": "结果内联预算，字节（默认 256 KiB）",
        "client_chunk": "结果分块大小，字节（默认 64 KiB）",
        "client_local_profile": "使用本机传输，不使用 SSH",
        "client_profile_list_help": "列出 profile",
        "client_profile_list_description": "列出 profile。",
        "client_profile_remove_help": "移除 profile",
        "client_profile_remove_description": "移除 profile。",
        "client_profile_remove_name": "要移除的 profile 名称",
        "client_profile_use_help": "选择当前 profile",
        "client_profile_use_description": "选择当前 profile。",
        "client_profile_use_name": "要激活的 profile 名称",
        "client_command_instance": "管理当前选中的实例",
        "client_instance_description": "管理 skill-connect.toml 中选中的实例。",
        "client_instance_use_help": "为当前 profile 选择实例 code",
        "client_instance_use_description": "为当前 profile 选择实例 code。",
        "client_instance_code": "实例 code（连字符可省略）",
        "client_instance_clear_help": "清除当前 profile 选中的实例",
        "client_instance_clear_description": "清除当前 profile 选中的实例。",
        "client_target_code": "目标实例 code（覆盖配置）",
        "client_target_label": "目标实例 label（覆盖配置）",
        # skill-connect-server
        "server_description": "安装或检查 skill-connect 服务端运行时。",
        "server_install_help": "生成 run-python.sh 并链接服务端资产与启动脚本（不复制代码）",
        "server_install_description": (
            "生成 run-python.sh、创建 config.toml 并链接服务端资产与启动脚本。"
        ),
        "server_prefix": "安装根目录（默认 ~/.skill-connect）",
        "server_python": "解释器路径，或由 uv 解析的版本号如 3.8（默认 auto）",
        "server_uv_python": (
            "通过 `uv run --no-project --python <version> python` 运行 agent/bridge，"
            "而不是固定解释器路径"
        ),
        "server_print_ssh_hardening": "输出可选的 authorized_keys 强制命令示例（默认关闭）",
        "server_no_group_read": "服务端文件仅所有者可读，不启用同组可读",
        "server_allow_bytecode_cache": "允许 Python 在服务端源码旁写入 __pycache__（默认关闭）",
        "server_status_help": "显示配置的入口与链接",
        "server_status_description": "显示配置的入口、链接与服务端配置。",
        "server_path_help": "输出安装后的 load() 行",
        "server_path_description": "输出安装后的 SKILL load() 行。",
        # agent / bridge shared options
        "runtime_dir_help": "运行时目录（默认来自 config.toml 或按用户运行时目录）",
        "log_dir_help": "日志根目录（默认 ~/.skill-connect/logs）",
        "log_level_help": "日志级别：debug、info、warning、error 或 off",
        "log_max_bytes_help": "单个日志文件的最大字节数",
        # agent
        "agent_description": "skill-connect Agent",
        "agent_transport": "Agent 传输后端（可选：unix）",
        "agent_label": "展示给客户端的实例 label",
        "agent_code": "实例 code（省略时由 Agent 生成）",
        "agent_ciw_pid": "Virtuoso CIW 进程 ID（默认父进程 PID）",
        "agent_log_code": "在服务端日志中记录生成的 SKILL 代码（默认开启）",
        # bridge
        "bridge_description": "skill-connect Bridge",
        "bridge_no_group_read": "Bridge 日志仅所有者可读，不启用同组可读",
        "bridge_log_code": "在服务端日志中记录 Client.run 命令（默认开启）",
    },
}


def detect_language() -> str:
    lang = os.environ.get("LANG", "").strip().lower()
    if lang.startswith("zh"):
        return "zh"
    return "en"


def prescan_language(argv: Sequence[str]) -> str | None:
    for arg in argv:
        if arg == "--":
            break
        if arg == "--zh":
            return "zh"
        if arg == "--en":
            return "en"
    return None


def strings_for(lang: str) -> dict[str, str]:
    return TEXTS.get(lang, TEXTS["en"])


class _LocalizedFormatter(argparse.RawDescriptionHelpFormatter):
    usage_prefix = "Usage: "

    def add_usage(
        self,
        usage: Any,
        actions: Any,
        groups: Any,
        prefix: str | None = None,
    ) -> None:
        super().add_usage(
            usage,
            actions,
            groups,
            prefix=self.usage_prefix if prefix is None else prefix,
        )


class _LocalizedParser(argparse.ArgumentParser):
    _strings: dict[str, str] = TEXTS["en"]
    _formatter_cls: type[argparse.HelpFormatter] = argparse.RawDescriptionHelpFormatter

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("formatter_class", self._formatter_cls)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: {self._strings['error_label']}: {message}\n")


_CLASSES: dict[str, type[argparse.ArgumentParser]] = {}


def parser_class(lang: str) -> type[argparse.ArgumentParser]:
    key = "zh" if lang == "zh" else "en"
    cached = _CLASSES.get(key)
    if cached is not None:
        return cached
    strings = TEXTS[key]
    formatter = type(
        f"LocalizedFormatter_{key}",
        (_LocalizedFormatter,),
        {"usage_prefix": strings["usage"]},
    )
    cls = type(
        f"LocalizedParser_{key}",
        (_LocalizedParser,),
        {"_strings": strings, "_formatter_cls": formatter},
    )
    _CLASSES[key] = cls
    return cls


def add_language_options(
    parser: argparse.ArgumentParser,
    strings: dict[str, str],
    *,
    suppress_default: bool = False,
) -> None:
    default = argparse.SUPPRESS if suppress_default else False
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--zh", action="store_true", default=default, help=strings["force_zh"])
    group.add_argument("--en", action="store_true", default=default, help=strings["force_en"])


def finalize_parser(
    parser: argparse.ArgumentParser,
    strings: dict[str, str],
    *,
    positional_title: str | None = None,
) -> None:
    parser._positionals.title = positional_title or strings["positional"]
    parser._optionals.title = strings["options"]
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            action.help = strings["help"]


def resolve_language(args: argparse.Namespace, parser: argparse.ArgumentParser) -> str:
    zh = bool(getattr(args, "zh", False))
    en = bool(getattr(args, "en", False))
    lang = "zh" if zh else "en" if en else detect_language()
    if zh and en:
        parser.error(strings_for(lang)["language_conflict"])
    return lang
