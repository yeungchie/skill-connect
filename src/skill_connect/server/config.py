"""Read server-side defaults from ``~/.skill-connect/server/config.toml``.

Agent and Bridge are started by the ``run-python.sh`` entrypoint, so the
interpreter is already fixed before this module runs.  Everything here is
optional runtime configuration; a missing or broken file must not stop the
server from working.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .._internal import toml as _toml
from .._internal.env import test_server_home

DEFAULT_HOME = "~/.skill-connect"
CONFIG_NAME = "config.toml"
HEADLESS_SCRIPT_NAME = "headless.il"
HEADLESS_GUI_SCRIPT_NAME = "headless_gui.il"
VIRTUAL_GUI_LAUNCHER_NAME = "run-virtual-gui.sh"
ENV_PREFIX = "SKILL_CONNECT_HEADLESS_"
ENV_CODE = f"{ENV_PREFIX}CODE"
ENV_LABEL = f"{ENV_PREFIX}LABEL"
ENV_RUNTIME = f"{ENV_PREFIX}RUNTIME"
ENV_LOG_DIR = f"{ENV_PREFIX}LOG_DIR"
ENV_LOG_LEVEL = f"{ENV_PREFIX}LOG_LEVEL"
ENV_LOG_MAX_BYTES = f"{ENV_PREFIX}LOG_MAX_BYTES"
ENV_LOG_CODE = f"{ENV_PREFIX}LOG_CODE"
ENV_GUI_COMMAND = f"{ENV_PREFIX}GUI_COMMAND"
ENV_SCRIPT_NAME = f"{ENV_PREFIX}SCRIPT_NAME"
ENV_ORIGIN = f"{ENV_PREFIX}ORIGIN"
DEFAULT_GUI_SCREEN = "1280x800x24"


def home() -> Path:
    override = test_server_home()
    if override is not None:
        return override
    return Path(DEFAULT_HOME).expanduser()


def default_path() -> Path:
    return home() / "server" / CONFIG_NAME


def config_path() -> Path:
    override = os.environ.get("SKILL_CONNECT_SERVER_TOML")
    if override:
        return Path(override).expanduser()
    return default_path()


def load(path: str | Path | None = None) -> dict[str, Any]:
    """Return the ``[server]`` table; missing files yield an empty table."""

    target = Path(path).expanduser() if path is not None else config_path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        print(f"skill-connect: cannot read {target}: {exc}", file=sys.stderr)
        return {}
    try:
        document = _toml.loads(text)
    except _toml.TOMLDecodeError as exc:
        print(f"skill-connect: cannot parse {target}: {exc}", file=sys.stderr)
        return {}
    section = document.get("server")
    return section if isinstance(section, dict) else {}


def pick(cli_value: Any, env_name: str, config_value: Any) -> Any:
    """Resolve one setting as CLI > environment > ``config.toml``.

    环境变量存在时返回 ``None``，让原有的 env/默认值解析逻辑继续生效。
    """

    if cli_value is not None:
        return cli_value
    if os.environ.get(env_name):
        return None
    return config_value
