from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from skill_connect._internal.runtime import read_registry


def wait_for_registry(
    runtime: Path,
    code: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Wait until the requested instance (or any instance) is active and connectable."""

    directory = runtime / "instances"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if code is not None:
            paths = [directory / f"{code}.json"]
        elif directory.is_dir():
            paths = sorted(directory.glob("*.json"))
        else:
            paths = []
        for path in paths:
            data = read_registry(path)
            if data is not None and data.get("state") == "active" and data.get("socket"):
                return data
        time.sleep(0.01)
    suffix = f" {code}" if code else ""
    raise AssertionError(f"agent{suffix} did not become active")
