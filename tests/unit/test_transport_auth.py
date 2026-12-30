import collections
import subprocess
import types

import pytest

from skill_connect import Client
from skill_connect.errors import TransportError
from skill_connect.transport import paramiko as paramiko_transport
from skill_connect.transport import ssh as ssh_transport


def test_resolve_target_reports_proxyjump(monkeypatch: pytest.MonkeyPatch) -> None:
    completed = subprocess.CompletedProcess(
        args=["ssh", "-G", "lab"],
        returncode=0,
        stdout="hostname 127.0.0.1\nuser virtuoso-user\nproxyjump jump.example\n",
        stderr="",
    )
    monkeypatch.setattr(
        paramiko_transport.subprocess,
        "run",
        lambda *args, **kwargs: completed,
    )

    target = paramiko_transport._resolve_target("lab")

    assert target.hostname == "127.0.0.1"
    assert target.user == "virtuoso-user"
    assert target.proxy == "proxyjump jump.example"


def test_paramiko_rejects_proxyjump_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        paramiko_transport.importlib,
        "import_module",
        lambda name: types.SimpleNamespace(),
    )
    monkeypatch.setattr(
        paramiko_transport,
        "_resolve_target",
        lambda destination: paramiko_transport._SSHTarget(
            hostname="127.0.0.1",
            proxy="proxyjump jump.example",
        ),
    )

    with pytest.raises(TransportError, match="ProxyCommand or ProxyJump"):
        paramiko_transport.ParamikoTransport("lab", password="secret")


