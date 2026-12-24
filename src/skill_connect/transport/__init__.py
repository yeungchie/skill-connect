"""Client transports."""

from __future__ import annotations

import queue
from typing import Any, Protocol

from ..protocol import BinaryFrame


class Transport(Protocol):
    def send(self, message: dict[str, Any] | BinaryFrame) -> None: ...

    def recv(self, timeout: float | None = None) -> dict[str, Any] | BinaryFrame | None: ...

    def expect(self, key: str) -> queue.Queue[Any]: ...

    def release(self, key: str) -> None: ...

    def close(self) -> None: ...


from .local import LocalTransport  # noqa: E402
from .paramiko import ParamikoTransport  # noqa: E402
from .ssh import SSHTransport  # noqa: E402

__all__ = ["LocalTransport", "ParamikoTransport", "SSHTransport", "Transport"]
