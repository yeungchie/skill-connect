import os
from dataclasses import replace

import pytest
from e2e.support import E2EConfigError, load_config, parse_env_file


def _clear_e2e_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("SKILL_CONNECT_E2E_"):
            monkeypatch.delenv(key, raising=False)


def test_parse_env_file_handles_quotes_comments_and_export(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(
            [
                "# comment",
                "",
                "PLAIN=value # comment",
                "SINGLE='literal # value'",
                'DOUBLE="line\\\\nnext"',
                "export EXPORTED='yes'",
                "EMPTY=",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    values = parse_env_file(path)
    assert values["PLAIN"] == "value"
    assert values["SINGLE"] == "literal # value"
    assert values["DOUBLE"] == "line\\nnext"
    assert values["EXPORTED"] == "yes"
    assert values["EMPTY"] == ""


def test_load_config_precedence_and_password_is_not_read_from_dotenv(tmp_path, monkeypatch):
    _clear_e2e_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "SKILL_CONNECT_E2E_HOST=file-host",
                "SKILL_CONNECT_E2E_USER=file-user",
                "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example",
                'SKILL_CONNECT_E2E_CIW_COMMAND=sh "$HOME/work/dbAccess.sh" {script}',
                "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il",
                'SKILL_CONNECT_E2E_SSH_OPTIONS=["-o", "BatchMode=yes"]',
                "SKILL_CONNECT_E2E_PASSWORD=must-not-be-read",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SKILL_CONNECT_E2E_HOST", "env-host")

    config = load_config(env_file=env_file)
    assert config.host == "env-host"
    assert config.user == "file-user"
    assert config.remote_workdir == "/srv/example"
    assert config.ssh_options == ("-o", "BatchMode=yes")
    assert config.password is None
    assert "must-not-be-read" not in repr(config)


def test_load_config_reports_missing_keys_and_invalid_values(tmp_path, monkeypatch):
    _clear_e2e_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example\n"
        "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il\n",
        encoding="utf-8",
    )
    with pytest.raises(E2EConfigError, match=r"SKILL_CONNECT_E2E_CIW_COMMAND"):
        load_config(env_file=env_file)

    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example\n"
        "SKILL_CONNECT_E2E_CIW_COMMAND=run {script}\n",
        encoding="utf-8",
    )
    with pytest.raises(E2EConfigError, match=r"SKILL_CONNECT_E2E_SKILL_OO_LOAD"):
        load_config(env_file=env_file)

    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=relative/path\n"
        "SKILL_CONNECT_E2E_CIW_COMMAND=run {script}\n"
        "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il\n",
        encoding="utf-8",
    )
    with pytest.raises(E2EConfigError, match="REMOTE_WORKDIR must be an absolute path"):
        load_config(env_file=env_file)

    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example\n"
        "SKILL_CONNECT_E2E_CIW_COMMAND=run-without-placeholder\n"
        "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il\n",
        encoding="utf-8",
    )
    with pytest.raises(E2EConfigError, match=r"\{script\}"):
        load_config(env_file=env_file)


def test_build_remote_command_quotes_environment_values(tmp_path, monkeypatch):
    _clear_e2e_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example\n"
        "SKILL_CONNECT_E2E_CIW_COMMAND=run {script}\n"
        "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il\n",
        encoding="utf-8",
    )
    config = load_config(env_file=env_file)
    command = config.build_remote_command(
        runtime="/tmp/e2e runtime",
        log_dir="/tmp/e2e logs",
    )
    assert command.startswith("env ")
    assert "SKILL_CONNECT_RUNTIME_DIR='/tmp/e2e runtime'" in command
    assert "SKILL_CONNECT_LOG_DIR='/tmp/e2e logs'" in command
    assert '"$HOME/.skill-connect/server/run-python.sh" -m skill_connect.bridge' in command


def test_server_python_and_isolated_server_home(tmp_path, monkeypatch):
    _clear_e2e_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SKILL_CONNECT_E2E_HOST=example\n"
        "SKILL_CONNECT_E2E_REMOTE_WORKDIR=/srv/example\n"
        "SKILL_CONNECT_E2E_CIW_COMMAND=run {script}\n"
        "SKILL_CONNECT_E2E_SKILL_OO_LOAD=/opt/skill-oo/load.il\n"
        "SKILL_CONNECT_E2E_SERVER_PYTHON=/opt/venv/bin/python\n",
        encoding="utf-8",
    )
    config = load_config(env_file=env_file)
    assert config.server_python == "/opt/venv/bin/python"
    config = replace(config, server_home="/tmp/e2e server root")
    command = config.build_remote_command(
        runtime="/tmp/e2e runtime",
        log_dir="/tmp/e2e logs",
    )
    assert "SKILL_CONNECT_TEST_SERVER_HOME='/tmp/e2e server root'" in command
    assert "'/tmp/e2e server root/server/run-python.sh' -m skill_connect.bridge" in command
    assert "SKILL_CONNECT_RUNTIME_DIR='/tmp/e2e runtime'" in command
