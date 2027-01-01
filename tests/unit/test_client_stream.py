from __future__ import annotations

import json
import queue
import warnings
from typing import Any

import pytest

from skill_connect import __version__, protocol
from skill_connect._internal import jsoncodec
from skill_connect.client import Client
from skill_connect.client.instance import Instance
from skill_connect.client.local import LocalClient
from skill_connect.client.remote import RemoteClient
from skill_connect.client.result import SessionInfo
from skill_connect.errors import (
    ArgTooLarge,
    ClientClosed,
    InstanceGone,
    ProtocolError,
    SessionGone,
    SkillConnectError,
    exception_for,
)
from skill_connect.values import BoundSymbol, RemoteRef, SkillTable, Symbol


class ScriptedTransport:
    def __init__(
        self,
        messages: list[dict[str, Any]],
        *,
        instances: list[dict[str, Any]] | None = None,
    ) -> None:
        self.messages = list(messages)
        self.instances = (
            [{"instance_id": "ABCD2345", "label": "main#1"}] if instances is None else instances
        )
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> None:
        # LIST 与首次 official_functions 拉取由 Client.instance 自动发送，不占用脚本响应序号。
        auto_types = {protocol.LIST}
        index = len(
            [
                item
                for item in self.sent
                if item.get("type") not in auto_types
                and not (item.get("type") == protocol.OP and item.get("op") == "official_functions")
            ]
        )
        self.sent.append(message)
        if message.get("type") == protocol.LIST:
            self.messages.insert(
                0,
                {
                    "type": protocol.LIST_RESULT,
                    "request_id": message.get("request_id"),
                    "instances": self.instances,
                },
            )
            return
        if message.get("type") == protocol.OP and message.get("op") == "official_functions":
            self.messages.insert(
                0,
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": [],
                },
            )
            return
        for queued in self.messages:
            if queued.get("_req") == index:
                queued.pop("_req")
                queued["request_id"] = message["request_id"]

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self.messages.pop(0) if self.messages else None

    def expect(self, key: str) -> Any:
        # 这些用例串行执行：所有请求共用一个取帧通道即可。
        return _RecvQueue(self)

    def release(self, key: str) -> None:
        pass

    def close(self) -> None:
        pass


class _RecvQueue:
    """把假 transport 的串行 recv() 适配成请求队列接口。"""

    def __init__(self, transport: ScriptedTransport) -> None:
        self.transport = transport

    def get(self, timeout: float | None = None) -> Any:
        item = self.transport.recv(timeout)
        if item is None:
            raise queue.Empty
        return item


def _hello() -> dict[str, Any]:
    return {
        "type": protocol.HELLO_ACK,
        "protocol": protocol.PROTOCOL_VERSION,
        "session_id": "s_test",
    }


def test_client_requires_exactly_one_target_kind() -> None:
    with pytest.raises(TypeError):
        Client()
    with pytest.raises(TypeError):
        Client(host="eda-01")
    with pytest.raises(TypeError):
        Client.host("")


def test_client_host_stores_destination() -> None:
    client = Client.host("192.0.2.10")

    assert client.destination == "192.0.2.10"
    assert client.is_local is False


def test_client_factories_return_concrete_classes() -> None:
    assert isinstance(Client.local(), LocalClient)
    assert isinstance(Client.host("eda-01"), RemoteClient)
    assert isinstance(Client.host("192.0.2.10"), RemoteClient)
    assert LocalClient.allow_multiple_instances is True
    assert RemoteClient.allow_multiple_instances is False


