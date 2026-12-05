import queue
import threading
import time
from typing import Any

from skill_connect import protocol
from skill_connect.client import Client
from skill_connect.errors import ConnectionClosed, SessionGone


class GateTransport:
    """可控的假 transport：握手自动回 ACK，EXEC 可通过 gate 卡住。"""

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
        self.sessions = sessions or []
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


def _isolated_client(transports: dict[str, GateTransport]) -> tuple[Client, GateTransport]:
    control = GateTransport(session_id="s_control")
    client = Client._for_transport(control, instance_concurrency=True)
    client._make_data_transport = lambda code: transports[code]  # type: ignore[method-assign]
    return client, control


def _run(instance, code: str, results: list[Any], errors: list[BaseException]) -> None:
    try:
        results.append(instance.exec(code).value)
    except BaseException as exc:  # noqa: BLE001 - 测试线程需要带回真实异常
        errors.append(exc)


def test_isolated_instances_use_separate_transports_and_parallel() -> None:
    transports = {
        "AAAA0001": GateTransport(session_id="s_a", block_exec=True, value=11),
        "BBBB0002": GateTransport(session_id="s_b", block_exec=True, value=22),
    }
    client, control = _isolated_client(transports)
    a = client.instance("AAAA-0001")
    b = client.instance("BBBB-0002")
    results: list[Any] = []
    errors: list[BaseException] = []
    first = threading.Thread(target=_run, args=(a, "1", results, errors))
    second = threading.Thread(target=_run, args=(b, "2", results, errors))
    try:
        first.start()
        second.start()
        assert transports["AAAA0001"].started.wait(1.0)
        assert transports["BBBB0002"].started.wait(1.0)
        assert results == []
        assert [item["type"] for item in transports["AAAA0001"].sent] == [
            protocol.HELLO,
            protocol.EXEC,
        ]
        assert [item["type"] for item in transports["BBBB0002"].sent] == [
            protocol.HELLO,
            protocol.EXEC,
        ]
        transports["AAAA0001"].release.set()
        transports["BBBB0002"].release.set()
        first.join(2.0)
        second.join(2.0)
        assert errors == []
        assert sorted(results) == [11, 22]
        assert a.session_id == "s_a"
        assert b.session_id == "s_b"
        assert control.sent == []
    finally:
        client.close()


def test_same_instance_requests_are_serialized() -> None:
    transport = GateTransport(session_id="s_a", block_exec=True, value=7)
    client, _ = _isolated_client({"AAAA0001": transport})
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
        # 第二个请求必须等第一个请求释放在途锁，不能提前写进同一条连接。
        assert [item["type"] for item in transport.sent] == [protocol.HELLO, protocol.EXEC]
        transport.release.set()
        first.join(2.0)
        second.join(2.0)
        assert errors == []
        assert results == [7, 7]
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.EXEC,
            protocol.EXEC,
        ]
    finally:
        client.close()


def test_client_close_fails_in_flight_request_with_session_gone() -> None:
    transport = GateTransport(session_id="s_a", block_exec=True, value=1)
    client, _ = _isolated_client({"AAAA0001": transport})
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


def test_default_mode_client_close_fails_in_flight_request() -> None:
    transport = GateTransport(session_id="s_shared", block_exec=True, value=1)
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


def test_instance_close_only_closes_its_own_transport() -> None:
    transports = {
        "AAAA0001": GateTransport(session_id="s_a", block_exec=True, value=11),
        "BBBB0002": GateTransport(session_id="s_b", block_exec=True, value=22),
    }
    client, _ = _isolated_client(transports)
    a = client.instance("AAAA0001")
    b = client.instance("BBBB0002")
    results: list[Any] = []
    errors: list[BaseException] = []
    first = threading.Thread(target=_run, args=(a, "1", results, errors))
    second = threading.Thread(target=_run, args=(b, "2", results, errors))
    try:
        first.start()
        second.start()
        assert transports["AAAA0001"].started.wait(1.0)
        assert transports["BBBB0002"].started.wait(1.0)
        a.close()
        transports["BBBB0002"].release.set()
        first.join(2.0)
        second.join(2.0)
        assert len(errors) == 1
        assert isinstance(errors[0], SessionGone)
        assert results == [22]
        assert transports["AAAA0001"].closed.is_set()
        assert not transports["BBBB0002"].closed.is_set()
    finally:
        client.close()


