"""Command line interface.

The CLI is deliberately stateless: every command is a fresh process, reads the
nearest ``skill-connect.toml`` when no explicit target is given, and opens one
SSH connection when needed.
"""

import argparse
import json
import os
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ._runtime import normalize_code
from .convert import to_wire
from .errors import SkillConnectError
from .values import SkillList, SkillTable

if TYPE_CHECKING:
    import tomlkit

    from .client import Client
    from .result import ErrorInfo, Result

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
        raise SkillConnectError("no profile selected; run skill-connect config profile use <name>")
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


def _client_from_target(
    ssh_alias: str | None,
    host: str | None,
    user: str | None,
) -> "Client":
    from .client import Client

    if ssh_alias is not None and host is not None:
        raise SkillConnectError("pass either --ssh-alias or --host, not both")
    if ssh_alias is not None:
        return Client.by_alias(ssh_alias, user=user)
    if host is not None:
        return Client.by_hostname(host, user=user)
    raise SkillConnectError("pass --ssh-alias or --host")


def _resolve_client(
    args: argparse.Namespace,
) -> tuple["Client", dict[str, Any] | None, Path | None]:
    ssh_alias = getattr(args, "ssh_alias", None)
    host = getattr(args, "host", None)
    user = getattr(args, "user", None)
    if ssh_alias is not None or host is not None:
        return _client_from_target(ssh_alias, host, user), None, None
    if user is not None:
        raise SkillConnectError("--user requires --ssh-alias or --host")
    path = _config_path(args.config)
    if path is None:
        raise SkillConnectError(
            f"{CONFIG_NAME} not found; pass --ssh-alias or --host (with --code/--label), "
            "or run skill-connect init ."
        )
    config = _read_config(path)
    return _make_client(config, args.profile), config, path


def _select_instance(
    args: argparse.Namespace,
    config: dict[str, Any] | None,
) -> tuple[str | None, str | None]:
    code = getattr(args, "code", None)
    label = getattr(args, "label", None)
    if code is not None and label is not None:
        raise SkillConnectError("pass either --code or --label, not both")
    if code is not None:
        return str(code), None
    if label is not None:
        return None, str(label)
    if config is not None:
        selected = (config.get("current") or {}).get("instance")
        if selected:
            return str(selected), None
    suffix = " or run skill-connect config instance use <code>" if config is not None else ""
    raise SkillConnectError(f"no instance selected; pass --code or --label{suffix}")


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
    text = _result_value_text(value)
    if output:
        path = Path(output).expanduser()
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}", file=sys.stderr)
        return
    if full or not sys.stdout.isatty():
        print(text)
        return
    print(_preview(value))


def _result_value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(_materialize_wire(value), ensure_ascii=False)


def _emit_text(text: str, *, output: str | None, stream: Any = None) -> None:
    if output:
        path = Path(output).expanduser()
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}", file=sys.stderr)
        return
    print(text, file=sys.stdout if stream is None else stream)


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


def _error_payload(error: "ErrorInfo") -> dict[str, Any]:
    return {
        "code": error.code,
        "message": error.message,
        "repr": error.repr,
        "details": error.details,
        "request_id": error.request_id,
        "retryable": error.retryable,
    }


def _result_payload(result: "Result") -> dict[str, Any]:
    return {
        "ok": result.ok,
        "status": result.status,
        "value": _materialize_wire(result.value) if result.error is None else None,
        "error": _error_payload(result.error) if result.error is not None else None,
        "instance": result.instance,
        "request_id": result.request_id,
        "queue_ms": result.queue_ms,
        "exec_ms": result.exec_ms,
        "transfer_ms": result.transfer_ms,
        "duration_ms": result.duration_ms,
        "executed": result.executed,
        "chunked": result.chunked,
        "retryable": result.retryable,
    }


def _exception_payload(exc: SkillConnectError, instance: str | None) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "value": None,
        "error": {
            "code": exc.code,
            "message": exc.message,
            "repr": "",
            "details": exc.details,
            "request_id": exc.request_id,
            "retryable": exc.retryable,
        },
        "instance": instance,
        "request_id": exc.request_id,
        "queue_ms": 0,
        "exec_ms": 0,
        "transfer_ms": 0,
        "duration_ms": 0,
        "executed": False,
        "chunked": False,
        "retryable": exc.retryable,
    }


