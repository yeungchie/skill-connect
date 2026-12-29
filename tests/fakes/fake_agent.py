"""A minimal Agent socket peer for Bridge failure-path tests."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
from typing import Any

from skill_connect import protocol


class FakeAgentServer:
    """Accept one AgentLink handshake, read one frame, then close the socket."""

    def __init__(
        self,
        *,
        agent_pid: int | None = None,
        agent_version: str | None = None,
        legacy_version: bool = False,
    ) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.server.settimeout(5.0)
        self.port = self.server.getsockname()[1]
        self.agent_pid = os.getpid() if agent_pid is None else agent_pid
        self.agent_version = agent_version
        self.legacy_version = legacy_version
        self.hello: dict[str, Any] | None = None
        self.received: list[dict[str, Any]] = []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run, name="fake-agent", daemon=True)
        self.thread.start()

    @property
    def address(self) -> str:
        return f"tcp:127.0.0.1:{self.port}"

    def _run(self) -> None:
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        try:
            conn.settimeout(5.0)
            reader = protocol.FrameReader(conn.makefile("rb"))
            writer = protocol.FrameWriter(conn.makefile("wb"), lock=threading.Lock())
            hello = reader.read()
            if hello is None:
                return
            self.hello = hello
            ack: dict[str, Any] = {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "agent_pid": self.agent_pid,
            }
            if self.agent_version is not None:
                field = "version" if self.legacy_version else "agent_version"
                ack[field] = self.agent_version
            writer.write(ack)
            message = reader.read()
            while message is not None:
                if message.get("type") == protocol.OP and message.get("op") == "official_functions":
                    writer.write(
                        {
                            "type": protocol.RES_DATA,
                            "request_id": message.get("request_id"),
                            "status": "ok",
                            "value": [],
                        }
                    )
                    message = reader.read()
                    continue
                self.received.append(message)
                break
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()
            with contextlib.suppress(OSError):
                self.server.close()
            self.done.set()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.server.close()
        self.thread.join(timeout=1.0)
