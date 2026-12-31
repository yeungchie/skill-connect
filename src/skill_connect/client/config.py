"""本地 skill-connect.toml 的读取、校验与客户端构造。

CLI 与 Client.from_config() 共用这里的规则，避免两套配置解析逐渐分叉。
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from .._internal import toml as _toml
from ..errors import SkillConnectError

if TYPE_CHECKING:
    from .local import LocalClient
    from .remote import RemoteClient

CONFIG_NAME = "skill-connect.toml"
_TRANSPORTS = ("local", "ssh")


def config_path(
    explicit: str | os.PathLike[str] | None,
    *,
    start: Path | None = None,
) -> Path | None:
    if explicit:
        candidate = Path(explicit).expanduser()
        return candidate if candidate.is_file() else None
    env = os.environ.get("SKILL_CONNECT_CONFIG")
    if env:
        candidate = Path(env).expanduser()
        return candidate if candidate.is_file() else None
    current = (start or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        candidate = directory / CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def read_config(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            config = _toml.load(handle)
    except _toml.TOMLDecodeError as exc:
        raise SkillConnectError(f"invalid TOML in {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise SkillConnectError(f"config {path} is not valid UTF-8: {exc}") from exc
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise SkillConnectError(f"cannot read config {path}: {detail}") from exc
    if not isinstance(config, dict):
        raise SkillConnectError(f"config root in {path} must be a table")
    return config


def _optional_string(profile: dict[str, Any], name: str, field: str) -> str | None:
    value = profile.get(field)
    if value is not None and not isinstance(value, str):
        raise SkillConnectError(f"profile {name!r} '{field}' must be a string")
    return value


def _optional_integer(profile: dict[str, Any], name: str, field: str) -> int | None:
    value = profile.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise SkillConnectError(f"profile {name!r} '{field}' must be an integer")
    return value


def make_client(
    config: dict[str, Any],
    profile_name: str | None,
) -> LocalClient | RemoteClient:
    if not isinstance(config, dict):
        raise SkillConnectError("config root must be a table")
    if profile_name is not None and not isinstance(profile_name, str):
        raise SkillConnectError("profile must be a string")

    current_raw = config.get("current")
    if current_raw is None:
        current: dict[str, Any] = {}
    elif isinstance(current_raw, dict):
        current = current_raw
    else:
        raise SkillConnectError("config 'current' must be a table")

    current_profile = current.get("profile")
    if current_profile is not None and not isinstance(current_profile, str):
        raise SkillConnectError("config 'current.profile' must be a string")
    current_instance = current.get("instance")
    if current_instance is not None and not isinstance(current_instance, str):
        raise SkillConnectError("config 'current.instance' must be a string")

    profiles_raw = config.get("profiles")
    if profiles_raw is None:
        profiles: dict[str, Any] = {}
    elif isinstance(profiles_raw, dict):
        profiles = profiles_raw
    else:
        raise SkillConnectError("config 'profiles' must be a table")

    name = profile_name or current_profile
    if not name:
        raise SkillConnectError("no profile selected; run skill-connect config profile use <name>")
    if name not in profiles:
        raise SkillConnectError(f"profile not found: {name}")
    raw_profile = profiles[name]
    if not isinstance(raw_profile, dict):
        raise SkillConnectError(f"profile {name!r} must be a table")

    transport = raw_profile.get("transport")
    if transport is None:
        transport = "ssh"
    if not isinstance(transport, str) or transport not in _TRANSPORTS:
        raise SkillConnectError(
            f"profile {name!r} has invalid transport {transport!r}; expected 'local' or 'ssh'"
        )

    headless_command = _optional_string(raw_profile, name, "headless_command")
    if headless_command is not None and (
        not headless_command or "{script}" not in headless_command
    ):
        raise SkillConnectError(
            f"profile {name!r} 'headless_command' must contain the '{{script}}' placeholder"
        )
    headless_gui_command = _optional_string(raw_profile, name, "headless_gui_command")
    if headless_gui_command is not None and not headless_gui_command.strip():
        raise SkillConnectError(f"profile {name!r} 'headless_gui_command' must not be empty")

    inline = _optional_integer(raw_profile, name, "inline")
    chunk = _optional_integer(raw_profile, name, "chunk")
    if transport == "local":
        from .core import Client

        runtime = _optional_string(raw_profile, name, "runtime")
        client = Client.local(runtime=runtime, inline=inline, chunk=chunk)
        if isinstance(client, Client):
            client._profile_name = name
            client._headless_command = headless_command
            client._headless_gui_command = headless_gui_command
        return client

    # ssh_alias 已移除，旧配置给出明确迁移提示。
    if raw_profile.get("ssh_alias") is not None:
        raise SkillConnectError(f"profile {name!r} uses removed 'ssh_alias'; rename it to 'host'")

    host = _optional_string(raw_profile, name, "host")
    if host is None:
        raise SkillConnectError(f"profile {name!r} needs 'host'")
    if not host:
        raise SkillConnectError(f"profile {name!r} 'host' must not be empty")

    ssh_options = raw_profile.get("ssh_options")
    if ssh_options is not None and (
        not isinstance(ssh_options, list) or not all(isinstance(item, str) for item in ssh_options)
    ):
        raise SkillConnectError(f"profile {name!r} 'ssh_options' must be an array of strings")

    keepalive: dict[str, int] = {}
    for key in ("server_alive_interval", "server_alive_count_max"):
        value = raw_profile.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SkillConnectError(f"profile {name!r} '{key}' must be a non-negative integer")
        keepalive[key] = value

    port = raw_profile.get("port")
    if port is not None and (
        isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535
    ):
        raise SkillConnectError(f"profile {name!r} 'port' must be an integer between 1 and 65535")

    options: dict[str, Any] = {
        "user": _optional_string(raw_profile, name, "user"),
        "key": _optional_string(raw_profile, name, "key"),
        "port": port,
        "ssh_options": ssh_options,
        **keepalive,
        "remote_command": _optional_string(raw_profile, name, "remote_command"),
        "inline": inline,
        "chunk": chunk,
    }

    from .core import Client

    client = Client.host(host, **options)
    if isinstance(client, Client):
        client._profile_name = name
        client._headless_command = headless_command
        client._headless_gui_command = headless_gui_command
    return client


def _raise_missing_config(explicit: str | os.PathLike[str] | None) -> NoReturn:
    if explicit:
        candidate = Path(explicit).expanduser()
        raise SkillConnectError(f"config file not found: {candidate}")
    env = os.environ.get("SKILL_CONNECT_CONFIG")
    if env:
        candidate = Path(env).expanduser()
        raise SkillConnectError(f"config file not found: {candidate} (from SKILL_CONNECT_CONFIG)")
    raise SkillConnectError(f"{CONFIG_NAME} not found; pass a path or set SKILL_CONNECT_CONFIG")


def load_client(
    path: str | os.PathLike[str] | None = None,
    *,
    profile: str | None = None,
) -> LocalClient | RemoteClient:
    found = config_path(path)
    if found is None:
        _raise_missing_config(path)
    config = read_config(found)
    client = make_client(config, profile)
    # 快照只保存配置文件原始内容，不混入本次显式参数覆盖。
    client._config = copy.deepcopy(config)
    return client