def test_local_client_current_reads_runpython_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("SKILL_CONNECT_CURRENT_CODE", raising=False)
    monkeypatch.delenv("SKILL_CONNECT_CURRENT_LABEL", raising=False)

    with Client.local(runtime=tmp_path) as client:
        with pytest.raises(SkillConnectError, match=r"current\(\)"):
            client.current()

        calls: list[tuple[str | None, str | None, bool, float | None]] = []

        def fake_instance(
            code: str | None = None,
            *,
            label: str | None = None,
            lazy_init: bool = True,
            timeout: float | None = None,
        ):
            calls.append((code, label, lazy_init, timeout))
            return ("instance", code or label)

        monkeypatch.setattr(client, "instance", fake_instance)
        monkeypatch.setenv("SKILL_CONNECT_CURRENT_CODE", "ab-cd 1234")
        monkeypatch.setenv("SKILL_CONNECT_CURRENT_LABEL", "main#1")
        assert client.current(lazy_init=True, timeout=2.5) == ("instance", "ab-cd 1234")
        assert calls == [("ab-cd 1234", None, True, 2.5)]

        monkeypatch.delenv("SKILL_CONNECT_CURRENT_CODE")
        assert client.current() == ("instance", "main#1")
        assert calls[-1] == (None, "main#1", True, None)
        assert client.current(lazy_init=False) == ("instance", "main#1")
        assert calls[-1] == (None, "main#1", False, None)


def test_active_instances_is_a_live_registry_snapshot(tmp_path) -> None:
    client = Client.local(runtime=tmp_path)
    assert client.active_instances == ()

    first = Instance(client, "AAAA0001")
    second = Instance(client, "BBBB0002")
    assert client.active_instances == (first, second)

    first.close()
    assert client.active_instances == (second,)

    client.close()
    assert client.active_instances == ()


def test_instance_binds_by_label_and_session_requeries_sessions() -> None:
    client, transport = _client()
    instance = client.instance(label="main#1")
    assert instance.code == "ABCD2345"

    session = client.sessions[0]
    assert session.instance() is instance

    assert [item["type"] for item in transport.sent] == [
        protocol.HELLO,
        protocol.LIST,
        protocol.LIST,
        protocol.LIST,
    ]


def test_closed_client_rejects_discovery_and_binding() -> None:
    client, _ = _client()
    client.close()

    assert client.active_instances == ()
    with pytest.raises(ClientClosed):
        _ = client.sessions
    with pytest.raises(ClientClosed):
        client.instance("ABCD2345")


def test_session_instance_delegates_to_client() -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, bool, float | None]] = []

        def instance(
            self,
            code: str,
            *,
            lazy_init: bool = True,
            timeout: float | None = None,
        ) -> tuple[str, str, bool, float | None]:
            self.calls.append((code, lazy_init, timeout))
            return ("instance", code, lazy_init, timeout)

    fake = FakeClient()
    session = SessionInfo(code="ABCD-2345", label="main#1", _client=fake)

    assert session.instance() == ("instance", "ABCD-2345", True, None)
    assert session.instance(lazy_init=True) == ("instance", "ABCD-2345", True, None)
    assert session.instance(timeout=2.5) == ("instance", "ABCD-2345", True, 2.5)
    assert session.instance(lazy_init=False) == ("instance", "ABCD-2345", False, None)
    assert fake.calls == [
        ("ABCD-2345", True, None),
        ("ABCD-2345", True, None),
        ("ABCD-2345", True, 2.5),
        ("ABCD-2345", False, None),
    ]
    assert session == SessionInfo(code="ABCD-2345", label="main#1")

    with pytest.raises(TypeError):
        SessionInfo(code="ABCD-2345").instance()


def test_session_x11_delegates_to_client() -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.codes: list[str] = []

        def x11(self, code: str) -> tuple[str, str]:
            self.codes.append(code)
            return ("x11", code)

    fake = FakeClient()
    session = SessionInfo(code="ABCD-2345", label="main#1", _client=fake)

    assert session.x11() == ("x11", "ABCD-2345")
    assert fake.codes == ["ABCD-2345"]

    with pytest.raises(TypeError):
        SessionInfo(code="ABCD-2345").x11()


def test_client_context_manager_closes() -> None:
    with Client.local() as client:
        assert client._closed is False
    assert client._closed is True


