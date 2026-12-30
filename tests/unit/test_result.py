from __future__ import annotations

import pytest

from skill_connect import protocol
from skill_connect.client.result import ErrorInfo, Result
from skill_connect.errors import BusyError, SkillEvalError, SkillTimeout, UncertainError


@pytest.mark.parametrize(
    ("status", "error", "exception_type"),
    [
        (protocol.STATUS_BUSY, ErrorInfo(code="busy", message="busy"), BusyError),
        (
            protocol.STATUS_TIMEOUT,
            ErrorInfo(code="timeout", message="timed out"),
            SkillTimeout,
        ),
        (
            protocol.STATUS_UNCERTAIN,
            ErrorInfo(code="uncertain", message="result uncertain"),
            UncertainError,
        ),
        (protocol.STATUS_ERROR, None, SkillEvalError),
    ],
)
def test_raise_for_status_preserves_request_id(
    status: str,
    error: ErrorInfo | None,
    exception_type: type[Exception],
) -> None:
    result = Result(status=status, error=error, request_id="r_status")

    with pytest.raises(exception_type) as exc_info:
        result.raise_for_status()

    assert exc_info.value.request_id == "r_status"
