from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

import pytest
from fakes.routed import RoutedReplies

from skill_connect import Client, Diagnosis, Screenshot, WindowInfo, X11Session, protocol
from skill_connect.client import x11 as x11_module
from skill_connect.errors import (
    AmbiguousInstance,
    InstanceNotFound,
    ProtocolError,
    SessionGone,
    X11Timeout,
)

_ACTION_KINDS = {
    protocol.X11_CLICK,
    protocol.X11_KEY,
    protocol.X11_CLOSE_WINDOW,
    protocol.X11_TYPE_TEXT,
    protocol.X11_SCROLL,
    protocol.X11_DRAG,
    protocol.X11_HOVER,
    protocol.X11_ACTIVATE_WINDOW,
}


class SidebandTransport:
    """Fake Agent transport with a blocking EXEC and a JSON sideband reply."""

    def __init__(
        self,
        *,
        diagnose_error: dict[str, Any] | None = None,
        silent_diagnose: bool = False,
        diagnose_value: dict[str, Any] | None = None,
        screenshot_fault: str | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.replies = RoutedReplies()
        self.exec_started = threading.Event()
        self.release_exec = threading.Event()
        self.diagnose_started = threading.Event()
        self.closed = threading.Event()
        self.diagnose_error = diagnose_error
        self.silent_diagnose = silent_diagnose
        self.diagnose_value = diagnose_value
        self.diagnose_values: list[dict[str, Any]] = []
        self.keymap_value: Any = ["Escape", "Tab", "Return"]
        self.screenshot_fault = screenshot_fault
        self.action_frames: list[dict[str, Any]] = []
        self.sessions = [{"instance_id": "AAAA0001", "label": "main#1"}]
        self.screenshot_png = b"\x89PNG\r\n\x1a\nfake-png-data"
        self.screenshot_meta: dict[str, Any] = {
            "width": 204,
            "height": 82,
            "captured_at": 1234.5,
            "scope": "window",
            "include_cursor": True,
            "window_id": 0x2E001D3,
            "frame_window_id": 0xDCF630,
            "capture_rect": [440, 801, 210, 114],
            "client_rect": [443, 830, 204, 82],
            "frame_rect": [440, 801, 210, 114],
            "cursor_position": [600, 840],
            "window_fingerprint": "abc123",
        }
        self.screenshot_seq: list[int] = []

    def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        kind = message.get("type")
        if kind == protocol.HELLO:
            self.replies.deliver(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "session_id": "s_fake",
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
        if kind == protocol.EXEC:
            self.exec_started.set()
            self.release_exec.wait(timeout=5.0)
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": 1,
                }
            )
            return
        if kind == protocol.X11_DIAGNOSE:
            self.diagnose_started.set()
            if self.silent_diagnose:
                return
            if self.diagnose_error is not None:
                self.replies.deliver(
                    {
                        "type": protocol.ERROR,
                        "request_id": message.get("request_id"),
                        "status": protocol.STATUS_REJECTED,
                        "error": self.diagnose_error,
                    }
                )
                return
            if self.diagnose_values:
                value = self.diagnose_values.pop(0)
            else:
                value = self.diagnose_value or {
                    "agent_alive": True,
                    "ciw_alive": True,
                    "queue_depth": 1,
                    "running_request": "r_blocked",
                    "x11_state": "ok",
                    "x11_error": None,
                    "display": ":0.0",
                    "windows": [],
                    "active_window_id": 0x2E00008,
                    "focused_window_id": 0x2E00008,
                    "hint": "suspected_modal_dialog",
                    "observed_at": 1234.5,
                }
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": value,
                }
            )
            return
        if kind == protocol.X11_SCREENSHOT:
            data = self.screenshot_png
            self.replies.deliver(
                {
                    "type": protocol.RES_BINARY_BEGIN,
                    "request_id": message.get("request_id"),
                    "total": len(data),
                    "meta": self.screenshot_meta,
                }
            )
            split = max(1, len(data) // 2)
            for seq, start in enumerate(range(0, len(data), split)):
                if self.screenshot_fault == "error_mid" and seq == 1:
                    self.replies.deliver(
                        {
                            "type": protocol.ERROR,
                            "request_id": message.get("request_id"),
                            "status": protocol.STATUS_ERROR,
                            "error": {
                                "code": "X11_CAPTURE_FAILED",
                                "message": "capture failed",
                                "retryable": False,
                            },
                        }
                    )
                    return
                self.screenshot_seq.append(seq)
                chunk_seq = seq
                if self.screenshot_fault == "bad_seq" and seq == 1:
                    chunk_seq = 5
                self.replies.deliver(
                    protocol.BinaryFrame(
                        {
                            "type": protocol.RES_BINARY_CHUNK,
                            "request_id": message.get("request_id"),
                            "seq": chunk_seq,
                        },
                        data[start : start + split],
                    )
                )
            bad_digest = self.screenshot_fault == "bad_sha"
            bad_count = self.screenshot_fault == "bad_count"
            self.replies.deliver(
                {
                    "type": protocol.RES_BINARY_END,
                    "request_id": message.get("request_id"),
                    "status": protocol.STATUS_OK,
                    "bytes": len(data) + (1 if bad_count else 0),
                    "sha256": "0" * 64 if bad_digest else hashlib.sha256(data).hexdigest(),
                }
            )
            return
        if kind == protocol.X11_KEYMAP:
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": self.keymap_value,
                }
            )
            return
        if kind in _ACTION_KINDS:
            self.action_frames.append(message)
            self.replies.deliver(
                {
                    "type": protocol.RES_DATA,
                    "request_id": message.get("request_id"),
                    "status": "ok",
                    "value": None,
                }
            )

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        return self.replies.recv(timeout)

    def expect(self, key: str) -> Any:
        return self.replies.expect(key)

    def release(self, key: str) -> None:
        self.replies.release(key)

    def close(self) -> None:
        self.closed.set()
        self.release_exec.set()
        self.replies.close(None)