def test_release_queues_are_instance_scoped() -> None:
    transports = {
        "AAAA0001": GateTransport(session_id="s_a", value=11),
        "BBBB0002": GateTransport(session_id="s_b", value=22),
    }
    client, _ = _isolated_client(transports)
    a = client.instance("AAAA0001")
    b = client.instance("BBBB0002")
    try:
        a._transport()
        b._transport()
        a._release("r_a", flush=True)
        b._release("r_b", flush=True)
        assert transports["AAAA0001"].sent[-1] == {
            "type": protocol.RELEASE_BATCH,
            "instance": "AAAA-0001",
            "ref_ids": ["r_a"],
        }
        assert transports["BBBB0002"].sent[-1] == {
            "type": protocol.RELEASE_BATCH,
            "instance": "BBBB-0002",
            "ref_ids": ["r_b"],
        }
    finally:
        client.close()


def test_control_connection_is_separate_from_data_connections() -> None:
    control = GateTransport(
        session_id="s_control",
        sessions=[{"instance_id": "AAAA0001", "label": "main#1"}],
    )
    data = GateTransport(session_id="s_data", value=5)
    client = Client._for_transport(control, instance_concurrency=True)
    client._make_data_transport = lambda code: data  # type: ignore[method-assign]
    try:
        sessions = client.sessions()
        assert [item.code for item in sessions] == ["AAAA0001"]
        assert [item["type"] for item in control.sent] == [protocol.HELLO, protocol.LIST]
        assert data.sent == []

        instance = sessions[0].instance()
        assert instance.exec("1").value == 5
        assert [item["type"] for item in control.sent] == [protocol.HELLO, protocol.LIST]
        assert [item["type"] for item in data.sent] == [protocol.HELLO, protocol.EXEC]
    finally:
        client.close()


def test_remote_mode_uses_control_plus_one_transport_per_instance() -> None:
    control = GateTransport(
        session_id="s_control",
        sessions=[
            {"instance_id": "AAAA0001", "label": "main#1"},
            {"instance_id": "BBBB0002", "label": "main#2"},
        ],
    )
    data_a = GateTransport(session_id="s_a", value=11)
    data_b = GateTransport(session_id="s_b", value=22)
    transports = iter([control, data_a, data_b])
    client = Client.by_hostname("example.invalid", instance_concurrency=True)
    client._make_remote_transport = lambda: next(transports)  # type: ignore[method-assign]
    try:
        sessions = client.sessions()
        assert [item.code for item in sessions] == ["AAAA0001", "BBBB0002"]
        a = sessions[0].instance()
        b = sessions[1].instance()
        assert a.exec("1").value == 11
        assert b.exec("2").value == 22
        assert [item["type"] for item in control.sent] == [protocol.HELLO, protocol.LIST]
        assert [item["type"] for item in data_a.sent] == [protocol.HELLO, protocol.EXEC]
        assert [item["type"] for item in data_b.sent] == [protocol.HELLO, protocol.EXEC]
        assert a.session_id == "s_a"
        assert b.session_id == "s_b"
    finally:
        client.close()
    assert control.closed.is_set()
    assert data_a.closed.is_set()
    assert data_b.closed.is_set()


def test_default_mode_shares_transport_and_instance_close_is_non_destructive() -> None:
    transport = GateTransport(session_id="s_shared", value=3)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        assert instance.exec("1").value == 3
        instance.close()
        assert not transport.closed.is_set()
        assert [item["type"] for item in transport.sent] == [protocol.HELLO, protocol.EXEC]
    finally:
        client.close()
    assert transport.closed.is_set()
