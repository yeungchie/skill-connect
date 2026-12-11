import json
import os
from pathlib import Path

import pytest

from skill_connect import _runtime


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


def test_find_instance_normalizes_code(tmp_path: Path) -> None:
    directory = tmp_path / "instances"
    directory.mkdir()
    (directory / "ABCD.json").write_text('{"pid": 1}', encoding="utf-8")
    assert _runtime.find_instance(tmp_path, "ab-cd") == {"pid": 1, "instance_id": "ABCD"}
    assert _runtime.find_instance(tmp_path, "ZZZZ") is None
