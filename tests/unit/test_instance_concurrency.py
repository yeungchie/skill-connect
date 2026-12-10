import queue
import threading
import time
from typing import Any

import pytest

from skill_connect import protocol
from skill_connect.client import Client
from skill_connect.errors import ConnectionClosed, InstanceAlreadyActive, SessionGone


class GateTransport:
    """Controllable fake transport: handshake auto-ACK, EXEC can block on a gate."""

    def __init__(
        self,
        *,
        session_id: str = "s_fake",
        block_exec: bool = False,
        value: int = 1,
        sessions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.session_id = session_id
        self.block_exec = block_exec
        self.value = value
        self.sessions = sessions or [
            {"instance_id": "AAAA0001", "label": "main#1"},
            {"instance_id": "BBBB0002", "label": "main#2"},
        ]
        self.sent: list[dict[str, Any]] = []
        self.inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()

    def send(self, message: dict[str, Any]) -> None:
        if self.closed.is_set():
            raise ConnectionClosed("fake transport closed")
        self.sent.append(message)
        kind = message.get("type")
        if kind == protocol.HELLO:
            self.inbox.put(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "session_id": self.session_id,
                }
            )
            return
        if kind == protocol.LIST:
            self.inbox.put(
                {
                    "type": protocol.LIST_RESULT,
                    "request_id": message.get("request_id"),
                    "instances": self.sessions,
                }
            )
            return
        if kind == protocol.BUSY:
            self.inbox.put(
                {
                    "type": protocol.BUSY,
                    "request_id": message.get("request_id"),
                    "state": "idle",
                }
            )
            return
        if kind != protocol.EXEC:
            return
        self.started.set()
        if self.block_exec:
            self.release.wait(timeout=5.0)
        if self.closed.is_set():
            raise ConnectionClosed("fake transport closed")
        self.inbox.put(
            {
                "type": protocol.RES_DATA,
                "request_id": message.get("request_id"),
                "value": self.value,
            }
        )

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            return self.inbox.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self.closed.set()
        self.release.set()
        self.inbox.put(None)


def _run(instance, code: str, results: list[Any], errors: list[BaseException]) -> None:
    try:
        results.append(instance.exec(code).value)
    except BaseException as exc:  # noqa: BLE001 - test threads must return real failures
        errors.append(exc)


def test_remote_client_reuses_one_transport() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)

    first = client.instance("AAAA0001")
    with pytest.raises(InstanceAlreadyActive):
        client.instance("BBBB0002")
    assert first._transport() is transport
    first.close()
    second = client.instance("BBBB0002")

    assert second._transport() is transport
    assert [item["type"] for item in transport.sent] == [
        protocol.HELLO,
        protocol.LIST,
        protocol.DETACH,
        protocol.LIST,
    ]


def test_same_instance_requests_are_serialized() -> None:
    transport = GateTransport(block_exec=True, value=7)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    results: list[Any] = []
    errors: list[BaseException] = []
    first = threading.Thread(target=_run, args=(instance, "1", results, errors))
    second = threading.Thread(target=_run, args=(instance, "2", results, errors))
    try:
        first.start()
        assert transport.started.wait(1.0)
        second.start()
        time.sleep(0.1)
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.LIST,
            protocol.EXEC,
        ]
        transport.release.set()
        first.join(2.0)
        second.join(2.0)
        assert errors == []
        assert results == [7, 7]
    finally:
        client.close()


def test_client_close_fails_in_flight_request() -> None:
    transport = GateTransport(block_exec=True, value=1)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    errors: list[BaseException] = []
    thread = threading.Thread(target=_run, args=(instance, "1", [], errors))
    try:
        thread.start()
        assert transport.started.wait(1.0)
        client.close()
        thread.join(2.0)
        assert len(errors) == 1
        assert isinstance(errors[0], SessionGone)
    finally:
        client.close()


def test_instance_close_keeps_remote_transport_open() -> None:
    transport = GateTransport(value=3)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        assert instance.exec("1").value == 3
        instance.close()
        assert not transport.closed.is_set()
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.LIST,
            protocol.EXEC,
            protocol.DETACH,
        ]
    finally:
        client.close()
    assert transport.closed.is_set()
