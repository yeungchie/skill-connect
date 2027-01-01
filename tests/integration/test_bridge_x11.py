from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from skill_connect import protocol
from skill_connect.client import Client
from skill_connect.errors import InstanceGone
from skill_connect.transport._pump import ReaderPump


class PipeTransport:
    def __init__(self, proc: subprocess.Popen) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self.proc = proc
        self.writer = protocol.FrameWriter(proc.stdin, lock=threading.Lock())
        self.pump = ReaderPump(proc.stdout, magic=True)
        self.pump.start()
        self.stderr: list[str] = []
        if proc.stderr is not None:
            threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.stderr.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, message: dict[str, Any] | protocol.BinaryFrame) -> None:
        self.writer.write(message)

    def recv(
        self,
        timeout: float | None = None,
    ) -> dict[str, Any] | protocol.BinaryFrame | None:
        return self.pump.recv(timeout)

    def expect(self, key: str) -> Any:
        return self.pump.expect(key)

    def release(self, key: str) -> None:
        self.pump.release(key)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.write({"type": protocol.BYE})
        try:
            self.proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
        self.pump.join()


class BridgeFakeAgent:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.png = b"\x89PNG\r\n\x1a\n" + b"bridge-payload" * 64
        self.actions: list[dict[str, Any]] = []
        self.keymaps: list[dict[str, Any]] = []
        self.meta = {
            "width": 10,
            "height": 8,
            "captured_at": 1234.5,
            "scope": "window",
            "include_cursor": True,
            "window_id": 0x2E00008,
            "frame_window_id": 0xDC0001,
            "capture_rect": [1, 2, 10, 8],
            "client_rect": [1, 2, 10, 8],
            "frame_rect": [1, 2, 10, 8],
            "cursor_position": None,
        }
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @property
    def address(self) -> str:
        return f"tcp:127.0.0.1:{self.port}"

    def _run(self) -> None:
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        reader = protocol.FrameReader(conn.makefile("rb"))
        writer = protocol.FrameWriter(conn.makefile("wb"), lock=threading.Lock())
        try:
            hello = reader.read()
            assert isinstance(hello, dict) and hello.get("type") == protocol.HELLO
            writer.write(
                {
                    "type": protocol.HELLO_ACK,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "agent_pid": os.getpid(),
                }
            )
            while True:
                message = reader.read()
                if message is None:
                    break
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                request_id = message.get("request_id")
                if kind == protocol.OP and message.get("op") == "official_functions":
                    writer.write(
                        {
                            "type": protocol.RES_DATA,
                            "request_id": request_id,
                            "status": protocol.STATUS_OK,
                            "value": [],
                        }
                    )
                    continue
                if kind in {
                    protocol.X11_CLICK,
                    protocol.X11_KEY,
                    protocol.X11_CLOSE_WINDOW,
                    protocol.X11_TYPE_TEXT,
                    protocol.X11_SCROLL,
                    protocol.X11_DRAG,
                    protocol.X11_HOVER,
                    protocol.X11_ACTIVATE_WINDOW,
                }:
                    self.actions.append(message)
                    writer.write(
                        {
                            "type": protocol.RES_DATA,
                            "request_id": request_id,
                            "status": protocol.STATUS_OK,
                            "value": None,
                        }
                    )
                    continue
                if kind == protocol.X11_KEYMAP:
                    self.keymaps.append(message)
                    writer.write(
                        {
                            "type": protocol.RES_DATA,
                            "request_id": request_id,
                            "status": protocol.STATUS_OK,
                            "value": ["Escape", "Tab"],
                        }
                    )
                    continue
                if kind != protocol.X11_SCREENSHOT:
                    writer.write(
                        {
                            "type": protocol.ERROR,
                            "request_id": request_id,
                            "status": protocol.STATUS_ERROR,
                            "error": {
                                "code": "PROTOCOL_ERROR",
                                "message": f"unsupported message type: {kind}",
                            },
                        }
                    )
                    continue
                data = self.png
                writer.write(
                    {
                        "type": protocol.RES_BINARY_BEGIN,
                        "request_id": request_id,
                        "total": len(data),
                        "meta": self.meta,
                    }
                )
                writer.write(
                    protocol.BinaryFrame(
                        {
                            "type": protocol.RES_BINARY_CHUNK,
                            "request_id": request_id,
                            "seq": 0,
                        },
                        data[: len(data) // 2],
                    )
                )
                if self.mode == "drop_mid_stream":
                    conn.close()
                    return
                writer.write(
                    protocol.BinaryFrame(
                        {
                            "type": protocol.RES_BINARY_CHUNK,
                            "request_id": request_id,
                            "seq": 1,
                        },
                        data[len(data) // 2 :],
                    )
                )
                writer.write(
                    {
                        "type": protocol.RES_BINARY_END,
                        "request_id": request_id,
                        "status": protocol.STATUS_OK,
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
        except (OSError, protocol.WireError):
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()
            with contextlib.suppress(OSError):
                self.server.close()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.server.close()
        self.thread.join(timeout=1.0)


def _start_bridge(
    tmp_path: Path,
    agent_server: BridgeFakeAgent,
) -> tuple[PipeTransport, Path]:
    runtime = tmp_path / "runtime"
    log_dir = tmp_path / "bridge-logs"
    registry = runtime / "instances" / "ABCD2345.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "instance_id": "ABCD2345",
                "display": "ABCD-2345",
                "pid": os.getpid(),
                "ciw_pid": os.getpid(),
                "socket": agent_server.address,
                "state": "active",
                "start_time": time.time(),
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "skill_connect.bridge",
            "--runtime-dir",
            str(runtime),
            "--log-dir",
            str(log_dir),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return PipeTransport(proc), log_dir


def test_bridge_forwards_binary_screenshot_frames_and_clears_pending(
    tmp_path: Path,
) -> None:
    agent_server = BridgeFakeAgent("ok")
    transport, log_dir = _start_bridge(tmp_path, agent_server)
    client = Client._for_transport(transport)
    try:
        shot = client.x11("ABCD2345").screenshot(timeout=2.0)
        assert shot.png == agent_server.png
        assert shot.width == 10
        assert shot.height == 8
        assert shot.capture_rect == (1, 2, 10, 8)
    finally:
        client.close()
        agent_server.close()
    logs = list(log_dir.rglob("bridge-*.jsonl"))
    assert logs
    events = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    stops = [event for event in events if event.get("event") == "event_bridge_link_stop"]
    assert stops
    assert stops[-1]["pending"] == 0


def test_bridge_reports_instance_gone_when_agent_drops_mid_stream(
    tmp_path: Path,
) -> None:
    agent_server = BridgeFakeAgent("drop_mid_stream")
    transport, _ = _start_bridge(tmp_path, agent_server)
    client = Client._for_transport(transport)
    try:
        started = time.monotonic()
        with pytest.raises(InstanceGone):
            client.x11("ABCD2345").screenshot(timeout=5.0)
        assert time.monotonic() - started < 2.0
    finally:
        client.close()
        agent_server.close()


def test_bridge_forwards_x11_click_and_key_frames(tmp_path: Path) -> None:
    agent_server = BridgeFakeAgent("ok")
    transport, _ = _start_bridge(tmp_path, agent_server)
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("ABCD2345")
        x11.click(
            0x2E00008,
            10,
            20,
            expect_fingerprint="fp",
            timeout=2.0,
        )
        x11.key(
            0x2E00008,
            "Escape",
            expect_fingerprint="fp",
            timeout=2.0,
        )
        x11.close_window(
            0x2E00008,
            expect_fingerprint="fp",
            timeout=2.0,
        )
        assert [item["type"] for item in agent_server.actions] == [
            protocol.X11_CLICK,
            protocol.X11_KEY,
            protocol.X11_CLOSE_WINDOW,
        ]
        assert agent_server.actions[0]["x"] == 10
        assert agent_server.actions[0]["y"] == 20
        assert agent_server.actions[1]["key"] == "Escape"
        assert agent_server.actions[2]["window_id"] == 0x2E00008
        assert agent_server.actions[2]["expect_fingerprint"] == "fp"
    finally:
        client.close()
        agent_server.close()


def test_bridge_forwards_x11_keymap_query(tmp_path: Path) -> None:
    agent_server = BridgeFakeAgent("ok")
    transport, _ = _start_bridge(tmp_path, agent_server)
    client = Client._for_transport(transport)
    try:
        assert client.x11("ABCD2345").keys(timeout=2.0) == ("Escape", "Tab")
        assert len(agent_server.keymaps) == 1
        assert agent_server.keymaps[0]["instance"] == "ABCD-2345"
    finally:
        client.close()
        agent_server.close()


def test_bridge_forwards_x11_gesture_frames(tmp_path: Path) -> None:
    agent_server = BridgeFakeAgent("ok")
    transport, _ = _start_bridge(tmp_path, agent_server)
    client = Client._for_transport(transport)
    try:
        x11 = client.x11("ABCD2345")
        x11.key_active("Tab", modifiers=["shift"], timeout=2.0)
        x11.type_text("A\n", interval=0.0, timeout=2.0)
        x11.scroll(
            0x2E00008,
            10,
            20,
            direction="up",
            amount=2,
            expect_fingerprint="fp",
            timeout=2.0,
        )
        x11.drag(
            0x2E00008,
            (10, 20),
            (30, 40),
            steps=4,
            duration=0.0,
            expect_fingerprint="fp",
            timeout=2.0,
        )
        x11.hover(
            0x2E00008,
            10,
            20,
            duration=0.0,
            expect_fingerprint="fp",
            timeout=2.0,
        )
        x11.activate_window(0x2E00008, timeout=2.0)
        assert [item["type"] for item in agent_server.actions] == [
            protocol.X11_KEY,
            protocol.X11_TYPE_TEXT,
            protocol.X11_SCROLL,
            protocol.X11_DRAG,
            protocol.X11_HOVER,
            protocol.X11_ACTIVATE_WINDOW,
        ]
        assert "window_id" not in agent_server.actions[0]
        assert agent_server.actions[0]["modifiers"] == ["Shift_L"]
        assert agent_server.actions[1]["text"] == "A\n"
        assert agent_server.actions[2]["direction"] == "up"
        assert agent_server.actions[3]["start"] == [10, 20]
        assert agent_server.actions[4]["duration"] == 0.0
        assert agent_server.actions[5]["window_id"] == 0x2E00008
    finally:
        client.close()
        agent_server.close()