def test_instance_close_is_reserved_hook() -> None:
    # 目前 Instance 不持有连接/引用，close() 是留给 Instance 级并发的释放钩子。
    client, _ = _client()
    try:
        inst = client.instance("ABCD-2345")
        inst.close()
        assert client._closed is False
    finally:
        client.close()


def test_instance_context_manager_closes_instance() -> None:
    client, _ = _client()
    try:
        with client.instance("ABCD-2345") as inst:
            assert inst.code == "ABCD2345"
        # Instance.close() 目前是 no-op，不应关闭 Client。
        assert client._closed is False
    finally:
        client.close()
    assert Client.local().is_local is True


def test_client_host_passes_options() -> None:
    client = Client.host("eda-01", user="virtuoso-user", inline=8192, chunk=32768)

    assert client.destination == "eda-01"
    assert client.user == "virtuoso-user"
    assert client.inline == 8192
    assert client.chunk == 32768
    assert client.is_local is False


def test_instance_gone_is_a_session_gone_subtype() -> None:
    error = exception_for("INSTANCE_GONE", "instance exited")
    assert isinstance(error, InstanceGone)
    assert isinstance(error, SessionGone)


def test_wait_for_raises_on_instance_gone_error() -> None:
    client, _ = _client(
        {
            "type": protocol.ERROR,
            "_req": 0,
            "status": "error",
            "error": {
                "code": "INSTANCE_GONE",
                "message": "instance exited",
            },
        }
    )
    client._injected_ready = True

    with pytest.raises(InstanceGone):
        client.instance("ABCD2345").busy(timeout=0.2)


def test_exec_returns_instance_gone_result_without_raising() -> None:
    client, _ = _client(
        {
            "type": protocol.ERROR,
            "_req": 0,
            "status": "error",
            "executed": True,
            "error": {
                "code": "INSTANCE_GONE",
                "message": "instance exited before replying",
            },
        }
    )
    client._injected_ready = True

    result = client.instance("ABCD2345").exec("exit")
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INSTANCE_GONE"
    assert result.executed is True
    with pytest.raises(InstanceGone):
        result.raise_for_status()


def test_handshake_records_component_versions() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "bridge_version": __version__,
                "runtime": "/tmp/skill-connect-runtime",
            }
        ]
    )
    client = Client._for_transport(transport, chunk=32768)
    assert client.client_version == __version__
    assert client.bridge_version is None
    client._handshake(transport)
    assert client.bridge_version == __version__
    assert client._server_runtime == "/tmp/skill-connect-runtime"
    assert transport.sent[0]["inline"] == protocol.DEFAULT_INLINE_BUDGET
    assert transport.sent[0]["chunk"] == 32768


def test_handshake_accepts_legacy_server_version() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "server_version": __version__,
            }
        ]
    )
    client = Client._for_transport(transport)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client._handshake(transport)
    assert caught == []
    assert client.bridge_version == __version__


def test_sessions_warn_once_on_bridge_version_skew() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "bridge_version": "0.0.9",
            }
        ]
    )
    client = Client._for_transport(transport)
    with pytest.warns(RuntimeWarning, match="version skew") as recorded:
        sessions = client.sessions
    assert sessions[0].code == "ABCD2345"
    message = str(recorded[0].message)
    assert f"client={__version__}" in message
    assert "bridge=0.0.9" in message
    assert "agent=unknown" in message
    assert "differs from client: bridge" in message

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _ = client.sessions
    assert caught == []


def test_sessions_warn_once_when_bridge_and_agent_both_skew() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "bridge_version": "0.0.9",
            }
        ],
        instances=[
            {
                "instance_id": "ABCD2345",
                "label": "main#1",
                "agent_version": "0.0.8",
            }
        ],
    )
    client = Client._for_transport(transport)
    with pytest.warns(RuntimeWarning, match="version skew") as recorded:
        sessions = client.sessions
    assert len(recorded) == 1
    assert sessions[0].agent_version == "0.0.8"
    message = str(recorded[0].message)
    assert f"client={__version__}" in message
    assert "bridge=0.0.9" in message
    assert "agent=0.0.8" in message
    assert "instance=ABCD-2345" in message
    assert "differs from client: bridge, agent" in message