def test_diagnose_bypasses_blocked_instance_lock() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    instance = client.instance("AAAA0001")
    x11 = client.x11("AAAA0001")
    assert isinstance(x11, X11Session)
    assert client.active_instances == (instance,)
    exec_errors: list[BaseException] = []

    def blocked_exec() -> None:
        try:
            instance.exec("block", timeout=5.0)
        except BaseException as exc:  # noqa: BLE001 - test thread must return real failures
            exec_errors.append(exc)

    worker = threading.Thread(target=blocked_exec, daemon=True)
    worker.start()
    try:
        assert transport.exec_started.wait(2.0)
        timer = threading.Timer(1.0, transport.release_exec.set)
        timer.start()
        started = time.monotonic()
        diagnosis = x11.diagnose(timeout=2.0)
        elapsed = time.monotonic() - started
        timer.cancel()
        transport.release_exec.set()
        worker.join(timeout=2.0)

        assert elapsed < 0.5
        assert isinstance(diagnosis, Diagnosis)
        assert diagnosis.agent_alive is True
        assert diagnosis.ciw_alive is True
        assert diagnosis.queue_depth == 1
        assert diagnosis.running_request == "r_blocked"
        assert diagnosis.x11_state == "ok"
        assert diagnosis.x11_error is None
        assert diagnosis.display == ":0.0"
        assert diagnosis.windows == ()
        assert diagnosis.active_window_id == 0x2E00008
        assert diagnosis.focused_window_id == 0x2E00008
        assert diagnosis.hint == "suspected_modal_dialog"
        assert diagnosis.observed_at == 1234.5
        diagnose_frames = [
            item for item in transport.sent if item.get("type") == protocol.X11_DIAGNOSE
        ]
        assert len(diagnose_frames) == 1
        assert diagnose_frames[0]["instance"] == "AAAA-0001"
        assert diagnose_frames[0]["timeout"] == 2.0
        assert exec_errors == []
    finally:
        transport.release_exec.set()
        client.close()


def test_old_agent_unsupported_diagnose_maps_to_x11_unavailable() -> None:
    from skill_connect.errors import X11Unavailable

    transport = SidebandTransport(
        diagnose_error={
            "code": "PROTOCOL_ERROR",
            "message": "unsupported message type: X11_DIAGNOSE",
            "retryable": False,
        }
    )
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises(X11Unavailable, match="restart"):
            x11.diagnose()
    finally:
        client.close()


def test_x11_keys_returns_keymap_and_validates_arguments() -> None:
    transport = SidebandTransport()
    transport.keymap_value = ["Escape", "Tab", "Return", "a"]
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert x11.keys(timeout=2.0) == ("Escape", "Tab", "Return", "a")
        frames = [item for item in transport.sent if item.get("type") == protocol.X11_KEYMAP]
        assert len(frames) == 1
        assert frames[0]["instance"] == "AAAA-0001"
        assert frames[0]["timeout"] == 2.0

        for value in (0, -1, float("nan"), float("inf"), True, "1"):
            with pytest.raises((TypeError, ValueError)):
                x11.keys(timeout=value)  # type: ignore[arg-type]
        transport.keymap_value = ["Escape", 1]
        with pytest.raises(ProtocolError, match="invalid key list"):
            x11.keys()
    finally:
        client.close()


