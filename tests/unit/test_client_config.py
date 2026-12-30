from __future__ import annotations

from pathlib import Path

import pytest

from skill_connect import Client, LocalClient, RemoteClient
from skill_connect.cli import _make_client, _read_config, main
from skill_connect.client import config as client_config
from skill_connect.errors import SkillConnectError
from skill_connect.protocol import MIN_CHUNK_SIZE, MIN_INLINE_BUDGET


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.strip() + "\n", encoding="utf-8")
    return path


def _local_config(inline: int = 8192) -> str:
    return f"""
[current]
profile = "local"
instance = "ABCD-2345"

[profiles.local]
transport = "local"
inline = {inline}
chunk = 16384
"""


def test_from_config_local_profile_keeps_raw_snapshot(tmp_path: Path) -> None:
    path = _write(tmp_path / "skill-connect.toml", _local_config())
    client = Client.from_config(path)
    try:
        assert isinstance(client, LocalClient)
        assert client.inline == 8192
        assert client.chunk == 16384
        assert client._ssh is None
        expected = {
            "current": {"profile": "local", "instance": "ABCD-2345"},
            "profiles": {"local": {"transport": "local", "inline": 8192, "chunk": 16384}},
        }
        assert client.config == expected
        snapshot = client.config
        assert snapshot is not None
        snapshot["current"]["profile"] = "mutated"
        snapshot["profiles"]["local"]["inline"] = 1
        assert client.config == expected
        # 快照独立于磁盘：后续改文件不影响已创建的 Client。
        _write(tmp_path / "skill-connect.toml", _local_config(inline=12288))
        assert client.config == expected
    finally:
        client.close()


def test_from_config_ssh_profile_builds_lazy_remote_client(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        """
[current]
profile = "lab"

[profiles.lab]
host = "eda-01"
user = "virtuoso-user"
key = "~/.ssh/id_ed25519"
port = 2222
ssh_options = ["-o", "ProxyJump=jump.example"]
server_alive_interval = 30
server_alive_count_max = 5
remote_command = "echo hi"
inline = 8192
chunk = 32768
""",
    )
    client = Client.from_config(path)
    try:
        assert isinstance(client, RemoteClient)
        assert not client.is_local
        assert client.destination == "eda-01"
        assert client.user == "virtuoso-user"
        assert client._key == "~/.ssh/id_ed25519"
        assert client._port == 2222
        assert client._ssh_options == ["-o", "ProxyJump=jump.example"]
        assert client._server_alive_interval == 30
        assert client._server_alive_count_max == 5
        assert client._remote_command == "echo hi"
        assert client.inline == 8192
        assert client.chunk == 32768
        assert client._ssh is None
    finally:
        client.close()


def test_from_config_path_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = _write(tmp_path / "explicit.toml", _local_config(inline=8192))
    env_path = _write(tmp_path / "env.toml", _local_config(inline=12288))
    search_root = tmp_path / "search"
    _write(search_root / "skill-connect.toml", _local_config(inline=16384))
    nested = search_root / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.setenv("SKILL_CONNECT_CONFIG", str(env_path))
    monkeypatch.chdir(nested)

    client = Client.from_config(explicit)
    try:
        assert client.inline == 8192
    finally:
        client.close()

    client = Client.from_config()
    try:
        assert client.inline == 12288
    finally:
        client.close()

    monkeypatch.delenv("SKILL_CONNECT_CONFIG")
    client = Client.from_config()
    try:
        assert client.inline == 16384
    finally:
        client.close()


def test_from_config_profile_override_does_not_mutate_snapshot(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        """
[current]
profile = "local"
instance = "ABCD-2345"

[profiles.local]
transport = "local"
inline = 8192

[profiles.lab]
transport = "ssh"
host = "192.0.2.10"
inline = 12288
""",
    )
    client = Client.from_config(path, profile="lab")
    try:
        assert isinstance(client, RemoteClient)
        assert client.destination == "192.0.2.10"
        snapshot = client.config
        assert snapshot is not None
        assert snapshot["current"] == {"profile": "local", "instance": "ABCD-2345"}
        assert snapshot["profiles"]["local"]["transport"] == "local"
        assert snapshot["profiles"]["lab"]["host"] == "192.0.2.10"
        # instance() 仍然必须显式指定 code/label，不从配置快照补默认实例。
        with pytest.raises(TypeError, match="needs code or label"):
            client.instance()
    finally:
        client.close()


