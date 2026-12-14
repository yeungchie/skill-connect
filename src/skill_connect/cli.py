"""Command line interface.

The CLI is deliberately stateless: every command is a fresh process, reads the
nearest ``skill-connect.toml`` and opens one SSH connection when needed.
"""

import argparse
import json
import os
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .convert import to_wire
from .errors import SkillConnectError
from .values import SkillList, SkillTable

if TYPE_CHECKING:
    import tomlkit

    from .client import Client
    from .result import Result

CONFIG_NAME = "skill-connect.toml"


class _TomlkitModule(Protocol):
    def parse(self, text: str, /) -> "tomlkit.TOMLDocument": ...


def _config_path(explicit: str | None, *, start: Path | None = None) -> Path | None:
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


def _read_config(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _tomlkit() -> _TomlkitModule:
    try:
        import tomlkit
    except ImportError as exc:
        raise SkillConnectError(
            "editing skill-connect.toml requires the full extra: "
            "uv tool install 'skill-connect[full]'"
        ) from exc
    return tomlkit


def _write_config(path: Path, document: "tomlkit.TOMLDocument") -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(document.as_string(), encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _template(
    alias: str | None,
    hostname: str | None,
    user: str,
    key: str | None,
    local: bool,
) -> str:
    lines = [
        "[current]",
        'profile = "default"',
        'instance = ""',
        "",
        "[profiles.default]",
        f'transport = "{"local" if local else "ssh"}"',
    ]
    if not local:
        # 配置里保留用户显式选择的类型，不在模板阶段猜测 alias/hostname。
        target = f'alias = "{alias}"' if alias else f'hostname = "{hostname}"'
        lines += [
            target,
            f'user = "{user}"',
            'auth = "key"',
        ]
        if key:
            lines.append(f'key = "{key}"')
    return "\n".join(lines) + "\n"


def _make_client(config: dict[str, Any], profile_name: str | None) -> "Client":
    profiles = config.get("profiles") or {}
    current = config.get("current") or {}
    name = profile_name or current.get("profile")
    if not name:
        raise SkillConnectError("no profile selected; run skill-connect server use <name>")
    profile = profiles.get(name)
    if not profile:
        raise SkillConnectError(f"profile not found: {name}")
    # 旧配置的 host 无法判断是别名还是地址，要求用户显式迁移。
    if "host" in profile:
        raise SkillConnectError(
            f"profile {name!r} uses ambiguous 'host'; replace it with 'alias' or 'hostname'"
        )
    if profile.get("transport") == "local":
        from .client import Client

        return Client.local(
            runtime=profile.get("runtime"),
            inline=profile.get("inline"),
            chunk=profile.get("chunk"),
        )
    from .client import Client

    ssh_options = profile.get("ssh_options")
    if ssh_options is not None and (
        not isinstance(ssh_options, list) or not all(isinstance(item, str) for item in ssh_options)
    ):
        raise SkillConnectError(f"profile {name!r} 'ssh_options' must be an array of strings")
    keepalive: dict[str, int] = {}
    for key in ("server_alive_interval", "server_alive_count_max"):
        value = profile.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SkillConnectError(f"profile {name!r} '{key}' must be a non-negative integer")
        keepalive[key] = value
    options: dict[str, Any] = {
        "user": profile.get("user"),
        "key": profile.get("key"),
        "port": profile.get("port"),
        "ssh_options": ssh_options,
        **keepalive,
        "remote_command": profile.get("remote_command"),
        "inline": profile.get("inline"),
        "chunk": profile.get("chunk"),
    }
    # alias/hostname 在配置里互斥，分别走对应的构造工厂，避免组合参数。
    alias = profile.get("alias")
    if alias is not None:
        return Client.by_alias(alias, **options)
    hostname = profile.get("hostname")
    if hostname is not None:
        return Client.by_hostname(hostname, **options)
    raise SkillConnectError(f"profile {name!r} needs 'alias' or 'hostname'")


def _current_instance(config: dict[str, Any], explicit: str | None) -> str:
    instance = explicit or (config.get("current") or {}).get("instance")
    if not instance:
        raise SkillConnectError(
            "no instance selected; run skill-connect instance use <code> or pass --instance"
        )
    return str(instance)


def _short_repr(value: Any, limit: int = 120) -> str:
    if isinstance(value, str):
        text = repr(value)
    elif isinstance(value, (list, SkillList)):
        head = ", ".join(_short_repr(item, 40) for item in value[:5])
        text = f"[{head}{', ...' if len(value) > 5 else ''}]"
    elif isinstance(value, SkillTable):
        text = f"<SkillTable len={len(value)}>"
    else:
        text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _preview(value: Any) -> str:
    if isinstance(value, str):
        head = value[:200].replace("\n", "\\n")
        suffix = "..." if len(value) > 200 else ""
        return f"str len={len(value)}\n{head}{suffix}"
    if isinstance(value, (list, SkillList)):
        head = ", ".join(_short_repr(item, 80) for item in value[:10])
        suffix = ", ..." if len(value) > 10 else ""
        return f"list len={len(value)}\n[{head}{suffix}]"
    if isinstance(value, SkillTable):
        pairs = value._to_entries()[:10]
        head = ", ".join(f"{_short_repr(key, 40)}: {_short_repr(item, 60)}" for key, item in pairs)
        suffix = ", ..." if len(value) > 10 else ""
        return f"SkillTable len={len(value)}\n{{{head}{suffix}}}"
    return _short_repr(value, 500)


def _materialize_wire(value: Any, *, seen: set[object] | None = None, depth: int = 0) -> Any:
    """CLI 输出前物化活引用；避免把 `$ref`/`$loc` 当成用户值。"""

    if depth > 100:
        return "<max-depth>"
    seen = set() if seen is None else seen
    if isinstance(value, SkillList):
        key = value._ref_id or id(value)
        if key in seen:
            return "<cycle>"
        seen.add(key)
        result = [_materialize_wire(item, seen=seen, depth=depth + 1) for item in value]
        seen.remove(key)
        return result
    if isinstance(value, SkillTable):
        return {
            "$t": "table",
            "v": [
                [
                    _materialize_wire(key, seen=seen, depth=depth + 1),
                    _materialize_wire(item, seen=seen, depth=depth + 1),
                ]
                for key, item in value._to_entries()
            ],
        }
    if isinstance(value, (list, tuple)):
        return [_materialize_wire(item, seen=seen, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        return {
            key: _materialize_wire(item, seen=seen, depth=depth + 1) for key, item in value.items()
        }
    return to_wire(value, expand_tables=True)


def _print_value(value: Any, *, full: bool, output: str | None) -> None:
    text = (
        value
        if isinstance(value, str)
        else json.dumps(_materialize_wire(value), ensure_ascii=False)
    )
    if output:
        path = Path(output).expanduser()
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}", file=sys.stderr)
        return
    if full or not sys.stdout.isatty():
        print(text)
        return
    print(_preview(value))


def _trace_frame(frame: dict[str, Any]) -> None:
    print(json.dumps(frame, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)


def _install_trace(client: "Client", enabled: bool) -> None:
    if enabled:
        client.trace = _trace_frame


def _print_json_result(result: "Result") -> None:
    print(
        json.dumps(
            {
                "status": result.status,
                "value": (_materialize_wire(result.value) if result.error is None else None),
                "error": result.error.__dict__ if result.error else None,
                "queue_ms": result.queue_ms,
                "exec_ms": result.exec_ms,
                "transfer_ms": result.transfer_ms,
                "duration_ms": result.duration_ms,
                "chunked": result.chunked,
                "request_id": result.request_id,
            },
            ensure_ascii=False,
        )
    )


def _print_result_value(result: "Result", *, full: bool, output: str | None) -> None:
    if result.value is None and result.chunked:
        print(
            f"chunked result already delivered; request_id={result.request_id}",
            file=sys.stderr,
        )
        return
    _print_value(result.value, full=full, output=output)


def _cmd_init(args: argparse.Namespace) -> int:
    # 目标类型必须显式指定，避免生成无法判断 alias/hostname 的配置。
    if args.local and (args.alias or args.hostname):
        raise SkillConnectError("--local cannot be combined with --alias or --hostname")
    if not args.local and not (args.alias or args.hostname):
        raise SkillConnectError("pass --alias, --hostname, or --local")
    directory = Path(args.directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / CONFIG_NAME
    if path.exists() and not args.force:
        raise SkillConnectError(f"{path} already exists; pass --force to overwrite")
    path.write_text(
        _template(args.alias, args.hostname, args.user, args.key, args.local),
        encoding="utf-8",
        newline="\n",
    )
    print(path)
    return 0


def _cmd_sessions(args: argparse.Namespace) -> int:
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
    config = _read_config(path)
    client = _make_client(config, args.profile)
    try:
        sessions = client.sessions
    finally:
        client.close()
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "code": item.code,
                        "label": item.label,
                        "pid": item.pid,
                        "workdir": item.workdir,
                        "hostname": item.hostname,
                        "agent_alive": item.agent_alive,
                        "ciw_alive": item.ciw_alive,
                        "last_seen": item.last_seen,
                        "agent_version": item.agent_version,
                    }
                    for item in sessions
                ],
                ensure_ascii=False,
            )
        )
        return 0
    for item in sessions:
        print(f"{item.code}\t{item.label}\t{item.workdir}")
    return 0


def _cmd_exec(args: argparse.Namespace) -> int:
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
    config = _read_config(path)
    instance = _current_instance(config, args.instance)
    client = _make_client(config, args.profile)
    _install_trace(client, args.trace)
    try:
        result = client.instance(instance).exec(
            args.code,
            timeout=args.timeout,
            queue=not args.no_queue,
        )
    finally:
        client.close()
    if args.json:
        _print_json_result(result)
    elif result.ok:
        _print_value(result.value, full=args.full, output=args.output)
    else:
        message = result.error.message if result.error else result.status
        print(f"{result.status}: {message}", file=sys.stderr)
    if result.ok:
        return 0
    return 1


def _cmd_status(args: argparse.Namespace) -> int:
    path = _config_path(args.config)
    if path is None:
        print(f"{CONFIG_NAME}: not found")
        return 1
    config = _read_config(path)
    current = config.get("current") or {}
    profile_name = current.get("profile", "")
    instance = current.get("instance", "")
    profiles = config.get("profiles") or {}
    profile = profiles.get(profile_name) or {}
    host = profile.get("alias") or profile.get("hostname") or ""
    payload: dict[str, Any] = {
        "config": str(path),
        "profile": profile_name,
        "host": host,
        "user": profile.get("user", ""),
        "instance": instance,
    }
    status = 0
    if args.live:
        client = _make_client(config, args.profile)
        try:
            sessions = client.sessions
            selected = next((item for item in sessions if item.code == instance), None)
            if instance:
                payload["live"] = "alive" if selected else "missing"
                payload["selected"] = bool(selected)
            else:
                payload["live"] = "no-instance"
        except Exception as exc:  # noqa: BLE001 - status must report a useful failure
            payload["live"] = "unreachable"
            payload["error"] = str(exc)
            status = 1
        finally:
            client.close()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for key in ("config", "profile", "host", "user", "instance"):
            print(f"{key}: {payload[key]}")
        if args.live:
            print(f"live: {payload.get('live', '')}")
            if payload.get("error"):
                print(f"error: {payload['error']}", file=sys.stderr)
    return status


def _cmd_busy(args: argparse.Namespace) -> int:
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
    config = _read_config(path)
    instance = _current_instance(config, args.instance)
    client = _make_client(config, args.profile)
    try:
        status = client.instance(instance).busy(timeout=args.timeout)
    finally:
        client.close()
    if args.json:
        print(json.dumps(asdict(status), ensure_ascii=False))
    else:
        print(f"{status.state}\tqueue={status.queue_depth}\trunning={status.running_request}")
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
    config = _read_config(path)
    instance = _current_instance(config, args.instance)
    client = _make_client(config, args.profile)
    _install_trace(client, args.trace)
    try:
        result = client.instance(instance).query(args.request_id)
    finally:
        client.close()
    if args.json:
        _print_json_result(result)
    elif result.ok:
        _print_result_value(result, full=args.full, output=args.output)
    else:
        message = result.error.message if result.error else result.status
        print(f"{result.status}: {message}", file=sys.stderr)
    return 0 if result.ok else 1


def _edit_config(args: argparse.Namespace) -> tuple[Path, "tomlkit.TOMLDocument"]:
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
    tomlkit = _tomlkit()
    document = tomlkit.parse(path.read_text(encoding="utf-8"))
    return path, document


def _cmd_server(args: argparse.Namespace) -> int:
    if args.server_command == "list":
        path = _config_path(args.config)
        if path is None:
            raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
        for name in sorted(_read_config(path).get("profiles") or {}):
            print(name)
        return 0
    path, document = _edit_config(args)
    profiles = document.get("profiles")
    if profiles is None:
        profiles = {}
        document["profiles"] = profiles
    if args.server_command == "add":
        # 与 init 保持同一规则：alias / hostname / local 三选一。
        if args.local and (args.alias or args.hostname):
            raise SkillConnectError("--local cannot be combined with --alias or --hostname")
        if not args.local and not (args.alias or args.hostname):
            raise SkillConnectError("pass --alias, --hostname, or --local")
        target = (
            {}
            if args.local
            else {
                ("alias" if args.alias else "hostname"): args.alias or args.hostname,
                "user": args.user,
            }
        )
        profiles[args.name] = {
            "transport": "local" if args.local else "ssh",
            **target,
        }
        if args.key and not args.local:
            profiles[args.name]["key"] = args.key
        if args.inline is not None:
            profiles[args.name]["inline"] = args.inline
        if args.chunk is not None:
            profiles[args.name]["chunk"] = args.chunk
    elif args.server_command == "remove":
        profiles.pop(args.name, None)
    elif args.server_command == "use":
        if args.name not in profiles:
            raise SkillConnectError(f"profile not found: {args.name}")
        if document.get("current") is None:
            document["current"] = {}
        document["current"]["profile"] = args.name
        document["current"]["instance"] = ""
    _write_config(path, document)
    return 0


def _cmd_instance(args: argparse.Namespace) -> int:
    path, document = _edit_config(args)
    current = document.get("current")
    if current is None:
        current = {}
        document["current"] = current
    if args.instance_command == "use":
        current["instance"] = args.code
    elif args.instance_command == "clear":
        current["instance"] = ""
    _write_config(path, document)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="skill-connect")
    parser.add_argument("--config", default=None)
    parser.add_argument("--profile", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    init_parser = sub.add_parser("init", help="create skill-connect.toml")
    init_parser.add_argument("directory", nargs="?", default=".")
    init_target = init_parser.add_mutually_exclusive_group()
    init_target.add_argument("--alias", default=None, help="Host alias from ~/.ssh/config")
    init_target.add_argument("--hostname", default=None, help="literal host name or address")
    init_parser.add_argument("--user", default="")
    init_parser.add_argument("--key", default=None)
    init_parser.add_argument("--local", action="store_true")
    init_parser.add_argument("--force", action="store_true")

    sessions_parser = sub.add_parser("sessions", help="list live instances")
    sessions_parser.add_argument("--json", action="store_true")

    exec_parser = sub.add_parser("exec", help="execute SKILL in the selected instance")
    exec_parser.add_argument("code")
    exec_parser.add_argument("--instance", default=None)
    exec_parser.add_argument("--timeout", type=float, default=30.0)
    exec_parser.add_argument("--no-queue", action="store_true")
    exec_parser.add_argument("--json", action="store_true")
    exec_parser.add_argument("--full", action="store_true")
    exec_parser.add_argument("--output", default=None)
    exec_parser.add_argument("--trace", action="store_true")

    status_parser = sub.add_parser("status", help="show config and selection")
    status_parser.add_argument("--live", action="store_true", help="query instance liveness")
    status_parser.add_argument("--json", action="store_true")

    busy_parser = sub.add_parser("busy", help="query the selected instance")
    busy_parser.add_argument("--instance", default=None)
    busy_parser.add_argument("--timeout", type=float, default=1.0)
    busy_parser.add_argument("--json", action="store_true")

    query_parser = sub.add_parser("query", help="query a request receipt")
    query_parser.add_argument("request_id")
    query_parser.add_argument("--instance", default=None)
    query_parser.add_argument("--json", action="store_true")
    query_parser.add_argument("--full", action="store_true")
    query_parser.add_argument("--output", default=None)
    query_parser.add_argument("--trace", action="store_true")

    server_parser = sub.add_parser("server", help="manage server profiles")
    server_sub = server_parser.add_subparsers(dest="server_command", required=True)
    add_parser = server_sub.add_parser("add")
    add_parser.add_argument("name")
    add_target = add_parser.add_mutually_exclusive_group()
    add_target.add_argument("--alias", default=None, help="Host alias from ~/.ssh/config")
    add_target.add_argument("--hostname", default=None, help="literal host name or address")
    add_parser.add_argument("--user", default="")
    add_parser.add_argument("--key", default=None)
    add_parser.add_argument("--inline", type=int, default=None)
    add_parser.add_argument("--chunk", type=int, default=None)
    add_parser.add_argument("--local", action="store_true")
    server_sub.add_parser("list")
    remove_parser = server_sub.add_parser("remove")
    remove_parser.add_argument("name")
    use_parser = server_sub.add_parser("use")
    use_parser.add_argument("name")

    instance_parser = sub.add_parser("instance", help="manage the selected instance")
    instance_sub = instance_parser.add_subparsers(dest="instance_command", required=True)
    use_parser = instance_sub.add_parser("use")
    use_parser.add_argument("code")
    instance_sub.add_parser("clear")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "sessions":
            return _cmd_sessions(args)
        if args.command == "exec":
            return _cmd_exec(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "busy":
            return _cmd_busy(args)
        if args.command == "query":
            return _cmd_query(args)
        if args.command == "server":
            return _cmd_server(args)
        if args.command == "instance":
            return _cmd_instance(args)
    except SkillConnectError as exc:
        print(f"skill-connect: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
