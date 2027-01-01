from __future__ import annotations

import queue
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fakes.routed import RoutedReplies

from skill_connect import protocol
from skill_connect.client import Client
from skill_connect.client.instance import Instance
from skill_connect.errors import (
    ClientClosed,
    ConnectionClosed,
    InstanceAlreadyActive,
    InstanceGone,
    InstanceNotFound,
    SessionGone,
    SkillConnectError,
    SkillTimeout,
    TransportError,
)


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
        self.replies = RoutedReplies()
        self.started = threading.Event()
        self.release_exec = threading.Event()
        self.closed = threading.Event()

    def send(self, message: dict[str, Any]) -> None:
        if self.closed.is_set():
            raise ConnectionClosed("fake transport closed")
        self.sent.append(message)
        kind = message.get("type")
        if kind == protocol.HELLO:
            self.replies.deliver(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "session_id": self.session_id,
                }
            )
            return
        if kind == protocol.LIST:
            self.replies.deliver(
                {
                    "type": protocol.LIST_RESULT,
                    "request_id": message.get("request_id"),
                    "instances": self.sessions,
                }
            )
            return
        if kind == protocol.BUSY:
            self.replies.deliver(
                {
                    "type": protocol.BUSY,
                    "request_id": message.get("request_id"),
                    "state": "idle",
                }
            )
            return
        if kind == protocol.OP and message.get("op") == "official_functions":
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": [],
                }
            )
            return
        if kind != protocol.EXEC:
            return
        self.started.set()
        if self.block_exec:
            self.release_exec.wait(timeout=5.0)
        if self.closed.is_set():
            raise ConnectionClosed("fake transport closed")
        self.replies.deliver(
            {
                "type": protocol.RES_DATA,
                "request_id": message.get("request_id"),
                "value": self.value,
            }
        )

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self.replies.recv(timeout)

    def expect(self, key: str) -> queue.Queue[Any]:
        return self.replies.expect(key)

    def release(self, key: str) -> None:
        self.replies.release(key)

    def close(self) -> None:
        self.closed.set()
        self.release_exec.set()
        self.replies.close(None)


class SilentExecTransport(GateTransport):
    """EXEC 永不回包，用于验证无 deadline 等待可被 close 唤醒。"""

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXEC:
            self.sent.append(message)
            self.started.set()
            return
        super().send(message)


def _run(instance, code: str, results: list[Any], errors: list[BaseException]) -> None:
    try:
        results.append(instance.exec(code).value)
    except BaseException as exc:  # noqa: BLE001 - test threads must return real failures
        errors.append(exc)


def test_remote_client_reuses_one_transport() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)

    first = client.instance("AAAA0001", lazy_init=False)
    with pytest.raises(InstanceAlreadyActive):
        client.instance("BBBB0002")
    assert first._transport() is transport
    first.close()
    second = client.instance("BBBB0002", lazy_init=False)

    assert second._transport() is transport
    # 第二个实例先经过 sessions() 校验（此时仍未 close），随后才报 InstanceAlreadyActive。
    assert [item["type"] for item in transport.sent] == [
        protocol.HELLO,
        protocol.LIST,
        protocol.OP,
        protocol.LIST,
        protocol.DETACH,
        protocol.LIST,
        protocol.OP,
    ]


def test_instance_execution_timeout_defaults_to_none() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    try:
        instance = client.instance("AAAA0001", lazy_init=False)
        assert instance.timeout is None
        ops = [
            item
            for item in transport.sent
            if item["type"] == protocol.OP and item.get("op") == "official_functions"
        ]
        assert ops[-1]["timeout"] is None
        assert instance.exec("1").value == 1
        execs = [item for item in transport.sent if item["type"] == protocol.EXEC]
        assert execs[-1]["timeout"] is None
        assert client.instance("AAAA0001") is instance
    finally:
        client.close()