def test_diagnosis_maps_window_fields() -> None:
    transport = SidebandTransport(
        diagnose_value={
            "agent_alive": True,
            "ciw_alive": True,
            "queue_depth": 0,
            "running_request": None,
            "x11_state": "ok",
            "x11_error": None,
            "display": ":0.0",
            "windows": [
                {
                    "window_id": 0x2E001D3,
                    "frame_window_id": 0xDCF630,
                    "title": "q",
                    "wm_class": ["virtuoso", "virtuoso"],
                    "pid": 17449,
                    "client_rect": [443, 830, 795, 193],
                    "frame_rect": [440, 801, 801, 225],
                    "window_types": ["DIALOG"],
                    "states": ["MODAL", "FOCUSED"],
                    "transient_for": 0x2E0000A,
                    "resource_base": 0x2E00000,
                    "viewable": True,
                    "active": True,
                    "focused": True,
                    "modal": True,
                    "fingerprint": "win-fp",
                    "protocols": ["WM_DELETE_WINDOW", "WM_TAKE_FOCUS"],
                }
            ],
            "active_window_id": 0x2E001D3,
            "focused_window_id": 0x2E001D3,
            "hint": "suspected_modal_dialog",
            "observed_at": 1234.5,
        }
    )
    client = Client._for_transport(transport)
    try:
        diagnosis = client.x11("AAAA0001").diagnose()
        assert len(diagnosis.windows) == 1
        window = diagnosis.windows[0]
        assert window.window_id == 0x2E001D3
        assert window.frame_window_id == 0xDCF630
        assert window.title == "q"
        assert window.wm_class == ("virtuoso", "virtuoso")
        assert window.pid == 17449
        assert window.client_rect == (443, 830, 795, 193)
        assert window.frame_rect == (440, 801, 801, 225)
        assert window.window_types == ("DIALOG",)
        assert window.states == ("MODAL", "FOCUSED")
        assert window.transient_for == 0x2E0000A
        assert window.resource_base == 0x2E00000
        assert window.viewable is True
        assert window.active is True
        assert window.focused is True
        assert window.modal is True
        assert window.fingerprint == "win-fp"
        assert window.protocols == ("WM_DELETE_WINDOW", "WM_TAKE_FOCUS")
    finally:
        client.close()


def _modal_diagnosis_value() -> dict[str, Any]:
    return {
        "agent_alive": True,
        "ciw_alive": True,
        "queue_depth": 0,
        "running_request": "r_modal",
        "x11_state": "ok",
        "x11_error": None,
        "display": ":0.0",
        "windows": [
            {
                "window_id": 0x2E001D3,
                "frame_window_id": 0xDCF630,
                "title": "q",
                "wm_class": ["virtuoso", "virtuoso"],
                "pid": 17449,
                "client_rect": [443, 830, 204, 82],
                "frame_rect": [440, 801, 210, 114],
                "window_types": ["DIALOG"],
                "states": ["MODAL", "FOCUSED"],
                "transient_for": 0x2E0000A,
                "resource_base": 0x2E00000,
                "viewable": True,
                "active": True,
                "focused": True,
                "modal": True,
                "fingerprint": "win-fp",
                "protocols": ["WM_DELETE_WINDOW"],
            }
        ],
        "active_window_id": 0x2E001D3,
        "focused_window_id": 0x2E001D3,
        "hint": "suspected_modal_dialog",
        "observed_at": 1234.5,
    }


def test_wait_modal_returns_modal_window() -> None:
    transport = SidebandTransport(diagnose_value=_modal_diagnosis_value())
    client = Client._for_transport(transport)
    try:
        window = client.x11("AAAA0001").wait_modal(timeout=0.5)
        assert window is not None
        assert window.window_id == 0x2E001D3
        assert window.fingerprint == "win-fp"
        assert window.protocols == ("WM_DELETE_WINDOW",)
    finally:
        client.close()


def test_wait_modal_returns_none_on_timeout() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        started = time.monotonic()
        assert client.x11("AAAA0001").wait_modal(timeout=0.08) is None
        assert time.monotonic() - started < 0.5
        assert sum(1 for frame in transport.sent if frame.get("type") == protocol.X11_DIAGNOSE) >= 1
    finally:
        client.close()


def _empty_diagnosis_value() -> dict[str, Any]:
    value = _modal_diagnosis_value()
    value["windows"] = []
    value["active_window_id"] = None
    value["focused_window_id"] = None
    return value


def test_wait_helpers_poll_until_window_appears_changes_and_closes() -> None:
    modal = _modal_diagnosis_value()
    empty = _empty_diagnosis_value()
    transport = SidebandTransport()
    transport.diagnose_values = [empty, modal, modal, empty, empty, modal]
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        window = x11.wait_window(
            title="q",
            wm_class="virtuoso",
            timeout=1.0,
            interval=0.001,
        )
        assert window is not None
        assert window.window_id == 0x2E001D3
        assert window.focused is True
        assert x11.wait_window_closed(window, timeout=1.0, interval=0.001) is True
        diagnosis = x11.wait_until(
            lambda item: bool(item.windows),
            timeout=1.0,
            interval=0.001,
        )
        assert diagnosis is not None
        assert diagnosis.windows[0].fingerprint == "win-fp"
        kinds = [frame["type"] for frame in transport.sent]
        assert kinds.count(protocol.X11_DIAGNOSE) == 6
    finally:
        client.close()


def test_wait_helpers_return_none_or_false_on_timeout() -> None:
    transport = SidebandTransport(diagnose_value=_modal_diagnosis_value())
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert x11.wait_window(title="missing", timeout=0.05, interval=0.001) is None
        assert x11.wait_window_closed(0x2E001D3, timeout=0.05, interval=0.001) is False
        assert x11.wait_window_closed(title="q", timeout=0.05, interval=0.001) is False
        assert x11.wait_until(lambda item: False, timeout=0.05, interval=0.001) is None
        diagnoses = [frame for frame in transport.sent if frame["type"] == protocol.X11_DIAGNOSE]
        assert len(diagnoses) >= 4
    finally:
        client.close()