def _verbose_result_text(result: "Result") -> str:
    lines = [
        f"ok: {str(result.ok).lower()}",
        f"status: {result.status}",
        f"instance: {result.instance or ''}",
        f"request_id: {result.request_id or ''}",
        f"queue_ms: {result.queue_ms}",
        f"exec_ms: {result.exec_ms}",
        f"transfer_ms: {result.transfer_ms}",
        f"duration_ms: {result.duration_ms}",
        f"executed: {str(result.executed).lower()}",
        f"chunked: {str(result.chunked).lower()}",
        f"retryable: {str(result.retryable).lower()}",
    ]
    if result.error is not None:
        lines.extend(
            [
                f"error.code: {result.error.code}",
                f"error.message: {result.error.message}",
                f"error.repr: {result.error.repr}",
                f"error.details: {json.dumps(result.error.details, ensure_ascii=False)}",
                f"error.request_id: {result.error.request_id or ''}",
                f"error.retryable: {str(result.error.retryable).lower()}",
            ]
        )
    else:
        lines.append(f"value: {_result_value_text(result.value)}")
    return "\n".join(lines)


def _verbose_exception_text(exc: SkillConnectError, instance: str | None) -> str:
    return "\n".join(
        [
            "ok: false",
            "status: error",
            f"instance: {instance or ''}",
            f"request_id: {exc.request_id or ''}",
            "queue_ms: 0",
            "exec_ms: 0",
            "transfer_ms: 0",
            "duration_ms: 0",
            "executed: false",
            "chunked: false",
            f"retryable: {str(exc.retryable).lower()}",
            f"error.code: {exc.code}",
            f"error.message: {exc.message}",
            "error.repr: ",
            f"error.details: {json.dumps(exc.details, ensure_ascii=False)}",
            f"error.request_id: {exc.request_id or ''}",
            f"error.retryable: {str(exc.retryable).lower()}",
        ]
    )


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
    client, _, _ = _resolve_client(args)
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
    instance: str | None = None
    try:
        client, config, _ = _resolve_client(args)
        _install_trace(client, args.trace)
        try:
            code, label = _select_instance(args, config)
            instance = code or label
            handle = client.instance(code) if code is not None else client.instance(label=label)
            result = handle.exec(
                args.skill_code,
                timeout=args.timeout,
                queue=not args.no_queue,
            )
            # 输出前必须在连接仍可用时物化活引用（SkillList/SkillTable/SkillObject），
            # 否则 client.close() 后再读取远端引用会触发 instance is closed。
            if args.json:
                output_text = json.dumps(_result_payload(result), ensure_ascii=False)
                output_stream = sys.stdout
            elif args.verbose:
                output_text = _verbose_result_text(result)
                output_stream = sys.stdout if result.ok else sys.stderr
            elif result.ok:
                output_text = _result_value_text(result.value)
                output_stream = sys.stdout
            else:
                output_text = None
                output_stream = sys.stderr
        finally:
            client.close()
    except SkillConnectError as exc:
        if args.json:
            payload = json.dumps(_exception_payload(exc, instance), ensure_ascii=False)
            _emit_text(payload, output=args.output)
            return 2
        if args.verbose:
            _emit_text(
                _verbose_exception_text(exc, instance),
                output=args.output,
                stream=sys.stderr,
            )
            return 2
        raise
    if output_text is None:
        message = result.error.message if result.error else result.status
        print(f"{result.status}: {message}", file=sys.stderr)
    else:
        _emit_text(output_text, output=args.output, stream=output_stream)
    if result.ok:
        return 0
    return 1


def _cmd_status(args: argparse.Namespace) -> int:
    ssh_alias = getattr(args, "ssh_alias", None)
    host = getattr(args, "host", None)
    user = getattr(args, "user", None)
    explicit_target = ssh_alias is not None or host is not None
    config: dict[str, Any] | None = None
    if explicit_target:
        if ssh_alias is not None and host is not None:
            raise SkillConnectError("pass either --ssh-alias or --host, not both")
        payload = {
            "config": "",
            "profile": "",
            "host": ssh_alias or host or "",
            "user": user or "",
            "instance": args.code or args.label or "",
        }
    else:
        if user is not None:
            raise SkillConnectError("--user requires --ssh-alias or --host")
        path = _config_path(args.config)
        if path is None:
            print(f"{CONFIG_NAME}: not found")
            return 1
        config = _read_config(path)
        current = config.get("current") or {}
        profile_name = current.get("profile", "")
        profiles = config.get("profiles") or {}
        profile = profiles.get(profile_name) or {}
        payload = {
            "config": str(path),
            "profile": profile_name,
            "host": profile.get("alias") or profile.get("hostname") or "",
            "user": profile.get("user", ""),
            "instance": args.code or args.label or current.get("instance", ""),
        }
    status = 0
    if args.live:
        try:
            if explicit_target:
                client = _client_from_target(ssh_alias, host, user)
            else:
                assert config is not None
                client = _make_client(config, args.profile)
            try:
                sessions = client.sessions
            finally:
                client.close()
            if args.code is not None:
                wanted = normalize_code(args.code)
                selected = next((item for item in sessions if item.code == wanted), None)
            elif args.label is not None:
                selected = next((item for item in sessions if item.label == args.label), None)
            else:
                selected_instance = payload["instance"]
                selected = (
                    next(
                        (
                            item
                            for item in sessions
                            if item.code == normalize_code(selected_instance)
                        ),
                        None,
                    )
                    if selected_instance
                    else None
                )
            if payload["instance"]:
                payload["live"] = "alive" if selected else "missing"
                payload["selected"] = bool(selected)
            else:
                payload["live"] = "no-instance"
        except Exception as exc:  # noqa: BLE001 - status must report a useful failure
            payload["live"] = "unreachable"
            payload["error"] = str(exc)
            status = 1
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
    client, config, _ = _resolve_client(args)
    try:
        code, label = _select_instance(args, config)
        handle = client.instance(code) if code is not None else client.instance(label=label)
        status = handle.busy(timeout=args.timeout)
    finally:
        client.close()
    if args.json:
        print(json.dumps(asdict(status), ensure_ascii=False))
    else:
        print(f"{status.state}\tqueue={status.queue_depth}\trunning={status.running_request}")
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    client, config, _ = _resolve_client(args)
    _install_trace(client, args.trace)
    try:
        code, label = _select_instance(args, config)
        handle = client.instance(code) if code is not None else client.instance(label=label)
        result = handle.query(args.request_id)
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