def test_instance_timeout_config_and_call_override() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    try:
        instance = client.instance("AAAA0001", lazy_init=False, timeout=2.5)
        assert instance.timeout == 2.5
        ops = [
            item
            for item in transport.sent
            if item["type"] == protocol.OP and item.get("op") == "official_functions"
        ]
        assert ops[-1]["timeout"] == 2.5
        instance.exec("1")
        execs = [item for item in transport.sent if item["type"] == protocol.EXEC]
        assert execs[-1]["timeout"] == 2.5

        instance.exec("1", timeout=0.5)
        execs = [item for item in transport.sent if item["type"] == protocol.EXEC]
        assert execs[-1]["timeout"] == 0.5

        assert client.instance("AAAA0001") is instance
        assert client.instance("AAAA0001", timeout=2.5) is instance
        with pytest.raises(SkillConnectError, match="timeout"):
            client.instance("AAAA0001", timeout=3.0)
    finally:
        client.close()


def test_instance_timeout_validation() -> None:
    client = Client._for_transport(GateTransport())
    try:
        with pytest.raises(TypeError):
            client.instance("AAAA0001", timeout=True)
        with pytest.raises(TypeError):
            client.instance("AAAA0001", timeout="1")  # type: ignore[arg-type]
        for value in (0.0, -1.0, float("inf"), float("nan")):
            with pytest.raises(ValueError):
                client.instance("AAAA0001", timeout=value)
    finally:
        client.close()


def test_close_wakes_unbounded_exec_waiter() -> None:
    transport = SilentExecTransport()
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001", lazy_init=False)
    results: list[Any] = []
    errors: list[BaseException] = []
    try:
        worker = threading.Thread(
            target=_run,
            args=(instance, "1", results, errors),
            daemon=True,
        )
        worker.start()
        assert transport.started.wait(2.0)
        instance.close()
        worker.join(2.0)
        assert not worker.is_alive()
        assert not results
        assert errors and isinstance(errors[0], SessionGone)
    finally:
        client.close()


def test_reuse_instance_does_not_block_on_cached_init_during_exec() -> None:
    transport = GateTransport(block_exec=True)
    client = Client._for_transport(transport)
    job = None
    try:
        instance = client.instance("AAAA0001")
        job = client.submit(instance.exec, "1")
        assert transport.started.wait(2.0)
        reused: list[Instance] = []
        worker = threading.Thread(
            target=lambda: reused.append(client.instance("AAAA0001")),
            daemon=True,
        )
        worker.start()
        worker.join(1.0)
        assert not worker.is_alive()
        assert reused == [instance]
        transport.release_exec.set()
        result = job.result(timeout=2.0)
        assert result.value == 1
    finally:
        if job is not None and job.status().state == "running":
            transport.release_exec.set()
            job.wait(2.0)
        client.close()


def test_job_fails_when_instance_closes() -> None:
    transport = SilentExecTransport()
    client = Client._for_transport(transport)
    try:
        instance = client.instance("AAAA0001")
        job = client.submit(instance.exec, "1")
        assert transport.started.wait(2.0)
        instance.close()
        assert job.wait(2.0) is True
        with pytest.raises(SessionGone):
            job.result()
        assert job.status().state == "failed"
    finally:
        client.close()


def test_check_connection_connects_and_reuses_transport() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    try:
        assert client.check_connection() is None
        assert [item["type"] for item in transport.sent] == [protocol.HELLO, protocol.LIST]
        assert client._session_id == "s_fake"

        assert client.check_connection() is None
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.LIST,
            protocol.LIST,
        ]

        instance = client.instance("AAAA0001")
        assert instance._transport() is transport
    finally:
        client.close()


class SilentListTransport(GateTransport):
    """握手正常但 LIST 永不返回，用于验证 check_connection 超时。"""

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.LIST:
            self.sent.append(message)
            return
        super().send(message)


def test_check_connection_timeout_keeps_existing_connection() -> None:
    transport = SilentListTransport()
    client = Client._for_transport(transport)
    try:
        with pytest.raises(TransportError, match="timed out"):
            client.check_connection(timeout=0.05)
        assert client._closed is False
        assert client._existing_connection() is transport
    finally:
        client.close()


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_check_connection_rejects_invalid_timeout(value: float) -> None:
    client = Client._for_transport(GateTransport())
    try:
        with pytest.raises(ValueError):
            client.check_connection(value)
    finally:
        client.close()


def test_check_connection_rejects_non_numeric_timeout() -> None:
    client = Client._for_transport(GateTransport())
    try:
        with pytest.raises(TypeError):
            client.check_connection(True)  # type: ignore[arg-type]
    finally:
        client.close()