def test_check_connection_warns_on_bridge_skew_without_instances() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "bridge_version": "0.0.9",
            }
        ],
        instances=[],
    )
    client = Client._for_transport(transport)
    with pytest.warns(RuntimeWarning, match="version skew") as recorded:
        assert client.check_connection() is None
    message = str(recorded[0].message)
    assert f"client={__version__}" in message
    assert "bridge=0.0.9" in message
    assert "agent=unknown" in message


def test_sessions_warn_with_bridge_and_agent_versions() -> None:
    transport = ScriptedTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "bridge_version": __version__,
            }
        ],
        instances=[
            {
                "instance_id": "ABCD2345",
                "label": "main#1",
                "agent_version": "0.0.8",
            }
        ],
    )
    client = Client._for_transport(transport)
    with pytest.warns(RuntimeWarning, match="version skew") as recorded:
        sessions = client.sessions
    assert sessions[0].agent_version == "0.0.8"
    message = str(recorded[0].message)
    assert f"client={__version__}" in message
    assert f"bridge={__version__}" in message
    assert "agent=0.0.8" in message
    assert "instance=ABCD-2345" in message
    assert "differs from client: agent" in message

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _ = client.sessions
    assert caught == []


def test_local_handshake_reads_agent_version_and_warns(monkeypatch, tmp_path) -> None:
    from skill_connect.client import core as client_module

    class FakeLocalTransport(ScriptedTransport):
        code = "ABCD2345"

    transport = FakeLocalTransport(
        [
            {
                "type": protocol.HELLO_ACK,
                "protocol": protocol.PROTOCOL_VERSION,
                "session_id": "s_test",
                "version": "0.0.9",
            }
        ]
    )
    monkeypatch.setattr(
        client_module,
        "LocalTransport",
        lambda code, *, runtime=None: transport,
    )
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.warns(RuntimeWarning, match="version skew") as recorded:
            assert client._transport_for("ABCD2345") is transport
        assert client.bridge_version is None
        assert client._agent_versions["ABCD2345"] == "0.0.9"
        message = str(recorded[0].message)
        assert f"client={__version__}" in message
        assert "bridge=n/a" in message
        assert "agent=0.0.9" in message
        assert "instance=ABCD-2345" in message
    finally:
        client.close()


def _client(*messages: dict[str, Any]) -> tuple[Client, ScriptedTransport]:
    transport = ScriptedTransport([_hello(), *messages])
    return Client._for_transport(transport), transport


def test_exec_assembles_list_chunks() -> None:
    client, _ = _client(
        {
            "type": protocol.RES_BEGIN,
            "_req": 0,
            "kind": "list",
            "total": 3,
        },
        {
            "type": protocol.RES_CHUNK,
            "_req": 0,
            "seq": 0,
            "data": {"items": [1, 2]},
        },
        {
            "type": protocol.RES_CHUNK,
            "_req": 0,
            "seq": 1,
            "data": {"items": [{"$t": "sym", "v": "x"}]},
        },
        {
            "type": protocol.RES_END,
            "_req": 0,
            "status": "ok",
            "chunks": 2,
            "duration_ms": 5,
        },
    )
    client._injected_ready = True
    result = client.instance("ABCD2345").exec("x")
    assert result.ok
    assert result.value == [1, 2, Symbol("x")]
    assert isinstance(result.value[2], BoundSymbol)


def test_result_carries_server_timings() -> None:
    client, _ = _client(
        {
            "type": protocol.RES_DATA,
            "_req": 0,
            "status": "ok",
            "value": 1,
            "queue_ms": 2,
            "exec_ms": 3,
            "transfer_ms": 4,
            "duration_ms": 9,
        },
        {
            "type": protocol.RES_END,
            "_req": 1,
            "status": "ok",
            "queue_ms": 5,
            "exec_ms": 6,
            "transfer_ms": 7,
            "duration_ms": 18,
        },
    )
    client._injected_ready = True
    inst = client.instance("ABCD2345")

    inline = inst.exec("a")
    assert (inline.queue_ms, inline.exec_ms, inline.transfer_ms) == (2, 3, 4)
    assert inline.duration_ms == 9

    chunked = inst.exec("b")
    assert (chunked.queue_ms, chunked.exec_ms, chunked.transfer_ms) == (5, 6, 7)
    assert chunked.duration_ms == 18


