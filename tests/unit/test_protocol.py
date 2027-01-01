import io

import pytest

from skill_connect import PROTOCOL_VERSION as PUBLIC_PROTOCOL_VERSION
from skill_connect.client.result import _session_from_registry
from skill_connect.errors import FrameTooLarge, WireError
from skill_connect.protocol import (
    DETACH,
    FRAME_BINARY,
    FRAME_JSON,
    MAGIC,
    PROTOCOL_VERSION,
    BinaryFrame,
    FrameReader,
    FrameWriter,
    decode_frame,
    display_code,
    encode_frame,
)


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
    assert protocol.RUN_CANCEL == "RUN_CANCEL"
    assert protocol.RUN_RESULT == "RUN_RESULT"
    assert protocol.RUN_BEGIN == "RUN_BEGIN"
    assert protocol.RUN_CHUNK == "RUN_CHUNK"
    assert protocol.RUN_END == "RUN_END"


def test_session_registry_prefers_last_seen() -> None:
    session = _session_from_registry({"instance_id": "ABCD2345", "start_time": 10, "last_seen": 20})
    assert session.last_seen == 20


def test_session_registry_normalizes_agent_version() -> None:
    session = _session_from_registry({"instance_id": "ABCD2345", "agent_version": " 0.2.0 "})
    assert session.agent_version == "0.2.0"
    assert (
        _session_from_registry({"instance_id": "ABCD2345", "agent_version": None}).agent_version
        == ""
    )


def test_session_registry_defaults_and_preserves_origin() -> None:
    assert _session_from_registry({"instance_id": "ABCD2345"}).origin == "unknown"
    assert _session_from_registry({"instance_id": "ABCD2345", "origin": " "}).origin == "unknown"
    assert _session_from_registry({"instance_id": "ABCD2345", "origin": None}).origin == "unknown"
    assert _session_from_registry({"instance_id": "ABCD2345", "origin": "headless_gui"}).origin == (
        "headless_gui"
    )


def test_frame_roundtrip() -> None:
    message = {"type": "EXEC", "request_id": "r_1", "code": "1 + 2", "note": "中文"}
    data = encode_frame(message)
    assert data[4] == FRAME_JSON
    reader = FrameReader(io.BytesIO(data))
    assert reader.read() == message
    assert reader.read() is None


def test_binary_frame_roundtrip_preserves_raw_bytes() -> None:
    frame = BinaryFrame(
        {"type": "FILE_DATA", "request_id": "r_1", "seq": 0},
        b"\x00\xff\x80\r\n" + "中文".encode(),
    )
    data = encode_frame(frame)
    assert data[4] == FRAME_BINARY
    reader = FrameReader(io.BytesIO(data))
    assert reader.read() == frame
    assert reader.read() is None


def test_binary_frame_roundtrip_allows_empty_data() -> None:
    frame = BinaryFrame({"type": "FILE_DATA", "request_id": "r_1"}, b"")
    assert FrameReader(io.BytesIO(encode_frame(frame))).read() == frame


def test_mixed_json_and_binary_frames_keep_stream_order() -> None:
    frames = [
        {"type": "FILE_OPEN", "request_id": "r_1"},
        BinaryFrame({"type": "FILE_DATA", "request_id": "r_2"}, b"abc\x00"),
        {"type": "ACK", "request_id": "r_1"},
    ]
    stream = io.BytesIO(b"".join(encode_frame(frame) for frame in frames))
    reader = FrameReader(stream)
    assert [reader.read(), reader.read(), reader.read(), reader.read()] == [*frames, None]


def test_reader_pump_routes_binary_frame_by_request_id() -> None:
    from skill_connect.transport._pump import ReaderPump

    frame = BinaryFrame({"type": "FILE_DATA", "request_id": "r_bin"}, b"payload")
    pump = ReaderPump(io.BytesIO(encode_frame(frame)))
    replies = pump.expect("r_bin")
    pump.start()
    try:
        assert replies.get(timeout=1.0) == frame
    finally:
        pump.close()
        pump.join()


def test_decode_frame_rejects_unknown_kind() -> None:
    body = b"\x7f{}"
    header = len(body).to_bytes(4, "big")
    with pytest.raises(WireError, match="kind"):
        decode_frame(header, body)


def test_decode_frame_rejects_empty_body() -> None:
    with pytest.raises(WireError, match="empty"):
        decode_frame(b"\x00\x00\x00\x00", b"")


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (bytes([FRAME_BINARY]) + b"\x00\x00", "metadata length"),
        (bytes([FRAME_BINARY]) + (10).to_bytes(4, "big") + b"{}", "metadata"),
        (bytes([FRAME_BINARY]) + (2).to_bytes(4, "big") + b"[]", "JSON object"),
        (bytes([FRAME_BINARY]) + (1).to_bytes(4, "big") + b"{", "JSON"),
    ],
)
def test_decode_frame_rejects_invalid_binary_frame(body: bytes, match: str) -> None:
    header = len(body).to_bytes(4, "big")
    with pytest.raises(WireError, match=match):
        decode_frame(header, body)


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