def test_check_connection_local_runtime(tmp_path) -> None:
    missing = tmp_path / "missing"
    client = Client.local(runtime=missing)
    with pytest.raises(TransportError, match="runtime directory"):
        client.check_connection()
    client.close()

    client = Client.local(runtime=tmp_path)
    try:
        assert client.check_connection() is None
    finally:
        client.close()


def test_check_connection_closed_client_is_rejected() -> None:
    client = Client._for_transport(GateTransport())
    client.close()
    with pytest.raises(ClientClosed):
        client.check_connection()


class HandshakeFailTransport:
    def __init__(self) -> None:
        self.closed = threading.Event()
        self.close_calls = 0

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.HELLO:
            raise ConnectionClosed("handshake failed")

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return None

    def expect(self, key: str) -> queue.Queue[Any]:
        raise AssertionError("expect should not be called")

    def release(self, key: str) -> None:
        pass

    def close(self) -> None:
        self.close_calls += 1
        self.closed.set()


def test_check_connection_unconnected_failure_closes_transport() -> None:
    transport = HandshakeFailTransport()
    client = Client._for_transport(transport)
    try:
        with pytest.raises(ConnectionClosed, match="handshake failed"):
            client.check_connection()
        assert client._closed is False
        assert client._existing_connection() is None
        assert transport.closed.is_set()
        assert transport.close_calls == 1
    finally:
        client.close()
    assert transport.close_calls == 1


def test_close_without_connecting_does_not_send_hello() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    client.close()
    assert transport.sent == []
    assert transport.closed.is_set()


class BlockingHandshakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.started = threading.Event()
        self.release_handshake = threading.Event()
        self.closed = threading.Event()
        self.close_calls = 0

    def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        if message.get("type") == protocol.HELLO:
            self.started.set()

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        self.release_handshake.wait(timeout)
        if self.closed.is_set():
            return None
        return {
            "type": protocol.HELLO_ACK,
            "protocol": protocol.PROTOCOL_VERSION,
            "session_id": "s_race",
        }

    def expect(self, key: str) -> queue.Queue[Any]:
        return queue.Queue()

    def release(self, key: str) -> None:
        pass

    def close(self) -> None:
        self.close_calls += 1
        self.closed.set()
        self.release_handshake.set()


def test_close_during_first_connect_does_not_leak_transport() -> None:
    transport = BlockingHandshakeTransport()
    client = Client._for_transport(transport)
    errors: list[BaseException] = []

    def connect() -> None:
        try:
            client.check_connection(timeout=5.0)
        except BaseException as exc:  # noqa: BLE001 - 线程需要带回真实异常
            errors.append(exc)

    worker = threading.Thread(target=connect)
    worker.start()
    assert transport.started.wait(1.0)
    closer = threading.Thread(target=client.close)
    closer.start()
    deadline = time.monotonic() + 1.0
    while not client._closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert client._closed is True

    transport.release_handshake.set()
    worker.join(2.0)
    closer.join(2.0)

    assert not worker.is_alive()
    assert not closer.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], ClientClosed)
    assert transport.closed.is_set()
    assert transport.close_calls == 1
    assert client._injected is None
    assert client._ssh is None


def test_same_instance_requests_are_serialized() -> None:
    transport = GateTransport(block_exec=True, value=7)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001", lazy_init=False)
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
            protocol.OP,
            protocol.EXEC,
        ]
        transport.release_exec.set()
        first.join(2.0)
        second.join(2.0)
        assert errors == []
        assert results == [7, 7]
    finally:
        client.close()


def test_client_close_fails_in_flight_request() -> None:
    transport = GateTransport(block_exec=True, value=1)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001", lazy_init=False)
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
    instance = client.instance("AAAA0001", lazy_init=False)
    try:
        assert instance.exec("1").value == 3
        instance.close()
        assert not transport.closed.is_set()
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.LIST,
            protocol.OP,
            protocol.EXEC,
            protocol.DETACH,
        ]
    finally:
        client.close()
    assert transport.closed.is_set()


class InterleavedTransport(GateTransport):
    """EXEC 延迟回复、LIST 写完后故意停顿，制造旧实现抢走应答的窗口。"""

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXEC:
            self.sent.append(message)
            self.started.set()
            threading.Timer(
                0.3,
                lambda: self.replies.deliver(
                    {
                        "type": protocol.RES_DATA,
                        "request_id": message.get("request_id"),
                        "value": 7,
                    }
                ),
            ).start()
            return
        super().send(message)
        if message.get("type") == protocol.LIST:
            time.sleep(0.05)


