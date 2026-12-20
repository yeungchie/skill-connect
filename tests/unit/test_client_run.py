import os
import subprocess
import sys
from pathlib import Path

import pytest

from skill_connect import Client
from skill_connect.errors import ClientClosed


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_local_run_returns_completed_process_and_preserves_binary_output(
    tmp_path: Path,
) -> None:
    client = Client.local(runtime=tmp_path)
    code = (
        "import sys; "
        "sys.stdout.buffer.write(b'\\x00\\xff\\x10'); "
        "sys.stderr.buffer.write(b'\\xfe\\x00')"
    )
    try:
        result = client.run(_python(code))
    finally:
        client.close()

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.args == _python(code)
    assert result.returncode == 0
    assert result.stdout == b"\x00\xff\x10"
    assert result.stderr == b"\xfe\x00"


def test_local_run_text_encoding_and_errors(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    try:
        result = client.run(
            _python("import sys; sys.stdout.buffer.write('中文'.encode('utf-8'))"),
            encoding="utf-8",
        )
        assert isinstance(result.stdout, str)
        assert result.stdout == "中文"

        replaced = client.run(
            _python("import sys; sys.stdout.buffer.write(b'a\\xffb')"),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert replaced.stdout == "a\ufffdb"
    finally:
        client.close()


def test_local_run_input_matches_text_and_bytes_modes(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    try:
        binary = client.run(_python(echo), input=b"\x00\xff")
        assert binary.stdout == b"\x00\xff"

        text = client.run(
            _python(echo),
            input="你好",
            text=True,
            encoding="utf-8",
        )
        assert text.stdout == "你好"

        empty = client.run(_python(echo), timeout=5.0)
        assert empty.stdout == b""

        with pytest.raises(TypeError):
            client.run(_python(echo), input=b"x", text=True)
        with pytest.raises(TypeError):
            client.run(_python(echo), input="x", text=False)
    finally:
        client.close()


def test_local_run_check_and_nonzero_exit(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    code = "import sys; sys.stdout.write('out'); sys.stderr.write('err'); sys.exit(3)"
    try:
        result = client.run(
            _python(code),
            text=True,
            encoding="utf-8",
            shell=False,
        )
        assert result.returncode == 3
        assert result.stdout == "out"
        assert result.stderr == "err"

        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                check=True,
            )
        assert excinfo.value.returncode == 3
        assert excinfo.value.stdout == "out"
        assert excinfo.value.stderr == "err"
    finally:
        client.close()


def test_local_run_timeout_keeps_partial_output(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    code = "import sys, time; sys.stdout.write('start'); sys.stdout.flush(); time.sleep(5)"
    try:
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            client.run(
                _python(code),
                text=True,
                encoding="utf-8",
                timeout=0.2,
            )
        assert excinfo.value.timeout == pytest.approx(0.2)
        assert excinfo.value.output == "start"
    finally:
        client.close()


def test_local_run_shell_switch_cwd_and_env(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    env = dict(os.environ)
    env["SKILL_CONNECT_RUN_TEST"] = "ok-value"
    try:
        shell_result = client.run(
            "echo hello",
            shell=True,
            text=True,
            encoding="utf-8",
        )
        assert shell_result.returncode == 0
        assert shell_result.stdout.strip() == "hello"

        result = client.run(
            _python(
                "import os; print(os.getcwd()); print(os.environ.get('SKILL_CONNECT_RUN_TEST'))"
            ),
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
        )
        lines = result.stdout.splitlines()
        assert Path(lines[0]).resolve() == tmp_path.resolve()
        assert lines[1] == "ok-value"
    finally:
        client.close()


def test_local_run_closed_client_is_rejected(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    client.close()
    with pytest.raises(ClientClosed):
        client.run(_python("pass"))
