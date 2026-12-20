from typing import Any

from skill_connect import protocol
from skill_connect.bridge.run import RunService


def _run_frame(request_id: str, *, input_size: int | None) -> dict[str, Any]:
    return {
        "type": protocol.RUN,
        "request_id": request_id,
        "args": ["echo"],
        "shell": False,
        "timeout": None,
        "cwd": None,
        "env": None,
        "input_size": input_size,
    }


def test_run_service_rejects_duplicate_request_id_against_pending_input() -> None:
    frames: list[dict[str, Any]] = []
    service = RunService(frames.append)
    try:
        service.handle(_run_frame("r_pending", input_size=4))
        service.handle(_run_frame("r_pending", input_size=4))
        service.handle(_run_frame("r_pending", input_size=0))
    finally:
        service.close()

    errors = [frame for frame in frames if frame.get("type") == protocol.ERROR]
    assert len(errors) == 2
    assert all(error["error"]["code"] == "PROTOCOL_ERROR" for error in errors)