def test_sessions_during_exec_keeps_both_replies() -> None:
    transport = InterleavedTransport(value=7)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    outcome: dict[str, Any] = {}

    def run_exec() -> None:
        try:
            outcome["value"] = instance.exec("1", timeout=5.0).value
        except BaseException as exc:  # noqa: BLE001 - 线程需要带回真实异常
            outcome["error"] = exc

    worker = threading.Thread(target=run_exec)
    worker.start()
    assert transport.started.wait(1.0)
    try:
        sessions = client.sessions
        assert [item.code for item in sessions] == ["AAAA0001", "BBBB0002"]
    finally:
        worker.join(5.0)
        client.close()
    assert outcome.get("value") == 7
    assert "error" not in outcome


class FailingDetach(GateTransport):
    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.DETACH:
            raise ConnectionClosed("detach failed")
        super().send(message)


def test_detach_failure_is_best_effort() -> None:
    transport = FailingDetach(value=3)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        instance.exec("1")
        instance.close()  # 不应抛异常
        assert client.active_instances == ()
    finally:
        client.close()


class SendFailTransport(GateTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.close_calls = 0
        self.fail_next_exec = True

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXEC and self.fail_next_exec:
            self.fail_next_exec = False
            raise ConnectionClosed("connection lost")
        super().send(message)

    def close(self) -> None:
        self.close_calls += 1
        super().close()


def test_client_close_after_transport_failure_still_closes_transport() -> None:
    transport = SendFailTransport(value=3)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    with pytest.raises(ConnectionClosed):
        instance.exec("1")
    client.close()
    assert transport.close_calls == 1
    assert transport.closed.is_set()


def test_missing_code_reports_not_found_before_single_instance_check() -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    try:
        client.instance("AAAA0001")
        with pytest.raises(InstanceNotFound):
            client.instance("NOSUCH01")
    finally:
        client.close()


class DeadTransport:
    """本地实例的 socket 已断开：send 静默成功，recv 立即 EOF。"""

    def __init__(self) -> None:
        self.closed = threading.Event()

    def send(self, message: dict[str, Any]) -> None:
        pass

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return None

    def expect(self, key: str) -> queue.Queue[Any]:
        target: queue.Queue[Any] = queue.Queue()
        target.put(None)
        return target

    def release(self, key: str) -> None:
        pass

    def close(self) -> None:
        self.closed.set()


def test_local_instance_death_does_not_close_client(tmp_path) -> None:
    client = Client.local(runtime=tmp_path)
    transport = DeadTransport()
    client._transport_for = lambda code: transport  # type: ignore[method-assign]
    instance = Instance(client, "AAAA0001")
    try:
        with pytest.raises(InstanceGone):
            instance.exec("1")
        assert client._closed is False
        assert instance._closed is True
        assert client.active_instances == ()
        assert transport.closed.is_set()
    finally:
        client.close()


class InstanceGoneTransport(GateTransport):
    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXEC:
            self.sent.append(message)
            self.replies.deliver(
                {
                    "type": protocol.ERROR,
                    "request_id": message.get("request_id"),
                    "status": protocol.STATUS_ERROR,
                    "error": {
                        "code": "INSTANCE_GONE",
                        "message": "instance is gone",
                        "repr": "instance is gone",
                    },
                }
            )
            return
        super().send(message)


def test_remote_instance_gone_releases_instance() -> None:
    transport = InstanceGoneTransport()
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        result = instance.exec("1")
        assert result.status == protocol.STATUS_ERROR
        assert result.error is not None and result.error.code == "INSTANCE_GONE"
        assert instance._closed is True
        assert client.active_instances == ()
        assert client._closed is False
    finally:
        client.close()


class ExitTransport(GateTransport):
    def __init__(self, *, exit_reply: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.exit_reply = exit_reply
        self.exit_requests = 0

    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXIT:
            self.sent.append(message)
            self.exit_requests += 1
            if self.exit_reply is not None:
                reply = dict(self.exit_reply)
                reply["request_id"] = message.get("request_id")
                self.replies.deliver(reply)
                return
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": protocol.STATUS_OK,
                    "value": True,
                }
            )
            return
        super().send(message)


