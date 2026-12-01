import io

import pytest

from skill_connect.errors import FrameTooLarge, WireError
from skill_connect.protocol import (
    MAGIC,
    FrameReader,
    FrameWriter,
    decode_frame,
    encode_frame,
)


def test_frame_roundtrip() -> None:
    message = {"type": "EXEC", "request_id": "r_1", "code": "1 + 2", "note": "中文"}
    data = encode_frame(message)
    reader = FrameReader(io.BytesIO(data))
    assert reader.read() == message
    assert reader.read() is None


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
