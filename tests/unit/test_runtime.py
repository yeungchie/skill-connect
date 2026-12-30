import json
import os
import stat
from pathlib import Path

import pytest

from skill_connect._internal import runtime as _runtime


def test_normalize_code_strips_separators() -> None:
    assert _runtime.normalize_code(" ab-cd ef ") == "ABCDEF"


def test_runtime_dir_expands_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILL_CONNECT_RUNTIME_DIR", "~/skill-connect-test")
    assert _runtime.runtime_dir() == Path("~/skill-connect-test").expanduser()


def test_read_instances_skips_broken_entries(tmp_path: Path) -> None:
    directory = tmp_path / "instances"
    directory.mkdir()
    (directory / "ABCD.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    (directory / "BROKEN.json").write_text("{", encoding="utf-8")
    entries = _runtime.read_instances(tmp_path)
    assert [entry["instance_id"] for entry in entries] == ["ABCD"]


def test_read_instances_hides_starting_placeholders(tmp_path: Path) -> None:
    directory = tmp_path / "instances"
    directory.mkdir()
    (directory / "ACTIVE01.json").write_text(
        json.dumps({"state": "active", "pid": os.getpid(), "socket": "tcp:127.0.0.1:1"}),
        encoding="utf-8",
    )
    (directory / "START001.json").write_text(
        json.dumps({"state": "starting", "pid": os.getpid(), "socket": ""}),
        encoding="utf-8",
    )

    entries = _runtime.read_instances(tmp_path)

    assert [entry["instance_id"] for entry in entries] == ["ACTIVE01"]


def test_read_registry_retries_transient_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "ABCD.json"
    path.write_text('{"pid": 1}', encoding="utf-8")
    original = Path.read_text
    attempts = 0

    def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal attempts
        if self == path and attempts < 2:
            attempts += 1
            exc = PermissionError("sharing violation")
            exc.winerror = 32
            raise exc
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)

    assert _runtime.read_registry(path) == {"pid": 1}
    assert attempts == 2


def test_replace_file_retries_transient_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.json"
    target = tmp_path / "target.json"
    source.write_text("new", encoding="utf-8")
    original = _runtime.os.replace
    attempts = 0

    def flaky_replace(src: object, dst: object) -> None:
        nonlocal attempts
        if attempts < 2:
            attempts += 1
            exc = PermissionError("sharing violation")
            exc.winerror = 32
            raise exc
        original(src, dst)

    monkeypatch.setattr(_runtime.os, "replace", flaky_replace)

    _runtime.replace_file(source, target)

    assert attempts == 2
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()


def test_windows_permission_error_is_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_runtime.os, "name", "nt")
    assert _runtime._is_transient_io_error(PermissionError("busy"))


def test_find_instance_normalizes_code(tmp_path: Path) -> None:
    directory = tmp_path / "instances"
    directory.mkdir()
    (directory / "ABCD.json").write_text('{"pid": 1}', encoding="utf-8")
    assert _runtime.find_instance(tmp_path, "ab-cd") == {"pid": 1, "instance_id": "ABCD"}
    assert _runtime.find_instance(tmp_path, "ZZZZ") is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_ensure_private_dirs_corrects_existing_mode(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    child = root / "logs"
    child.mkdir(parents=True, mode=0o755)

    assert _runtime.ensure_private_dirs(child, 0o750, root=root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o750
    assert stat.S_IMODE(child.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_ensure_private_dirs_rejects_symlink(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    target = tmp_path / "target"
    root.mkdir()
    target.mkdir()
    (root / "link").symlink_to(target, target_is_directory=True)

    assert not _runtime.ensure_private_dirs(root / "link", 0o750, root=root)


def test_ensure_private_dirs_rejects_path_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    root.mkdir()

    assert not _runtime.ensure_private_dirs(tmp_path / "outside", 0o750, root=root)
