import pytest

from skill_connect import protocol


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, protocol.DEFAULT_CHUNK_SIZE),
        ("bad", protocol.DEFAULT_CHUNK_SIZE),
        (1, protocol.MIN_CHUNK_SIZE),
        (protocol.MIN_CHUNK_SIZE, protocol.MIN_CHUNK_SIZE),
        (128 * 1024, 128 * 1024),
        (protocol.MAX_CHUNK_SIZE, protocol.MAX_CHUNK_SIZE),
        (10**9, protocol.MAX_CHUNK_SIZE),
    ],
)
def test_clamp_chunk_size(value: object, expected: int) -> None:
    assert protocol.clamp_chunk_size(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, protocol.DEFAULT_INLINE_BUDGET),
        ("bad", protocol.DEFAULT_INLINE_BUDGET),
        (1, protocol.MIN_INLINE_BUDGET),
        (128 * 1024, 128 * 1024),
        (protocol.MAX_INLINE_BUDGET, protocol.MAX_INLINE_BUDGET),
        (10**9, protocol.MAX_INLINE_BUDGET),
    ],
)
def test_clamp_inline_budget(value: object, expected: int) -> None:
    assert protocol.clamp_inline_budget(value) == expected


def test_inline_budget_leaves_frame_envelope_margin() -> None:
    assert protocol.MAX_INLINE_BUDGET == protocol.DEFAULT_MAX_FRAME - 64 * 1024
    assert (
        protocol.clamp_inline_budget(protocol.MAX_INLINE_BUDGET + 1) == protocol.MAX_INLINE_BUDGET
    )
