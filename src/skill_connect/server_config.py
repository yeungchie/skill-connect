"""Read server-side defaults from ``~/.skill-connect/server/server.toml``.

Agent and Bridge are started by the ``run-python.sh`` entrypoint, so the
interpreter is already fixed before this module runs.  Everything here is
optional runtime configuration; a missing or broken file must not stop the
server from working.
"""

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

DEFAULT_HOME = "~/.skill-connect"
CONFIG_NAME = "server.toml"


def home() -> Path:
    return Path(os.environ.get("SKILL_CONNECT_HOME", DEFAULT_HOME)).expanduser()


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
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        print(f"skill-connect: cannot parse {target}: {exc}", file=sys.stderr)
        return {}
    section = document.get("server")
    return section if isinstance(section, dict) else {}


def pick(cli_value: Any, env_name: str, config_value: Any) -> Any:
    """Resolve one setting as CLI > environment > ``server.toml``.

    环境变量存在时返回 ``None``，让原有的 env/默认值解析逻辑继续生效。
    """

    if cli_value is not None:
        return cli_value
    if os.environ.get(env_name):
        return None
    return config_value