def test_string_chunks_and_table_chunks() -> None:
    client, transport = _client(
        {
            "type": protocol.RES_BEGIN,
            "_req": 0,
            "kind": "string",
            "total": 6,
        },
        {
            "type": protocol.RES_CHUNK,
            "_req": 0,
            "seq": 0,
            "data": {"text": "abc"},
        },
        {
            "type": protocol.RES_CHUNK,
            "_req": 0,
            "seq": 1,
            "data": {"text": "def"},
        },
        {"type": protocol.RES_END, "_req": 0, "status": "ok"},
    )
    client._injected_ready = True
    assert client.instance("ABCD2345").exec("x").value == "abcdef"

    transport.messages.extend(
        [
            {
                "type": protocol.RES_BEGIN,
                "_req": 1,
                "kind": "table",
                "total": 2,
            },
            {
                "type": protocol.RES_CHUNK,
                "_req": 1,
                "seq": 0,
                "data": {"entries": [["a", 1]]},
            },
            {
                "type": protocol.RES_CHUNK,
                "_req": 1,
                "seq": 1,
                "data": {"entries": [["b", 2]]},
            },
            {"type": protocol.RES_END, "_req": 1, "status": "ok"},
        ]
    )
    table = client.instance("ABCD2345").exec("x").value
    assert isinstance(table, SkillTable)
    assert table["a"] == 1
    assert table["b"] == 2


def test_xfer_placeholder_is_fetched_recursively() -> None:
    client, transport = _client(
        {
            "type": protocol.RES_DATA,
            "_req": 0,
            "status": "ok",
            "value": [1, {"$xfer": "t_1", "kind": "list", "total": 2}],
        },
        {
            "type": protocol.RES_BEGIN,
            "_req": 1,
            "kind": "list",
            "total": 2,
        },
        {
            "type": protocol.RES_CHUNK,
            "_req": 1,
            "seq": 0,
            "data": {"items": [2, 3]},
        },
        {"type": protocol.RES_END, "_req": 1, "status": "ok"},
    )
    client._injected_ready = True
    value = client.instance("ABCD2345").exec("x").value
    assert value == [1, [2, 3]]
    assert transport.sent[-1]["type"] == protocol.XFER_GET
    assert transport.sent[-1]["xfer_id"] == "t_1"


def test_ref_binding_and_remote_get() -> None:
    client, transport = _client(
        {
            "type": protocol.RES_DATA,
            "_req": 0,
            "status": "ok",
            "value": {"$ref": "r_1", "kind": "db", "type": "dbObject"},
        },
        {
            "type": protocol.RES_DATA,
            "_req": 1,
            "status": "ok",
            "value": "metal1",
        },
    )
    client._injected_ready = True
    value = client.instance("ABCD2345").exec("x").value
    assert isinstance(value, RemoteRef)
    assert value.__skill__.get("layerName") == "metal1"
    assert transport.sent[-1]["op"] == "attr_get"
    assert transport.sent[-1]["ref"] == "r_1"


def test_old_server_unsupported_op_reports_op_name() -> None:
    client, _ = _client(
        {
            "type": protocol.ERROR,
            "_req": 0,
            "status": "error",
            "error": {"code": "PROTOCOL_ERROR", "message": "unsupported OP"},
        }
    )
    client._injected_ready = True
    instance = client.instance("ABCD2345")

    with pytest.raises(ProtocolError) as excinfo:
        _ = instance.namespace().variable.x

    message = str(excinfo.value)
    assert "'get_var'" in message
    assert "skill-connect-server install" in message


