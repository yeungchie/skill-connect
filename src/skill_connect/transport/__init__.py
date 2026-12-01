"""Client transports."""

from typing import Any, Protocol


class Transport(Protocol):
    def send(self, message: dict[str, Any]) -> None: ...

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None: ...

    def close(self) -> None: ...


from .local import LocalTransport  # noqa: E402
from .paramiko import ParamikoTransport  # noqa: E402
from .ssh import SSHTransport  # noqa: E402

__all__ = ["LocalTransport", "ParamikoTransport", "SSHTransport", "Transport"]
