import json
from pathlib import Path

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