def _cmd_config(args: argparse.Namespace) -> int:
    if args.config_command == "profile" and args.profile_command == "list":
        path = _config_path(args.config)
        if path is None:
            raise SkillConnectError(f"{CONFIG_NAME} not found; run skill-connect init .")
        for name in sorted(_read_config(path).get("profiles") or {}):
            print(name)
        return 0
    path, document = _edit_config(args)
    if args.config_command == "profile":
        profiles = document.get("profiles")
        if profiles is None:
            profiles = {}
            document["profiles"] = profiles
        if args.profile_command == "add":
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
        elif args.profile_command == "remove":
            profiles.pop(args.name, None)
        elif args.profile_command == "use":
            if args.name not in profiles:
                raise SkillConnectError(f"profile not found: {args.name}")
            if document.get("current") is None:
                document["current"] = {}
            document["current"]["profile"] = args.name
            document["current"]["instance"] = ""
    else:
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


def _add_client_target_arguments(
    parser: argparse.ArgumentParser,
    *,
    with_instance: bool,
) -> None:
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument(
        "--ssh-alias",
        default=None,
        help="SSH host alias from ~/.ssh/config (bypasses config file)",
    )
    target_group.add_argument(
        "--host",
        dest="host",
        default=None,
        help="literal host name or address (bypasses config file)",
    )
    parser.add_argument("--user", default=None, help="SSH user for --ssh-alias/--host")
    if with_instance:
        instance_group = parser.add_mutually_exclusive_group()
        instance_group.add_argument(
            "--code",
            dest="code",
            default=None,
            help="target instance code (overrides config)",
        )
        instance_group.add_argument(
            "--label",
            default=None,
            help="target instance label (overrides config)",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skill-connect",
        description="Connect to SKILL instances and run commands.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="path to skill-connect.toml (default: search upward from current directory)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="profile name in the config file (default: current.profile)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_parser = sub.add_parser(
        "init",
        help="create skill-connect.toml",
        description="Create a skill-connect.toml config file.",
    )
    init_parser.add_argument(
        "directory",
        nargs="?",
        default=".",
        help="directory in which to create skill-connect.toml (default: current directory)",
    )
    init_target = init_parser.add_mutually_exclusive_group()
    init_target.add_argument("--alias", default=None, help="Host alias from ~/.ssh/config")
    init_target.add_argument("--hostname", default=None, help="literal host name or address")
    init_parser.add_argument("--user", default="", help="SSH user for the remote server")
    init_parser.add_argument("--key", default=None, help="SSH private key path")
    init_parser.add_argument(
        "--local",
        action="store_true",
        help="create a local-mode profile instead of SSH",
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing skill-connect.toml",
    )

    sessions_parser = sub.add_parser(
        "sessions",
        help="list live instances",
        description="List live SKILL instances on the selected server.",
    )
    _add_client_target_arguments(sessions_parser, with_instance=False)
    sessions_parser.add_argument("--json", action="store_true", help="print instances as JSON")

    exec_parser = sub.add_parser(
        "exec",
        help="execute SKILL in the selected instance",
        description="Execute SKILL code in the selected instance.",
    )
    exec_parser.add_argument(
        "skill_code",
        metavar="SKILL_CODE",
        help="SKILL expression or code to execute",
    )
    _add_client_target_arguments(exec_parser, with_instance=True)
    exec_parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="execution timeout in seconds (default: 30)",
    )
    exec_parser.add_argument(
        "--no-queue",
        action="store_true",
        help="reject immediately when the instance is busy instead of queuing",
    )
    detail_group = exec_parser.add_mutually_exclusive_group()
    detail_group.add_argument("--json", action="store_true", help="print detailed result as JSON")
    detail_group.add_argument(
        "--verbose",
        action="store_true",
        help="print detailed result information",
    )
    exec_parser.add_argument(
        "--output",
        default=None,
        help="write the output to a file instead of stdout",
    )
    exec_parser.add_argument(
        "--trace",
        action="store_true",
        help="print protocol trace frames to stderr",
    )

    status_parser = sub.add_parser(
        "status",
        help="show config and selection",
        description="Show the effective configuration and selected instance.",
    )
    _add_client_target_arguments(status_parser, with_instance=True)
    status_parser.add_argument("--live", action="store_true", help="query instance liveness")
    status_parser.add_argument("--json", action="store_true", help="print status as JSON")

    busy_parser = sub.add_parser(
        "busy",
        help="query the selected instance",
        description="Query whether the selected instance is busy.",
    )
    _add_client_target_arguments(busy_parser, with_instance=True)
    busy_parser.add_argument(
        "--timeout",
        type=float,
        default=1.0,
        help="liveness probe timeout in seconds (default: 1)",
    )
    busy_parser.add_argument("--json", action="store_true", help="print busy status as JSON")

    query_parser = sub.add_parser(
        "query",
        help="query a request receipt",
        description="Query a request receipt by request ID.",
    )
    query_parser.add_argument("request_id", help="request ID to look up")
    _add_client_target_arguments(query_parser, with_instance=True)
    query_parser.add_argument("--json", action="store_true", help="print the receipt as JSON")
    query_parser.add_argument(
        "--full",
        action="store_true",
        help="print the full result value instead of a preview",
    )
    query_parser.add_argument(
        "--output",
        default=None,
        help="write the result value to a file instead of stdout",
    )
    query_parser.add_argument(
        "--trace",
        action="store_true",
        help="print protocol trace frames to stderr",
    )

    config_parser = sub.add_parser(
        "config",
        help="manage skill-connect.toml",
        description="Manage profiles and instance selection in skill-connect.toml.",
    )
    config_sub = config_parser.add_subparsers(dest="config_command", required=True)

    profile_parser = config_sub.add_parser(
        "profile",
        help="manage server profiles",
        description="Manage server profiles in skill-connect.toml.",
    )
    profile_sub = profile_parser.add_subparsers(dest="profile_command", required=True)
    add_parser = profile_sub.add_parser(
        "add",
        help="add or replace a profile",
        description="Add or replace a profile.",
    )
    add_parser.add_argument("name", help="profile name")
    add_target = add_parser.add_mutually_exclusive_group()
    add_target.add_argument("--alias", default=None, help="Host alias from ~/.ssh/config")
    add_target.add_argument("--hostname", default=None, help="literal host name or address")
    add_parser.add_argument("--user", default="", help="SSH user for this server")
    add_parser.add_argument("--key", default=None, help="SSH private key path")
    add_parser.add_argument(
        "--inline",
        type=int,
        default=None,
        help="inline result budget in bytes (default: 256 KiB)",
    )
    add_parser.add_argument(
        "--chunk",
        type=int,
        default=None,
        help="result chunk size in bytes (default: 64 KiB)",
    )
    add_parser.add_argument(
        "--local",
        action="store_true",
        help="use local transport instead of SSH",
    )
    profile_sub.add_parser(
        "list",
        help="list profiles",
        description="List profiles.",
    )
    remove_parser = profile_sub.add_parser(
        "remove",
        help="remove a profile",
        description="Remove a profile.",
    )
    remove_parser.add_argument("name", help="profile name to remove")
    use_parser = profile_sub.add_parser(
        "use",
        help="select the active profile",
        description="Select the active profile.",
    )
    use_parser.add_argument("name", help="profile name to activate")

    instance_parser = config_sub.add_parser(
        "instance",
        help="manage the selected instance",
        description="Manage the selected instance in skill-connect.toml.",
    )
    instance_sub = instance_parser.add_subparsers(dest="instance_command", required=True)
    use_parser = instance_sub.add_parser(
        "use",
        help="select the instance code for the current profile",
        description="Select the instance code for the current profile.",
    )
    use_parser.add_argument("code", help="instance code (hyphens are optional)")
    instance_sub.add_parser(
        "clear",
        help="clear the selected instance for the current profile",
        description="Clear the selected instance for the current profile.",
    )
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
        if args.command == "config":
            return _cmd_config(args)
    except SkillConnectError as exc:
        print(f"skill-connect: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