def test_arg_chunks_roundtrip_large_values() -> None:
    from skill_connect.client.instance import _arg_chunks

    items = list(range(5000))
    chunks = list(_arg_chunks("list", items, protocol.DEFAULT_CHUNK_SIZE))
    assert [item for chunk in chunks for item in chunk["items"]] == items

    text = "x" * 200000
    pieces = list(_arg_chunks("string", text, protocol.DEFAULT_CHUNK_SIZE))
    assert "".join(piece["text"] for piece in pieces) == text

    entries = [[index, index] for index in range(3000)]
    pieces = list(_arg_chunks("table", {"$t": "table", "v": entries}, protocol.DEFAULT_CHUNK_SIZE))
    assert [entry for piece in pieces for entry in piece["entries"]] == entries


def test_arg_chunk_payloads_are_small() -> None:
    from skill_connect.client.instance import _arg_chunks

    limit = protocol.DEFAULT_CHUNK_SIZE - 1024
    for chunk in _arg_chunks("list", list(range(20000)), protocol.DEFAULT_CHUNK_SIZE):
        assert len(json.dumps(chunk, separators=(",", ":"))) <= limit


def test_arg_chunks_respect_custom_chunk_size() -> None:
    from skill_connect.client.instance import _arg_chunks

    chunk_size = 16 * 1024
    limit = chunk_size - 1024
    chunks = list(_arg_chunks("list", list(range(20000)), chunk_size))

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(json.dumps(chunk, separators=(",", ":"))) <= limit


def test_wire_size_matches_utf8_encoded_json() -> None:
    values = [
        "中文",
        "🙂",
        "bad\udcffname",
        ["中", "🙂", "bad\udcffname"],
        {"$t": "table", "v": [["键", "值"]]},
    ]
    for value in values:
        expected = len(
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8", "backslashreplace"
            )
        )
        assert Instance._wire_size(value) == expected
        assert protocol.json_size({"v": value}) == len(protocol.dumps({"v": value}))
    assert Instance._wire_size("中") == 5
    assert Instance._wire_size("🙂") == 6
    assert Instance._wire_size("\udcff") == 8


class _BudgetClient:
    inline = 4096
    chunk = 8192
    is_local = True
    closed = False

    def _register_instance(self, instance: Instance) -> None:
        self.instance = instance


@pytest.mark.parametrize(
    "value",
    [
        "中" * 1500,
        "🙂" * 1100,
        "\udcff" * 800,
    ],
)
def test_inline_upload_uses_utf8_byte_budget(value: str) -> None:
    client = _BudgetClient()
    instance = Instance(client, "ABCD2345")
    uploaded: list[object] = []
    instance._upload_arg = lambda wire: (uploaded.append(wire), {"$arg": "a_test"})[1]

    assert len(value) < client.inline
    assert Instance._wire_size(value) > client.inline
    assert instance._maybe_upload(value) == {"$arg": "a_test"}
    assert uploaded == [value]


def test_arg_chunks_count_utf8_bytes_for_unicode_and_surrogates() -> None:
    from skill_connect.client.instance import _arg_chunks

    chunk_size = 8 * 1024
    limit = chunk_size - 1024
    samples = [
        "中" * 3000,
        "🙂" * 2000,
        "x\udcff" * 3000,
    ]
    for text in samples:
        chunks = list(_arg_chunks("string", text, chunk_size))
        assert len(chunks) > 1
        assert "".join(piece["text"] for piece in chunks) == text
        for chunk in chunks:
            assert protocol.json_size(chunk) <= limit


def test_arg_chunks_preserve_adjacent_surrogates_with_non_ascii() -> None:
    from skill_connect.client.instance import _arg_chunks

    chunk_size = 8 * 1024
    limit = chunk_size - 1024
    for prefix in ("", "中"):
        text = prefix + ("a\ud800\udcffb\udcff\ud800" * 400)
        chunks = list(_arg_chunks("string", text, chunk_size))
        assert len(chunks) > 1
        assert "".join(piece["text"] for piece in chunks) == text
        for chunk in chunks:
            assert protocol.json_size(chunk) <= limit