def test_paramiko_missing_dependency_mentions_ssh_password_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_import(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(paramiko_transport.importlib, "import_module", fail_import)

    with pytest.raises(TransportError) as excinfo:
        paramiko_transport.ParamikoTransport("host", password="secret")

    message = str(excinfo.value)
    assert "ssh-password" in message
    assert "pip install 'skill-connect[ssh-password]'" in message
    assert "uv sync --extra ssh-password" in message
    assert "skill-connect[full]" in message


def test_paramiko_authentication_failure_mentions_mfa(monkeypatch: pytest.MonkeyPatch) -> None:
    class AuthenticationException(Exception):
        allowed_types = ("keyboard-interactive",)

    class FakeClient:
        def load_system_host_keys(self) -> None:
            pass

        def load_host_keys(self, filename: str) -> None:
            pass

        def set_missing_host_key_policy(self, policy: object) -> None:
            pass

        def connect(self, **kwargs: object) -> None:
            raise AuthenticationException("Authentication failed.")

        def close(self) -> None:
            pass

    fake_paramiko = types.SimpleNamespace(
        AuthenticationException=AuthenticationException,
        SSHClient=FakeClient,
        AutoAddPolicy=lambda: object(),
        RejectPolicy=lambda: object(),
    )
    monkeypatch.setattr(
        paramiko_transport.importlib,
        "import_module",
        lambda name: fake_paramiko,
    )

    with pytest.raises(TransportError) as excinfo:
        paramiko_transport.ParamikoTransport("host", password="secret")

    message = str(excinfo.value)
    assert "keyboard-interactive/MFA" in message
    assert "public-key authentication" in message


def test_ssh_args_include_batchmode_and_proxyjump() -> None:
    args = ssh_transport._build_args(
        "lab",
        user="virtuoso-user",
        port=2222,
        key=None,
        ssh_options=["-o", "ProxyJump=jump.example"],
        remote_command=None,
        connect_timeout=10.0,
    )

    assert "BatchMode=yes" in args
    assert "ServerAliveInterval=15" in args
    assert "ServerAliveCountMax=8" in args
    assert "ProxyJump=jump.example" in args
    assert args[-3:] == ["--", "lab", ssh_transport.DEFAULT_REMOTE_COMMAND]


def test_default_remote_command_uses_run_python_launcher() -> None:
    command = '"$HOME/.skill-connect/server/run-python.sh" -m skill_connect.bridge'
    assert command == ssh_transport.DEFAULT_REMOTE_COMMAND
    assert command == paramiko_transport.DEFAULT_REMOTE_COMMAND


def test_build_remote_command_with_test_server_home() -> None:
    assert ssh_transport._build_remote_command() == ssh_transport.DEFAULT_REMOTE_COMMAND
    command = ssh_transport._build_remote_command(
        "/tmp/server-home",
        {
            "SKILL_CONNECT_RUNTIME_DIR": "/tmp/runtime dir",
            "SKILL_CONNECT_TEST_SERVER_HOME": "/tmp/ignored",
        },
    )
    assert command.startswith("env ")
    assert "SKILL_CONNECT_RUNTIME_DIR='/tmp/runtime dir'" in command
    assert "SKILL_CONNECT_TEST_SERVER_HOME=/tmp/server-home" in command
    assert "/tmp/server-home/server/run-python.sh -m skill_connect.bridge" in command


def test_client_server_home_private_command(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    class FakeTransport:
        def __init__(self, *args, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("skill_connect.client.core.SSHTransport", FakeTransport)
    client = Client.host("lab", _server_home="/tmp/server-home")
    client._make_remote_transport()
    command = captured["remote_command"]
    assert "SKILL_CONNECT_TEST_SERVER_HOME=/tmp/server-home" in command
    assert "/tmp/server-home/server/run-python.sh -m skill_connect.bridge" in command

    with pytest.raises(ValueError, match="cannot be combined"):
        Client.host("lab", _server_home="/tmp/server-home", remote_command="custom")
    with pytest.raises(ValueError, match="absolute POSIX path"):
        Client.host("lab", _server_home="relative")


def test_ssh_args_let_user_override_keepalive() -> None:
    args = ssh_transport._build_args(
        "lab",
        user=None,
        port=None,
        key=None,
        ssh_options=["-o", "ServerAliveInterval=30", "-oServerAliveCountMax=12"],
        remote_command=None,
        connect_timeout=10.0,
    )

    assert "ServerAliveInterval=15" not in args
    assert "ServerAliveCountMax=8" not in args
    assert "ServerAliveInterval=30" in args
    assert "-oServerAliveCountMax=12" in args


def test_ssh_args_keep_default_for_partial_override() -> None:
    args = ssh_transport._build_args(
        "lab",
        user=None,
        port=None,
        key=None,
        ssh_options=["-o", "ServerAliveInterval=30"],
        remote_command=None,
        connect_timeout=10.0,
    )

    assert "ServerAliveInterval=15" not in args
    assert "ServerAliveCountMax=8" in args


def test_ssh_args_accept_server_alive_parameters() -> None:
    args = ssh_transport._build_args(
        "lab",
        user=None,
        port=None,
        key=None,
        ssh_options=None,
        remote_command=None,
        connect_timeout=10.0,
        server_alive_interval=30,
        server_alive_count_max=12,
    )

    assert "ServerAliveInterval=30" in args
    assert "ServerAliveCountMax=12" in args


def test_ssh_args_reject_conflicting_server_alive() -> None:
    with pytest.raises(ValueError, match="conflicts with ssh_options"):
        ssh_transport._build_args(
            "lab",
            user=None,
            port=None,
            key=None,
            ssh_options=["-o", "ServerAliveCountMax=30"],
            remote_command=None,
            connect_timeout=10.0,
            server_alive_count_max=12,
        )


def test_ssh_args_reject_negative_server_alive() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        ssh_transport._build_args(
            "lab",
            user=None,
            port=None,
            key=None,
            ssh_options=None,
            remote_command=None,
            connect_timeout=10.0,
            server_alive_interval=-1,
        )


def test_client_passes_server_alive_to_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    from skill_connect import Client
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    class FakeTransport:
        def __init__(self, destination: str, **kwargs: object) -> None:
            seen["destination"] = destination
            seen.update(kwargs)

    monkeypatch.setattr(client_module, "SSHTransport", FakeTransport)
    client = Client.host(
        "eda-01",
        server_alive_interval=30,
        server_alive_count_max=12,
    )

    client._make_remote_transport()

    assert seen["destination"] == "eda-01"
    assert seen["server_alive_interval"] == 30
    assert seen["server_alive_count_max"] == 12


def test_client_password_uses_paramiko_with_same_destination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from skill_connect import Client
    from skill_connect.client import core as client_module

    seen: dict[str, object] = {}

    class FakeTransport:
        def __init__(self, destination: str, **kwargs: object) -> None:
            seen["destination"] = destination
            seen.update(kwargs)

    monkeypatch.setattr(client_module, "ParamikoTransport", FakeTransport)
    client = Client.host("eda-01", user="virtuoso-user", password="secret")

    client._make_remote_transport()

    assert seen["destination"] == "eda-01"
    assert seen["user"] == "virtuoso-user"
    assert seen["password"] == "secret"
    assert "ssh_alias" not in seen


def test_ssh_error_text_includes_authentication_hint() -> None:
    transport = object.__new__(ssh_transport.SSHTransport)
    transport.command = ["ssh", "lab"]
    transport._stderr = collections.deque(
        ["Permission denied (publickey,keyboard-interactive)."],
        maxlen=20,
    )

    message = transport._error_text()

    assert "BatchMode=yes" in message
    assert "public-key authentication" in message


def test_ssh_error_text_skips_hint_for_unrelated_failure() -> None:
    transport = object.__new__(ssh_transport.SSHTransport)
    transport.command = ["ssh", "lab"]
    transport._stderr = collections.deque(["Connection refused"], maxlen=20)

    assert "BatchMode=yes" not in transport._error_text()


def test_paramiko_defaults_to_reject_host_key_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    reject = object()
    captured: dict[str, object] = {}

    class FakeClient:
        def load_system_host_keys(self) -> None:
            captured["system"] = True

        def load_host_keys(self, filename: str) -> None:
            captured["user"] = filename

        def set_missing_host_key_policy(self, policy: object) -> None:
            captured["policy"] = policy

        def connect(self, **kwargs: object) -> None:
            raise paramiko_transport.TransportError("stop after policy setup")

        def close(self) -> None:
            pass

    fake_paramiko = types.SimpleNamespace(
        SSHClient=FakeClient,
        RejectPolicy=lambda: reject,
        AutoAddPolicy=lambda: "auto",
    )
    monkeypatch.setattr(
        paramiko_transport.importlib,
        "import_module",
        lambda name: fake_paramiko,
    )

    with pytest.raises(TransportError):
        paramiko_transport.ParamikoTransport("host", password="secret")

    assert captured.get("policy") is reject


def test_ssh_build_args_rejects_option_like_destination() -> None:
    with pytest.raises(TransportError, match="must not start"):
        ssh_transport._build_args(
            "-oProxyCommand=echo",
            user=None,
            port=None,
            key=None,
            ssh_options=None,
            remote_command=None,
            connect_timeout=10.0,
        )


def test_client_rejects_option_like_destination() -> None:
    from skill_connect.client import Client

    with pytest.raises(TransportError, match="must not start"):
        Client.host("-oProxyCommand=echo")
