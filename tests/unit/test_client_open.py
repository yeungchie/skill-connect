import inspect
from pathlib import Path
from typing import Any

import pytest

from skill_connect import Client, Instance, protocol
from skill_connect.errors import ClientClosed, SessionGone, SkillEvalError
from skill_connect.result import ErrorInfo, Result


def test_local_open_binary_roundtrip_and_file_object(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    path = tmp_path / "data.bin"
    try:
        with client.open(path, "w+b") as handle:
            assert not handle.closed
            assert handle.name == str(path)
            handle.write(b"")
            handle.write(b"\x00\xffhello")
            assert handle.tell() == 7
            handle.seek(1)
            assert handle.read(1) == b"\xff"
        assert handle.closed
        with client.open(path, "rb") as handle:
            assert handle.read() == b"\x00\xffhello"
    finally:
        client.close()


def test_local_open_relative_path_uses_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    client = Client.local(runtime=tmp_path / "runtime")
    try:
        with client.open("relative.txt", "w", encoding="utf-8") as handle:
            handle.write("relative")
        assert (tmp_path / "relative.txt").read_text(encoding="utf-8") == "relative"
    finally:
        client.close()


def test_local_open_text_encoding_buffering_and_newline(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    path = tmp_path / "text.txt"
    try:
        with client.open(
            path,
            "w",
            buffering=1,
            encoding="utf-8",
            newline="\n",
        ) as handle:
            handle.write("中文\n")
            assert handle.encoding == "utf-8"
        with client.open(path, "r", encoding="utf-8", errors="strict") as handle:
            assert handle.readline() == "中文\n"
            assert list(handle) == []
        with client.open(path, "rb", buffering=0) as handle:
            assert handle.read() == "中文\n".encode()
    finally:
        client.close()


def test_local_open_rejects_unsupported_or_invalid_arguments(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path)
    path = tmp_path / "x.txt"
    try:
        with pytest.raises(TypeError):
            client.open(123, "r")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            client.open(path, "r", opener=lambda *args: 0)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            client.open(path, "r", closefd=False)  # type: ignore[call-arg]
        with pytest.raises(ValueError):
            client.open(path, "rw")
        with pytest.raises(ValueError):
            client.open(path, "rtb")
        with pytest.raises(ValueError):
            client.open(path, "rb", encoding="utf-8")
        with pytest.raises(ValueError):
            client.open(path, "w", buffering=0)
        with pytest.raises(ValueError):
            client.open(path, "r", newline="x")
        with pytest.raises(LookupError):
            client.open(path, "r", encoding="no-such-codec")
        with pytest.raises(FileNotFoundError):
            client.open(path, "r")
        with pytest.raises(FileNotFoundError):
            client.open("", "r")
        with pytest.raises(ValueError, match="embedded null"):
            client.open("bad\0name", "r")
        with client.open(path, "x", encoding="utf-8") as handle:
            handle.write("exclusive")
        with pytest.raises(FileExistsError):
            client.open(path, "x", encoding="utf-8")
    finally:
        client.close()


def test_open_signatures_match_supported_builtin_parameters() -> None:
    expected = ["self", "file", "mode", "buffering", "encoding", "errors", "newline"]
    assert list(inspect.signature(Client.open).parameters) == expected
    assert list(inspect.signature(Instance.open).parameters) == expected
    client_params = inspect.signature(Client.open).parameters
    assert client_params["mode"].default == "r"
    assert client_params["buffering"].default == -1
    assert client_params["encoding"].default is None
    assert client_params["errors"].default is None
    assert client_params["newline"].default is None


def test_open_rejects_closed_client_and_instance(tmp_path: Path) -> None:
    client = Client.local(runtime=tmp_path / "runtime")
    instance = Instance(client, "ABCD2345")
    client.close()
    with pytest.raises(ClientClosed):
        client.open(tmp_path / "closed.txt", "w")
    with pytest.raises(SessionGone):
        instance.open(tmp_path / "closed.txt", "w")


def test_remote_instance_open_absolute_skips_workdir_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DummyTransport:
        def close(self) -> None:
            pass

    client = Client._for_transport(DummyTransport())  # 不实际建连，open 委托会被替换
    instance = Instance(client, "ABCD2345")
    calls: list[str] = []
    captured: list[tuple[str | bytes, str | bytes | None]] = []

    def fake_exec(code: str, **kwargs: object) -> Result:
        del kwargs
        calls.append(code)
        return Result(status=protocol.STATUS_OK, value=str(tmp_path))

    def fake_open(prepared: Any, *, base: Any) -> str:
        captured.append((prepared.file, base))
        return "opened"

    monkeypatch.setattr(instance, "exec", fake_exec)
    monkeypatch.setattr(client, "_open_prepared", fake_open)
    try:
        assert instance.open("/absolute/file", "rb") == "opened"
        assert calls == []
        assert captured == [("/absolute/file", None)]

        captured.clear()
        assert instance.open("relative/file", "rb") == "opened"
        assert calls == ["getWorkingDir()"]
        assert captured == [("relative/file", str(tmp_path))]
    finally:
        client.close()


def test_instance_open_rejects_empty_workdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path / "runtime")
    instance = Instance(client, "ABCD2345")
    monkeypatch.setattr(
        instance,
        "exec",
        lambda code, **kwargs: Result(status=protocol.STATUS_OK, value=""),
    )
    try:
        with pytest.raises(Exception, match="working directory"):
            instance.open("x.txt", "w")
    finally:
        client.close()


def test_instance_open_raises_get_working_dir_result_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client.local(runtime=tmp_path / "runtime")
    instance = Instance(client, "ABCD2345")
    monkeypatch.setattr(
        instance,
        "exec",
        lambda code, **kwargs: Result(
            status=protocol.STATUS_ERROR,
            error=ErrorInfo(code="SKILL_EVAL_ERROR", message="working dir failed"),
        ),
    )
    try:
        with pytest.raises(SkillEvalError, match="working dir failed"):
            instance.open("x.txt", "w")
    finally:
        client.close()