def test_wait_helpers_ignore_non_viewable_windows() -> None:
    hidden = _modal_diagnosis_value()
    hidden["windows"][0]["viewable"] = False
    hidden["windows"][0]["active"] = False
    hidden["windows"][0]["focused"] = False
    hidden["active_window_id"] = None
    hidden["focused_window_id"] = None
    visible = _modal_diagnosis_value()
    transport = SidebandTransport()
    transport.diagnose_values = [hidden, visible, hidden, visible, visible, hidden]
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        modal = x11.wait_modal(timeout=1.0)
        assert modal is not None
        assert modal.window_id == 0x2E001D3
        assert modal.viewable is True
        window = x11.wait_window(title="q", timeout=1.0, interval=0.001)
        assert window is not None
        assert window.window_id == 0x2E001D3
        assert x11.wait_window_closed(window, timeout=1.0, interval=0.001) is True
    finally:
        client.close()


def test_wait_window_closed_requires_ok_diagnosis() -> None:
    unavailable = _empty_diagnosis_value()
    unavailable["x11_state"] = "unavailable"
    unavailable["x11_error"] = "missing DISPLAY"
    transport = SidebandTransport(diagnose_value=unavailable)
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert x11.wait_window_closed(0x2E001D3, timeout=0.1, interval=0.001) is False
        assert x11.wait_window_closed(title="q", timeout=0.1, interval=0.001) is False
        assert x11.wait_window(title="q", timeout=0.1, interval=0.001) is None
    finally:
        client.close()


