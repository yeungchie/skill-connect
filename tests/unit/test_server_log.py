import json
import os
import stat
from pathlib import Path

import pytest

from skill_connect.server_log import Logger, clip_text


def test_segments_are_sequential(tmp_path: Path) -> None:
    log = Logger(
        "agent",
        tmp_path,
        log_dir=tmp_path / "logs",
        max_bytes=240,
        prefix=("agents", "ABCD-ciw1-agent2"),
    )
    log_dir = Path(log.log_dir)
    try:
        for index in range(20):
            log.event("event_test", index=index, text="x" * 20)
    finally:
        log.close()

    files = sorted(
        log_dir.glob("agent-*.jsonl"),
        key=lambda item: int(item.stem.split("-")[1]),
    )
    assert len(files) > 1
    assert [item.name for item in files] == [
        f"agent-{index}.jsonl" for index in range(1, len(files) + 1)
    ]
    lines = [line for item in files for line in item.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 20
    assert json.loads(lines[0])["event"] == "event_test"


def test_meta_file_is_written(tmp_path: Path) -> None:
    log = Logger(
        "agent",
        tmp_path,
        log_dir=tmp_path / "logs",
        prefix=("agents", "ABCD-ciw1-agent2"),
        meta={"code": "ABCD", "label": "x"},
    )
    try:
        meta = Path(log.log_dir) / "meta.json"
        data = json.loads(meta.read_text(encoding="utf-8"))
        assert data["code"] == "ABCD"
        assert data["hostname"]
    finally:
        log.close()


def test_unwritable_log_dir_disables_logging(tmp_path: Path, capsys) -> None:
    target = tmp_path / "not-a-directory"
    target.write_text("x", encoding="utf-8")

    log = Logger("bridge", tmp_path, log_dir=target, prefix=("bridges", "bridge-1"))

    assert not log.enabled
    assert log.log_dir == ""
    assert log.log_file == ""
    assert "logging disabled" in capsys.readouterr().err


def test_clip_text_marks_truncation() -> None:
    text = "a" * 5000
    clipped = clip_text(text, 4096)

    assert clipped["truncated"] is True
    assert clipped["len"] == 5000
    assert "<<< skill-connect truncated" in clipped["text"]
    assert len(clipped["sha256"]) == 64


def test_off_level_disables_logging(tmp_path: Path) -> None:
    log = Logger("agent", tmp_path, log_dir=tmp_path / "logs", level="off")

    assert not log.enabled
    assert log.log_dir == ""


def test_default_log_dir_uses_test_server_home_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "server-home"
    home.mkdir()
    monkeypatch.setenv("SKILL_CONNECT_TEST_SERVER_HOME", str(home))
    monkeypatch.delenv("SKILL_CONNECT_LOG_DIR", raising=False)
    log = Logger("agent", tmp_path / "runtime", prefix=("agents", "agent-1"))
    try:
        assert log.enabled
        assert str(Path(log.log_dir)).startswith(str(home / "logs"))
    finally:
        log.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_group_read_modes(tmp_path: Path) -> None:
    for group_read, dir_mode, file_mode in (
        (True, 0o750, 0o640),
        (False, 0o700, 0o600),
    ):
        log = Logger(
            "agent",
            tmp_path,
            log_dir=tmp_path / f"logs-{group_read}",
            group_read=group_read,
            prefix=("agents", f"perm-{group_read}"),
        )
        try:
            dir_mode_actual = stat.S_IMODE(Path(log.log_dir).stat().st_mode)
            file_mode_actual = stat.S_IMODE(Path(log.log_file).stat().st_mode)
            assert dir_mode_actual == dir_mode
            assert file_mode_actual == file_mode
            current = Path(log.log_dir)
            root = tmp_path / f"logs-{group_read}"
            while current != root.parent:
                assert stat.S_IMODE(current.stat().st_mode) == dir_mode
                current = current.parent
        finally:
            log.close()