def test_from_config_snapshot_is_deep_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _write(tmp_path / "skill-connect.toml", _local_config())
    raw = {
        "current": {"profile": "local", "instance": "ABCD-2345"},
        "profiles": {"local": {"transport": "local", "inline": 8192}},
    }
    monkeypatch.setattr(client_config, "read_config", lambda _path: raw)

    client = Client.from_config(path)
    try:
        raw["current"]["profile"] = "changed"
        raw["profiles"]["local"]["transport"] = "ssh"
        raw["profiles"]["local"]["inline"] = 1
        assert isinstance(client, LocalClient)
        snapshot = client.config
        assert snapshot is not None
        assert snapshot["current"]["profile"] == "local"
        assert snapshot["profiles"]["local"] == {"transport": "local", "inline": 8192}
    finally:
        client.close()


def test_non_config_clients_expose_no_snapshot() -> None:
    with Client.local() as local:
        assert local.config is None
    with Client.host("eda-01") as remote:
        assert remote.config is None


def test_from_config_preserves_client_clamping(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "skill-connect.toml",
        """
[current]
profile = "local"

[profiles.local]
transport = "local"
inline = -1
chunk = 0
""",
    )
    client = Client.from_config(path)
    try:
        assert client.inline == MIN_INLINE_BUDGET
        assert client.chunk == MIN_CHUNK_SIZE
    finally:
        client.close()


def test_from_config_missing_config_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.toml"
    with pytest.raises(SkillConnectError, match="config file not found"):
        Client.from_config(missing)

    monkeypatch.setenv("SKILL_CONNECT_CONFIG", str(missing))
    with pytest.raises(SkillConnectError, match="SKILL_CONNECT_CONFIG"):
        Client.from_config()

    monkeypatch.delenv("SKILL_CONNECT_CONFIG")
    isolated = tmp_path / "isolated" / "nested"
    isolated.mkdir(parents=True)
    monkeypatch.chdir(isolated)
    with pytest.raises(SkillConnectError, match=r"skill-connect\.toml not found"):
        Client.from_config()


def test_from_config_invalid_toml_and_cli_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write(tmp_path / "skill-connect.toml", '[current\nprofile = "local"')
    with pytest.raises(SkillConnectError, match="invalid TOML"):
        Client.from_config(path)

    assert main(["--config", str(path), "status"]) == 2
    assert "invalid TOML" in capsys.readouterr().err


def test_from_config_rejects_non_string_profile(tmp_path: Path) -> None:
    path = _write(tmp_path / "skill-connect.toml", _local_config())
    with pytest.raises(SkillConnectError, match="profile must be a string"):
        Client.from_config(path, profile=123)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("current = 1", "config 'current' must be a table"),
        ('[current]\nprofile = 1\n[profiles.x]\nhost = "a"', "current.profile"),
        (
            '[current]\nprofile = "x"\ninstance = 1\n[profiles.x]\nhost = "a"',
            "current.instance",
        ),
        ("profiles = 1", "config 'profiles' must be a table"),
        ('[current]\nprofile = "missing"', "profile not found: missing"),
        ('[current]\nprofile = "x"\n[profiles]\nx = "oops"', "profile 'x' must be a table"),
        (
            '[current]\nprofile = "x"\n[profiles.x]\ntransport = "tcp"\nhost = "a"',
            "invalid transport",
        ),
        ('[current]\nprofile = "x"\n[profiles.x]\ntransport = "ssh"', "needs 'host'"),
        (
            '[current]\nprofile = "x"\n[profiles.x]\ntransport = "ssh"\nhost = 1',
            "'host' must be a string",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\nssh_alias = "eda"\nhost = "a"',
            "removed 'ssh_alias'",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\nhost = "a"\nssh_options = "-o Foo=bar"',
            "'ssh_options' must be an array of strings",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\nhost = "a"\nserver_alive_count_max = -1',
            "non-negative integer",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\nhost = "a"\nport = 0',
            "between 1 and 65535",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\nhost = "a"\nport = 70000',
            "between 1 and 65535",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\ntransport = "local"\ninline = "8192"',
            "'inline' must be an integer",
        ),
        (
            '[current]\nprofile = "x"\n[profiles.x]\ntransport = "local"\nchunk = true',
            "'chunk' must be an integer",
        ),
        ('[profiles.x]\ntransport = "local"', "no profile selected"),
    ],
)
def test_from_config_rejects_invalid_profiles(
    tmp_path: Path,
    body: str,
    message: str,
) -> None:
    path = _write(tmp_path / "skill-connect.toml", body)
    with pytest.raises(SkillConnectError, match=message):
        Client.from_config(path)


def test_cli_and_from_config_share_config_parsing(tmp_path: Path) -> None:
    path = _write(tmp_path / "skill-connect.toml", _local_config(inline=12288))
    public = Client.from_config(path)
    cli_client = _make_client(_read_config(path), None)
    try:
        assert type(public) is type(cli_client)
        assert public.inline == cli_client.inline
        assert public.chunk == cli_client.chunk
    finally:
        public.close()
        cli_client.close()