def test_arg_chunks_count_utf8_bytes_for_container_items() -> None:
    from skill_connect.client.instance import _arg_chunks

    chunk_size = 8 * 1024
    limit = chunk_size - 1024
    items = ["中" * 500 for _ in range(6)]
    chunks = list(_arg_chunks("list", items, chunk_size))
    assert len(chunks) > 1
    assert [item for chunk in chunks for item in chunk["items"]] == items
    for chunk in chunks:
        assert protocol.json_size(chunk) <= limit

    entries = [[f"键{index}", "值" * 500] for index in range(8)]
    table_chunks = list(_arg_chunks("table", {"$t": "table", "v": entries}, chunk_size))
    assert len(table_chunks) > 1
    assert [entry for chunk in table_chunks for entry in chunk["entries"]] == entries
    for chunk in table_chunks:
        assert protocol.json_size(chunk) <= limit

    with pytest.raises(ArgTooLarge):
        list(_arg_chunks("list", ["中" * 3000], chunk_size))


class _UploadClient:
    inline = 1024
    chunk = 64 * 1024
    is_local = True
    _closed = False

    def _register_instance(self, instance: Instance) -> None:
        self.instance = instance

    def _trace(self, message: dict[str, Any]) -> None:
        pass

    def _next_reply(
        self,
        replies: queue.Queue[Any],
        timeout: float,
        *,
        instance: Instance | None = None,
    ) -> Any:
        return replies.get(timeout=timeout)


class _UploadTransport:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.queues: dict[str, queue.Queue[Any]] = {}

    def send(self, message: dict[str, Any]) -> None:
        self.frames.append(message)
        kind = message.get("type")
        arg_id = str(message.get("arg_id") or "")
        if kind == protocol.ARG_CHUNK:
            self.queues[arg_id].put(
                {"type": protocol.ARG_ACK, "arg_id": arg_id, "seq": message.get("seq")}
            )
        elif kind == protocol.ARG_END:
            self.queues[arg_id].put({"type": protocol.ARG_ACK, "arg_id": arg_id, "seq": -1})

    def expect(self, key: str) -> queue.Queue[Any]:
        waiter: queue.Queue[Any] = queue.Queue()
        self.queues[key] = waiter
        return waiter

    def release(self, key: str) -> None:
        self.queues.pop(key, None)


def test_wire_value_size_matches_protocol_json_size() -> None:
    from skill_connect.client.instance import _wire_value_size

    values = [
        None,
        True,
        False,
        0,
        -1,
        12345678901234567890,
        1.5,
        -0.0,
        "abc",
        "中文",
        "🙂",
        "\udcff",
        'a"b',
        "a\\b",
        "a\nb",
        "\x00",
        "\x1f",
        "\x7f",
    ]
    for value in values:
        assert _wire_value_size(value) == protocol.json_size(value)


def test_prepare_arg_sizes_nested_containers_without_reserializing() -> None:
    from skill_connect.client.instance import _wire_value_size
    from skill_connect.convert import to_wire

    client = _UploadClient()
    client.chunk = 512 * 1024
    instance = Instance(client, "ABCD2345")

    nested = [[[index for index in range(5)] for _ in range(4)] for _ in range(10)]
    prepared, size, item_sizes = instance._prepare_arg(to_wire(nested))
    assert size == protocol.json_size(prepared)
    assert item_sizes is not None and len(item_sizes) == len(nested)

    mixed = {
        "中文": [1, 2.5, True, None, "a", "🙂", "\udcff", 'q"\\\n'],
        "nested": {"x": [1, [2, 3]], "y": "\x01"},
    }
    prepared, size, item_sizes = instance._prepare_arg(to_wire(mixed))
    assert size == protocol.json_size(prepared)
    assert item_sizes is not None and len(item_sizes) == len(mixed)
    assert _wire_value_size("a b") == protocol.json_size("a b")