@pytest.mark.parametrize(
    ("call", "error_type"),
    [
        (lambda x11: x11.wait_until(1), TypeError),
        (lambda x11: x11.wait_until(lambda item: True, timeout=0), ValueError),
        (lambda x11: x11.wait_until(lambda item: True, interval=0), ValueError),
        (lambda x11: x11.wait_until(lambda item: True, interval=float("nan")), ValueError),
        (lambda x11: x11.wait_window(), ValueError),
        (lambda x11: x11.wait_window(title=""), ValueError),
        (lambda x11: x11.wait_window(title=1), TypeError),
        (lambda x11: x11.wait_window(wm_class=""), ValueError),
        (lambda x11: x11.wait_window(predicate=1), TypeError),
        (lambda x11: x11.wait_window_closed(), ValueError),
        (lambda x11: x11.wait_window_closed(True), TypeError),
        (lambda x11: x11.wait_window_closed(0), ValueError),
        (
            lambda x11: x11.wait_window_closed(0x2E001D3, title="q"),
            ValueError,
        ),
        (lambda x11: x11.wait_window_closed(0x2E001D3, timeout=0), ValueError),
    ],
)
def test_wait_helpers_validate_arguments_before_polling(
    call: Any,
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises(error_type):
            call(x11)
        assert not any(frame["type"] == protocol.X11_DIAGNOSE for frame in transport.sent)
    finally:
        client.close()


def test_screenshot_click_uses_screenshot_coordinates_and_fingerprint() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        shot = x11.screenshot(scope="window", timeout=2.0)
        shot.click(x11, 10, 20, button="right", clicks=2, interval=0.25, timeout=2.0)
        click = transport.action_frames[-1]
        assert click["type"] == protocol.X11_CLICK
        assert click["window_id"] == 0x2E001D3
        assert click["x"] == 450
        assert click["y"] == 821
        assert click["button"] == "right"
        assert click["clicks"] == 2
        assert click["interval"] == 0.25
        assert click["modifiers"] == []
        assert click["expect_fingerprint"] == "abc123"
        assert click["timeout"] == 2.0
    finally:
        client.close()


def test_screenshot_click_validates_bounds_and_target() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        shot = x11.screenshot(scope="window", timeout=2.0)
        before = len(transport.action_frames)
        with pytest.raises(TypeError):
            shot.click(x11, True, 0)
        with pytest.raises(ValueError):
            shot.click(x11, 204, 0)
        with pytest.raises(ValueError):
            shot.click(x11, 0, 82)
        with pytest.raises(ValueError):
            shot.click(x11, -1, 0)
        assert len(transport.action_frames) == before

        screen = Screenshot(
            png=b"png",
            width=100,
            height=80,
            captured_at=1.0,
            scope="screen",
            include_cursor=False,
            window_id=None,
            frame_window_id=None,
            capture_rect=(0, 0, 100, 80),
            client_rect=None,
            frame_rect=None,
            cursor_position=None,
            window_fingerprint=None,
        )
        with pytest.raises(ValueError, match="no target window"):
            screen.click(x11, 10, 10)
    finally:
        client.close()


def test_diagnose_timeout_maps_to_x11_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(x11_module, "_SIDEBAND_RESPONSE_GRACE", 0.05, raising=False)
    transport = SidebandTransport(silent_diagnose=True)
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        started = time.monotonic()
        with pytest.raises(X11Timeout):
            x11.diagnose(timeout=0.05)
        assert time.monotonic() - started < 0.4
    finally:
        client.close()


def test_x11_session_close_wakes_waiting_diagnose() -> None:
    transport = SidebandTransport(silent_diagnose=True)
    client = Client._for_transport(transport)
    x11 = client.x11("AAAA0001")
    errors: list[BaseException] = []

    def wait_diagnose() -> None:
        try:
            x11.diagnose(timeout=5.0)
        except BaseException as exc:  # noqa: BLE001 - test thread must return real failures
            errors.append(exc)

    worker = threading.Thread(target=wait_diagnose, daemon=True)
    worker.start()
    try:
        assert transport.diagnose_started.wait(2.0)
        started = time.monotonic()
        x11.close()
        worker.join(1.0)
        assert worker.is_alive() is False
        assert time.monotonic() - started < 0.5
        assert len(errors) == 1
        assert isinstance(errors[0], SessionGone)
    finally:
        client.close()


@pytest.mark.parametrize("value", [True, 0, -1, float("nan"), float("inf"), "1"])
def test_diagnose_rejects_invalid_timeout(value: Any) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises((TypeError, ValueError)):
            x11.diagnose(timeout=value)
    finally:
        client.close()


def test_screenshot_assembles_binary_chunks_and_saves(tmp_path) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    target = tmp_path / "shot.png"
    try:
        x11 = client.x11("AAAA0001")
        shot = x11.screenshot(
            scope="window",
            window_id=0x2E001D3,
            margin=4,
            include_cursor=True,
            timeout=3.0,
        )
        assert isinstance(shot, Screenshot)
        assert shot.png == transport.screenshot_png
        assert shot.width == 204
        assert shot.height == 82
        assert shot.captured_at == 1234.5
        assert shot.scope == "window"
        assert shot.include_cursor is True
        assert shot.window_id == 0x2E001D3
        assert shot.frame_window_id == 0xDCF630
        assert shot.capture_rect == (440, 801, 210, 114)
        assert shot.client_rect == (443, 830, 204, 82)
        assert shot.frame_rect == (440, 801, 210, 114)
        assert shot.cursor_position == (600, 840)
        assert shot.window_fingerprint == "abc123"
        shot.save(target)
        assert target.read_bytes() == transport.screenshot_png
        request = [item for item in transport.sent if item.get("type") == protocol.X11_SCREENSHOT][
            0
        ]
        assert request["scope"] == "window"
        assert request["window_id"] == 0x2E001D3
        assert request["margin"] == 4
        assert request["include_cursor"] is True
        assert request["timeout"] == 3.0
        assert transport.screenshot_seq == [0, 1, 2]
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"scope": "bogus"}, ValueError),
        ({"scope": 1}, TypeError),
        ({"window_id": 0}, ValueError),
        ({"window_id": True}, TypeError),
        ({"margin": -1}, ValueError),
        ({"margin": 1.5}, TypeError),
        ({"include_cursor": 1}, TypeError),
    ],
)
def test_screenshot_validates_arguments_before_sending(
    kwargs: dict[str, Any],
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        before = len(transport.sent)
        with pytest.raises(error_type):
            x11.screenshot(**kwargs)
        assert len(transport.sent) == before
    finally:
        client.close()


@pytest.mark.parametrize(
    ("fault", "error_type"),
    [
        ("bad_sha", ProtocolError),
        ("bad_count", ProtocolError),
        ("bad_seq", ProtocolError),
    ],
)
def test_screenshot_rejects_corrupt_stream(
    fault: str,
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport(screenshot_fault=fault)
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises(error_type):
            x11.screenshot(timeout=1.0)
    finally:
        client.close()


def test_screenshot_error_mid_stream_maps_to_x11_capture_failed() -> None:
    from skill_connect.errors import X11CaptureFailed

    transport = SidebandTransport(screenshot_fault="error_mid")
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises(X11CaptureFailed):
            x11.screenshot(timeout=1.0)
    finally:
        client.close()


@pytest.mark.parametrize(
    ("code", "error_name"),
    [
        ("X11_UNAVAILABLE", "X11Unavailable"),
        ("X11_DISABLED", "X11Disabled"),
        ("X11_CAPTURE_FAILED", "X11CaptureFailed"),
        ("X11_TARGET_GONE", "X11TargetGone"),
        ("X11_OWNERSHIP_MISMATCH", "X11OwnershipMismatch"),
        ("X11_NOT_ACTIVE", "X11NotActive"),
        ("X11_FINGERPRINT_MISMATCH", "X11FingerprintMismatch"),
        ("X11_INVALID_POINT", "X11InvalidPoint"),
        ("X11_ACTION_FAILED", "X11ActionFailed"),
        ("X11_BUSY", "X11Busy"),
        ("X11_TIMEOUT", "X11Timeout"),
        ("SCREENSHOT_TOO_LARGE", "ScreenshotTooLarge"),
    ],
)
def test_x11_error_codes_map_to_typed_exceptions(code: str, error_name: str) -> None:
    import skill_connect.errors as errors

    transport = SidebandTransport(
        diagnose_error={
            "code": code,
            "message": f"failure {code}",
            "retryable": code in {"X11_BUSY", "X11_TIMEOUT"},
        }
    )
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        expected = getattr(errors, error_name)
        with pytest.raises(expected) as caught:
            x11.diagnose()
        assert caught.value.code == code
    finally:
        client.close()


def test_client_x11_does_not_trigger_official_functions_or_bind_instance() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert isinstance(x11, X11Session)
        diagnosis = x11.diagnose(timeout=2.0)
        assert diagnosis.x11_state == "ok"
        assert not any(message.get("type") == protocol.OP for message in transport.sent)
        assert client.active_instances == ()
    finally:
        client.close()


def test_client_x11_does_not_take_remote_active_instance_slot() -> None:
    transport = SidebandTransport()
    transport.sessions = [
        {"instance_id": "AAAA0001", "label": "main#1"},
        {"instance_id": "BBBB0002", "label": "main#2"},
    ]
    client = Client._for_transport(transport)
    try:
        active = client.instance("AAAA0001", lazy_init=False)
        op_count = sum(
            message.get("type") == protocol.OP and message.get("op") == "official_functions"
            for message in transport.sent
        )
        assert op_count == 1

        x11 = client.x11("BBBB0002")
        assert x11.code == "BBBB0002"
        assert x11.label == "main#2"
        assert client.active_instances == (active,)
        assert (
            sum(
                message.get("type") == protocol.OP and message.get("op") == "official_functions"
                for message in transport.sent
            )
            == 1
        )

        diagnosis = x11.diagnose(timeout=2.0)
        assert diagnosis.x11_state == "ok"
        requests = [
            message for message in transport.sent if message.get("type") == protocol.X11_DIAGNOSE
        ]
        assert requests[-1]["instance"] == "BBBB-0002"
        assert client.active_instances == (active,)
    finally:
        client.close()


def test_client_x11_resolves_label_and_rejects_invalid_targets() -> None:
    transport = SidebandTransport()
    transport.sessions = [
        {"instance_id": "AAAA0001", "label": "same"},
        {"instance_id": "BBBB0002", "label": "same"},
        {"instance_id": "CCCC0003", "label": "other"},
    ]
    client = Client._for_transport(transport)
    try:
        by_code = client.x11("CCCC-0003")
        assert by_code.code == "CCCC0003"
        assert by_code.label == "other"
        by_label = client.x11(label="other")
        assert by_label.code == "CCCC0003"
        with pytest.raises(AmbiguousInstance):
            client.x11(label="same")
        with pytest.raises(InstanceNotFound):
            client.x11("DEAD0000")
        with pytest.raises(TypeError, match="x11\\(\\) needs code or label"):
            client.x11()
    finally:
        client.close()


def test_x11_session_context_manager_closes() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        with client.x11("AAAA0001") as x11:
            assert isinstance(x11, X11Session)
        with pytest.raises(SessionGone, match="X11 session is closed"):
            x11.diagnose()
    finally:
        client.close()


def test_x11_click_and_key_send_action_frames() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert (
            x11.click(
                0x2E001D3,
                600,
                840,
                button="right",
                expect_fingerprint="win-fp",
                timeout=2.0,
            )
            is None
        )
        assert (
            x11.key(
                0x2E001D3,
                "Escape",
                expect_fingerprint="win-fp",
                timeout=2.0,
            )
            is None
        )
        assert [frame["type"] for frame in transport.action_frames] == [
            protocol.X11_CLICK,
            protocol.X11_KEY,
        ]
        click, key = transport.action_frames
        assert click["instance"] == "AAAA-0001"
        assert click["window_id"] == 0x2E001D3
        assert click["x"] == 600
        assert click["y"] == 840
        assert click["button"] == "right"
        assert click["expect_fingerprint"] == "win-fp"
        assert click["timeout"] == 2.0
        assert key["window_id"] == 0x2E001D3
        assert key["key"] == "Escape"
        assert key["expect_fingerprint"] == "win-fp"
        assert key["timeout"] == 2.0
    finally:
        client.close()


def _dialog_window(**overrides: Any) -> WindowInfo:
    values: dict[str, Any] = {
        "window_id": 0x2E001D3,
        "frame_window_id": None,
        "title": "q",
        "wm_class": ("DIALOG", "NORMAL"),
        "pid": None,
        "client_rect": None,
        "frame_rect": None,
        "window_types": (),
        "states": (),
        "transient_for": None,
        "resource_base": None,
        "viewable": True,
        "active": True,
        "focused": True,
        "modal": True,
        "fingerprint": "win-fp",
        "protocols": ("WM_DELETE_WINDOW",),
    }
    values.update(overrides)
    return WindowInfo(**values)


def test_x11_actions_accept_window_info_target() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        dialog = _dialog_window()
        x11.click(dialog, 600, 840, button="right", timeout=2.0)
        x11.key(dialog, "Escape", timeout=2.0)
        x11.close_window(dialog, timeout=2.0)
        assert [frame["type"] for frame in transport.action_frames] == [
            protocol.X11_CLICK,
            protocol.X11_KEY,
            protocol.X11_CLOSE_WINDOW,
        ]
        for frame in transport.action_frames:
            assert frame["window_id"] == dialog.window_id
            assert frame["expect_fingerprint"] == dialog.fingerprint
            assert frame["timeout"] == 2.0
    finally:
        client.close()


def test_x11_window_info_target_rejects_duplicate_or_missing_fingerprint() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        dialog = _dialog_window()
        before = len(transport.sent)
        with pytest.raises(ValueError, match="omitted"):
            x11.click(dialog, 600, 840, expect_fingerprint="win-fp")
        with pytest.raises(ValueError, match="omitted"):
            x11.key(dialog, "Escape", expect_fingerprint="win-fp")
        with pytest.raises(ValueError, match="omitted"):
            x11.close_window(dialog, expect_fingerprint="win-fp")
        with pytest.raises(ValueError, match="fingerprint"):
            x11.close_window(_dialog_window(fingerprint=""))
        with pytest.raises(TypeError, match="required"):
            x11.close_window(dialog.window_id)
        assert len(transport.sent) == before
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"target": 0}, ValueError),
        ({"target": True}, TypeError),
        ({"target": "window"}, TypeError),
        ({"x": -1}, ValueError),
        ({"x": 1.5}, TypeError),
        ({"y": -1}, ValueError),
        ({"button": "bogus"}, ValueError),
        ({"button": 1}, TypeError),
        ({"expect_fingerprint": ""}, ValueError),
        ({"expect_fingerprint": 1}, TypeError),
        ({"timeout": 0}, ValueError),
    ],
)
def test_x11_click_validates_arguments_before_sending(
    kwargs: dict[str, Any],
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        args: dict[str, Any] = {
            "target": 0x2E001D3,
            "x": 600,
            "y": 840,
            "expect_fingerprint": "win-fp",
        }
        args.update(kwargs)
        before = len(transport.sent)
        with pytest.raises(error_type):
            x11.click(**args)
        assert len(transport.sent) == before
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"target": 0}, ValueError),
        ({"target": True}, TypeError),
        ({"target": "window"}, TypeError),
        ({"key": ""}, ValueError),
        ({"key": 1}, TypeError),
        ({"expect_fingerprint": ""}, ValueError),
        ({"expect_fingerprint": 1}, TypeError),
        ({"timeout": 0}, ValueError),
    ],
)
def test_x11_key_validates_arguments_before_sending(
    kwargs: dict[str, Any],
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        args: dict[str, Any] = {
            "target": 0x2E001D3,
            "key": "Escape",
            "expect_fingerprint": "win-fp",
        }
        args.update(kwargs)
        before = len(transport.sent)
        with pytest.raises(error_type):
            x11.key(**args)
        assert len(transport.sent) == before
    finally:
        client.close()


def test_x11_gesture_frames_include_gesture_fields() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        x11.click(
            0x2E001D3,
            600,
            840,
            button="left",
            clicks=2,
            interval=0.2,
            modifiers=("CTRL", "shift"),
            expect_fingerprint="win-fp",
            timeout=2.0,
        )
        x11.key(
            0x2E001D3,
            "Tab",
            modifiers=["alt"],
            expect_fingerprint="win-fp",
            timeout=2.0,
        )
        x11.key_active("a", modifiers=["super"], timeout=2.0)
        x11.type_text("A\n", interval=0.0, timeout=2.0)
        x11.scroll(
            0x2E001D3,
            600,
            840,
            direction="up",
            amount=2,
            expect_fingerprint="win-fp",
            timeout=2.0,
        )
        x11.drag(
            0x2E001D3,
            (600, 840),
            (610, 850),
            button="right",
            steps=3,
            duration=0.1,
            expect_fingerprint="win-fp",
            timeout=2.0,
        )
        x11.hover(
            0x2E001D3,
            600,
            840,
            duration=0.05,
            expect_fingerprint="win-fp",
            timeout=2.0,
        )
        x11.activate_window(0x2E001D3, timeout=2.0)

        frames = transport.action_frames
        assert [frame["type"] for frame in frames] == [
            protocol.X11_CLICK,
            protocol.X11_KEY,
            protocol.X11_KEY,
            protocol.X11_TYPE_TEXT,
            protocol.X11_SCROLL,
            protocol.X11_DRAG,
            protocol.X11_HOVER,
            protocol.X11_ACTIVATE_WINDOW,
        ]
        click = frames[0]
        assert click["clicks"] == 2
        assert click["interval"] == 0.2
        assert click["modifiers"] == ["Control_L", "Shift_L"]
        assert click["expect_fingerprint"] == "win-fp"
        key = frames[1]
        assert key["modifiers"] == ["Alt_L"]
        active_key = frames[2]
        assert active_key["key"] == "a"
        assert active_key["modifiers"] == ["Super_L"]
        assert "window_id" not in active_key
        assert "expect_fingerprint" not in active_key
        text = frames[3]
        assert text["text"] == "A\n"
        assert text["interval"] == 0.0
        assert "window_id" not in text
        scroll = frames[4]
        assert scroll["direction"] == "up"
        assert scroll["amount"] == 2
        assert scroll["x"] == 600
        assert scroll["y"] == 840
        assert scroll["expect_fingerprint"] == "win-fp"
        drag = frames[5]
        assert drag["start"] == [600, 840]
        assert drag["end"] == [610, 850]
        assert drag["button"] == "right"
        assert drag["steps"] == 3
        assert drag["duration"] == 0.1
        hover = frames[6]
        assert hover["x"] == 600
        assert hover["y"] == 840
        assert hover["duration"] == 0.05
        activate = frames[7]
        assert activate["window_id"] == 0x2E001D3
        assert "expect_fingerprint" not in activate
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"clicks": 0}, ValueError),
        ({"clicks": True}, TypeError),
        ({"interval": -0.1}, ValueError),
        ({"interval": float("inf")}, ValueError),
        ({"modifiers": "bogus"}, ValueError),
        ({"modifiers": ["Caps_Lock"]}, ValueError),
        ({"modifiers": [1]}, TypeError),
        ({"modifiers": [""]}, ValueError),
        ({"modifiers": 1}, TypeError),
    ],
)
def test_x11_click_rejects_invalid_gesture_options(
    kwargs: dict[str, Any],
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        args: dict[str, Any] = {
            "target": 0x2E001D3,
            "x": 600,
            "y": 840,
            "expect_fingerprint": "win-fp",
        }
        args.update(kwargs)
        before = len(transport.sent)
        with pytest.raises(error_type):
            x11.click(**args)
        assert len(transport.sent) == before
    finally:
        client.close()


@pytest.mark.parametrize(
    ("call", "error_type"),
    [
        (
            lambda x11: x11.key_active(
                "",
            ),
            ValueError,
        ),
        (lambda x11: x11.key_active(1), TypeError),
        (lambda x11: x11.key_active("a", modifiers="bogus"), ValueError),
        (lambda x11: x11.key_active("a", modifiers="Num_Lock"), ValueError),
        (lambda x11: x11.type_text(1), TypeError),
        (lambda x11: x11.type_text("caf\u00e9"), ValueError),
        (lambda x11: x11.type_text("x", interval=-1), ValueError),
        (
            lambda x11: x11.scroll(
                0x2E001D3,
                600,
                840,
                expect_fingerprint="win-fp",
                direction="diagonal",
            ),
            ValueError,
        ),
        (
            lambda x11: x11.scroll(
                0x2E001D3,
                600,
                840,
                expect_fingerprint="win-fp",
                amount=0,
            ),
            ValueError,
        ),
        (
            lambda x11: x11.scroll(
                0x2E001D3,
                600,
                840,
                expect_fingerprint="win-fp",
                amount=True,
            ),
            TypeError,
        ),
        (
            lambda x11: x11.drag(
                0x2E001D3,
                (600,),
                (610, 850),
                expect_fingerprint="win-fp",
            ),
            TypeError,
        ),
        (
            lambda x11: x11.drag(
                0x2E001D3,
                (600, 840),
                (-1, 850),
                expect_fingerprint="win-fp",
            ),
            ValueError,
        ),
        (
            lambda x11: x11.drag(
                0x2E001D3,
                (600, 840),
                (610, 850),
                expect_fingerprint="win-fp",
                steps=0,
            ),
            ValueError,
        ),
        (
            lambda x11: x11.drag(
                0x2E001D3,
                (600, 840),
                (610, 850),
                expect_fingerprint="win-fp",
                duration=float("nan"),
            ),
            ValueError,
        ),
        (
            lambda x11: x11.hover(
                0x2E001D3,
                600,
                840,
                expect_fingerprint="win-fp",
                duration=-1,
            ),
            ValueError,
        ),
        (lambda x11: x11.activate_window(0), ValueError),
        (lambda x11: x11.activate_window(True), TypeError),
    ],
)
def test_x11_other_gestures_validate_arguments_before_sending(
    call: Any,
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        before = len(transport.sent)
        with pytest.raises(error_type):
            call(x11)
        assert len(transport.sent) == before
    finally:
        client.close()


def test_x11_activate_window_does_not_accept_fingerprint() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        before = len(transport.sent)
        with pytest.raises(TypeError):
            x11.activate_window(0x2E001D3, expect_fingerprint="win-fp")
        assert len(transport.sent) == before
    finally:
        client.close()


def test_x11_close_window_sends_protocol_frame() -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        assert (
            x11.close_window(
                0x2E001D3,
                expect_fingerprint="win-fp",
                timeout=2.0,
            )
            is None
        )
        assert [frame["type"] for frame in transport.action_frames] == [protocol.X11_CLOSE_WINDOW]
        close = transport.action_frames[0]
        assert close["instance"] == "AAAA-0001"
        assert close["window_id"] == 0x2E001D3
        assert close["expect_fingerprint"] == "win-fp"
        assert close["timeout"] == 2.0
        assert "x" not in close
        assert "y" not in close
        assert "key" not in close
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"target": 0}, ValueError),
        ({"target": True}, TypeError),
        ({"target": "window"}, TypeError),
        ({"expect_fingerprint": ""}, ValueError),
        ({"expect_fingerprint": 1}, TypeError),
        ({"timeout": 0}, ValueError),
    ],
)
def test_x11_close_window_validates_arguments_before_sending(
    kwargs: dict[str, Any],
    error_type: type[BaseException],
) -> None:
    transport = SidebandTransport()
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("AAAA0001")
        args: dict[str, Any] = {
            "target": 0x2E001D3,
            "expect_fingerprint": "win-fp",
        }
        args.update(kwargs)
        before = len(transport.sent)
        with pytest.raises(error_type):
            x11.close_window(**args)
        assert len(transport.sent) == before
    finally:
        client.close()