class SilentExitTransport(ExitTransport):
    def send(self, message: dict[str, Any]) -> None:
        if message.get("type") == protocol.EXIT:
            self.sent.append(message)
            self.exit_requests += 1
            return
        super().send(message)


def test_remote_instance_exit_cleans_instance_but_keeps_client() -> None:
    transport = ExitTransport(value=3)
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001", lazy_init=False)
    try:
        assert instance.exec("1").value == 3
        assert instance.exit(timeout=1.0) is None
        assert instance._closed is True
        assert client.active_instances == ()
        assert client._closed is False
        assert not transport.closed.is_set()
        assert transport.exit_requests == 1

        assert instance.exit(timeout=1.0) is None
        assert transport.exit_requests == 1
        assert [item["type"] for item in transport.sent] == [
            protocol.HELLO,
            protocol.LIST,
            protocol.OP,
            protocol.EXEC,
            protocol.EXIT,
            protocol.DETACH,
        ]
        with pytest.raises(SessionGone):
            instance.exec("1")
    finally:
        client.close()


def test_remote_wait_ciw_gone_checks_zombie_state(monkeypatch) -> None:
    transport = GateTransport()
    client = Client._for_transport(transport)
    instance = Instance(client, "AAAA0001")
    calls: list[tuple[list[str], float]] = []

    def fake_run(args: list[str], *, timeout: float) -> SimpleNamespace:
        calls.append((args, timeout))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(client, "run", fake_run)
    try:
        instance._wait_ciw_gone(12345, time.monotonic() + 1.0, 1.0)
        assert len(calls) == 1
        argv, timeout = calls[0]
        assert argv[:2] == ["sh", "-c"]
        assert "/proc/$1/stat" in argv[2]
        assert "state=${rest%% *}" in argv[2]
        assert "Z|X|x" in argv[2]
        assert argv[-1] == "12345"
        assert timeout > 0
    finally:
        client.close()


def test_instance_exit_after_close_is_rejected() -> None:
    transport = ExitTransport()
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        instance.close()
        with pytest.raises(SessionGone, match="closed"):
            instance.exit(timeout=1.0)
        assert transport.exit_requests == 0
    finally:
        client.close()


def test_instance_exit_timeout_result_is_skill_timeout() -> None:
    transport = ExitTransport(
        exit_reply={
            "type": protocol.ERROR,
            "status": protocol.STATUS_TIMEOUT,
            "error": {"code": "timeout", "message": "instance did not exit within 0.2s"},
        }
    )
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        with pytest.raises(SkillTimeout, match="did not exit"):
            instance.exit(timeout=0.2)
        assert instance._closed is False
        assert client.active_instances == (instance,)
    finally:
        client.close()


def test_instance_exit_client_timeout_maps_to_skill_timeout(monkeypatch) -> None:
    monkeypatch.setattr("skill_connect.client.instance._EXIT_RESPONSE_GRACE", 0.05)
    transport = SilentExitTransport()
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        with pytest.raises(SkillTimeout, match="did not exit within"):
            instance.exit(timeout=0.05)
        assert instance._closed is False
        assert client.active_instances == (instance,)
        assert transport.exit_requests == 1
    finally:
        client.close()


def test_instance_exit_instance_gone_releases_instance() -> None:
    transport = ExitTransport(
        exit_reply={
            "type": protocol.ERROR,
            "status": protocol.STATUS_ERROR,
            "error": {"code": "INSTANCE_GONE", "message": "instance is gone"},
        }
    )
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    try:
        with pytest.raises(InstanceGone):
            instance.exit(timeout=1.0)
        assert instance._closed is True
        assert client.active_instances == ()
        assert client._closed is False
    finally:
        client.close()


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_instance_exit_rejects_invalid_timeout(value: float) -> None:
    client = Client._for_transport(GateTransport())
    instance = client.instance("AAAA0001")
    try:
        with pytest.raises(ValueError):
            instance.exit(value)
    finally:
        client.close()


def test_instance_exit_rejects_boolean_timeout() -> None:
    client = Client._for_transport(GateTransport())
    instance = client.instance("AAAA0001")
    try:
        with pytest.raises(TypeError):
            instance.exit(True)  # type: ignore[arg-type]
    finally:
        client.close()