def test_prepare_arg_uploads_oversized_nested_string(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _UploadClient()
    client.chunk = 8 * 1024
    instance = Instance(client, "ABCD2345")
    uploaded: list[tuple[Any, Any]] = []

    def fake_upload(wire: Any, *, item_sizes: Any = None) -> dict[str, Any]:
        uploaded.append((wire, item_sizes))
        return {"$arg": "a_test", "kind": "string"}

    monkeypatch.setattr(instance, "_upload_arg", fake_upload)
    text = "中" * 3000
    prepared, size, _ = instance._prepare_arg(["ok", text])
    assert uploaded == [(text, None)]
    assert prepared[0] == "ok"
    assert prepared[1] == {"$arg": "a_test", "kind": "string"}
    assert size == protocol.json_size(prepared)


def test_string_chunks_fill_budget_without_trial_json_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from skill_connect.client.instance import _arg_chunks

    original = protocol.json_size

    def fail(value: Any) -> int:
        raise AssertionError("string chunking must not trial-encode chunks")

    monkeypatch.setattr(protocol, "json_size", fail)
    chunk_size = 64 * 1024
    limit = chunk_size - 1024
    text = "x" * 100000
    chunks = list(_arg_chunks("string", text, chunk_size))
    assert len(chunks) == 2
    assert "".join(chunk["text"] for chunk in chunks) == text
    assert original(chunks[0]) == limit
    assert original(chunks[1]) <= limit


def test_string_chunks_handle_json_escape_boundaries() -> None:
    from skill_connect.client.instance import _arg_chunks

    unit = 'abc"\\\n\t\x00\x01\x1f\r\b\f\x7f中🙂\udcff\\u123u123'
    text = unit * 300
    for chunk_size in (4096, 4097, 4100, 5000, 8192):
        chunks = list(_arg_chunks("string", text, chunk_size))
        assert "".join(chunk["text"] for chunk in chunks) == text
        limit = chunk_size - 1024
        for chunk in chunks:
            assert protocol.json_size(chunk) <= limit


def test_container_chunks_reuse_precomputed_item_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    from skill_connect.client.instance import _arg_chunks

    items = list(range(1000))
    item_sizes = [protocol.json_size(item) for item in items]
    entries = [[index, index] for index in range(1000)]
    entry_sizes = [protocol.json_size(entry) for entry in entries]

    def fail(value: Any) -> int:
        raise AssertionError("chunking must reuse prepared item sizes")

    monkeypatch.setattr(protocol, "json_size", fail)
    chunks = list(_arg_chunks("list", items, 8 * 1024, item_sizes=item_sizes))
    assert [item for chunk in chunks for item in chunk["items"]] == items
    table_chunks = list(
        _arg_chunks(
            "table",
            {"$t": "table", "v": entries},
            8 * 1024,
            item_sizes=entry_sizes,
        )
    )
    assert [entry for chunk in table_chunks for entry in chunk["entries"]] == entries


def test_large_upload_reuses_sizes_without_per_item_json_dumps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _UploadClient()
    instance = Instance(client, "ABCD2345")
    transport = _UploadTransport()
    instance._transport_obj = transport  # type: ignore[assignment]
    original = jsoncodec.dumps
    calls = 0

    def counted(*args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(jsoncodec, "dumps", counted)
    values = list(range(10000))
    result = instance._maybe_upload(values)
    assert "$arg" in result
    assert calls <= 4
    chunks = [
        frame["data"]["items"] for frame in transport.frames if frame["type"] == protocol.ARG_CHUNK
    ]
    assert [item for chunk in chunks for item in chunk] == values


def test_small_value_fast_path_uses_single_json_dumps(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _UploadClient()
    client.inline = 4096
    instance = Instance(client, "ABCD2345")
    original = jsoncodec.dumps
    calls = 0

    def counted(*args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(jsoncodec, "dumps", counted)
    assert instance._maybe_upload([1, 2, 3]) == [1, 2, 3]
    assert calls == 1
