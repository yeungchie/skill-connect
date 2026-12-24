import io

import pytest

from skill_connect import PROTOCOL_VERSION as PUBLIC_PROTOCOL_VERSION
from skill_connect.errors import FrameTooLarge, WireError
from skill_connect.protocol import (
    DETACH,
    MAGIC,
    PROTOCOL_VERSION,
    FrameReader,
    FrameWriter,
    decode_frame,
    display_code,
    encode_frame,
)
from skill_connect.result import _session_from_registry


def test_protocol_version_exposes_detach() -> None:
    assert PUBLIC_PROTOCOL_VERSION == PROTOCOL_VERSION
    assert PROTOCOL_VERSION == 1
    assert MAGIC == b"SKILL-CONNECT/1\n"
    assert DETACH == "DETACH"


def test_protocol_exposes_run_frames() -> None:
    from skill_connect import protocol

    assert protocol.RUN == "RUN"
    assert protocol.RUN_READY == "RUN_READY"
    assert protocol.RUN_INPUT == "RUN_INPUT"
    assert protocol.RUN_RESULT == "RUN_RESULT"
    assert protocol.RUN_BEGIN == "RUN_BEGIN"
    assert protocol.RUN_CHUNK == "RUN_CHUNK"
    assert protocol.RUN_END == "RUN_END"


def test_session_registry_prefers_last_seen() -> None:
    session = _session_from_registry({"instance_id": "ABCD2345", "start_time": 10, "last_seen": 20})
    assert session.last_seen == 20


def test_frame_roundtrip() -> None:
    message = {"type": "EXEC", "request_id": "r_1", "code": "1 + 2", "note": "中文"}
    data = encode_frame(message)
    reader = FrameReader(io.BytesIO(data))
    assert reader.read() == message
    assert reader.read() is None


def test_frame_roundtrip_lone_surrogate() -> None:
    message = {"type": "RUN", "args": ["python", "-c", "pass", "bad\udcffname"]}
    data = encode_frame(message)
    assert b"bad\\udcffname" in data
    assert FrameReader(io.BytesIO(data)).read() == message


def test_display_code_groups_eight_chars_only() -> None:
    assert display_code("7K4M2XQ9") == "7K4M-2XQ9"
    assert display_code("ABCD") == "ABCD"
    assert display_code("ABCDEFGHIJ") == "ABCDEFGHIJ"


def test_frame_rejects_oversize() -> None:
    with pytest.raises(FrameTooLarge):
        encode_frame({"type": "EXEC", "code": "x" * 64}, max_frame=16)


def test_decode_frame_detects_short_payload() -> None:
    payload = b'{"type":"PING"}'
    header = (len(payload) + 1).to_bytes(4, "big")
    with pytest.raises(WireError):
        decode_frame(header, payload)


def test_reader_skips_preamble_until_magic() -> None:
    frame = encode_frame({"type": "HELLO"})
    stream = io.BytesIO(b"some ssh banner\n" + MAGIC + frame)
    reader = FrameReader(stream)
    reader.read_magic()
    assert reader.read() == {"type": "HELLO"}


def test_writer_flushes() -> None:
    stream = io.BytesIO()
    FrameWriter(stream).write({"type": "BYE"})
    assert FrameReader(io.BytesIO(stream.getvalue())).read() == {"type": "BYE"}
