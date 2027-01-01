from __future__ import annotations

import os
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from agent_support import wait_for_registry
from fakes.fake_ciw import FakeCiw

from skill_connect.agent import Agent
from skill_connect.agent.x11 import (
    CursorImage,
    RawWindow,
    X11Config,
    X11Image,
    X11Snapshot,
    window_fingerprint,
)
from skill_connect.client import Client
from skill_connect.errors import (
    ScreenshotTooLarge,
    X11ActionFailed,
    X11Busy,
    X11Disabled,
    X11FingerprintMismatch,
    X11InvalidPoint,
    X11NotActive,
    X11OwnershipMismatch,
    X11TargetGone,
    X11Timeout,
    X11Unavailable,
)


class FakeX11Backend:
    def __init__(
        self,
        snapshot: X11Snapshot,
        *,
        solid_rgb: tuple[int, int, int] | None = None,
        cursor_image: CursorImage | None = None,
    ) -> None:
        self.snapshot_value = snapshot
        self.closed = False
        self.image_rects: list[tuple[int, int, int, int]] = []
        self.clicks: list[tuple[int, int, str]] = []
        self.keys: list[str] = []
        self.click_options: list[dict[str, Any]] = []
        self.key_options: list[dict[str, Any]] = []
        self.type_calls: list[tuple[str, float]] = []
        self.scrolls: list[tuple[int, int, str, int]] = []
        self.drags: list[dict[str, Any]] = []
        self.hovers: list[tuple[int, int, float]] = []
        self.activated: list[int] = []
        self.close_requests: list[int] = []
        self.snapshot_calls = 0
        self.solid_rgb = solid_rgb
        self.cursor_image = cursor_image
        self.available_keys: tuple[str, ...] = ("Escape", "Tab", "Return", "a")

    def snapshot(self) -> X11Snapshot:
        self.snapshot_calls += 1
        return self.snapshot_value

    def get_image(self, x: int, y: int, width: int, height: int) -> X11Image:
        self.image_rects.append((x, y, width, height))
        if self.solid_rgb is not None:
            return X11Image(width, height, bytes(self.solid_rgb) * (width * height))
        pixels = bytearray()
        for yy in range(y, y + height):
            for xx in range(x, x + width):
                pixels.extend((xx % 256, yy % 256, (xx + yy) % 256))
        return X11Image(width, height, bytes(pixels))

    def cursor(self) -> CursorImage | None:
        return self.cursor_image

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        *,
        clicks: int = 1,
        interval: float = 0.1,
        modifiers: tuple[str, ...] = (),
    ) -> None:
        self.clicks.append((x, y, button))
        self.click_options.append(
            {
                "clicks": clicks,
                "interval": interval,
                "modifiers": tuple(modifiers),
            }
        )

    def key(self, name: str, *, modifiers: tuple[str, ...] = ()) -> None:
        self.keys.append(name)
        self.key_options.append({"modifiers": tuple(modifiers)})

    def type_text(self, text: str, *, interval: float = 0.01) -> None:
        self.type_calls.append((text, interval))

    def scroll(self, x: int, y: int, direction: str, amount: int) -> None:
        self.scrolls.append((x, y, direction, amount))

    def drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str,
        steps: int,
        duration: float,
    ) -> None:
        self.drags.append(
            {
                "start": (start_x, start_y),
                "end": (end_x, end_y),
                "button": button,
                "steps": steps,
                "duration": duration,
            }
        )

    def hover(self, x: int, y: int, *, duration: float) -> None:
        self.hovers.append((x, y, duration))

    def activate_window(self, window_id: int) -> None:
        self.activated.append(window_id)

    def request_close(self, window_id: int) -> None:
        self.close_requests.append(window_id)

    def keymap(self) -> tuple[str, ...]:
        return self.available_keys

    def close(self) -> None:
        self.closed = True


def _window(
    window_id: int,
    *,
    pid: int | None,
    resource_base: int | None = None,
    rect: tuple[int, int, int, int] = (10, 20, 100, 80),
    frame_rect: tuple[int, int, int, int] | None = None,
    frame_window_id: int | None = None,
    title: str = "window",
    states: tuple[str, ...] = (),
    window_types: tuple[str, ...] = ("NORMAL",),
    viewable: bool = True,
    protocols: tuple[str, ...] = (),
) -> RawWindow:
    return RawWindow(
        window_id=window_id,
        frame_window_id=frame_window_id,
        title=title,
        wm_class=("virtuoso", "virtuoso"),
        pid=pid,
        client_rect=rect,
        frame_rect=frame_rect or rect,
        window_types=window_types,
        states=states,
        transient_for=None,
        resource_base=resource_base,
        viewable=viewable,
        protocols=protocols,
    )


def _start_agent(
    runtime: Path,
    code: str,
    backend: FakeX11Backend,
    *,
    config: X11Config | None = None,
) -> tuple[Agent, FakeCiw]:
    effective_config = config if config is not None else X11Config(actions_enabled=True)
    ciw_read, agent_write = os.pipe()
    agent_read, ciw_write = os.pipe()
    ciw = FakeCiw(os.fdopen(ciw_read, "rb", 0), os.fdopen(ciw_write, "wb", 0))
    ciw.start()
    agent = Agent(
        stdin=os.fdopen(agent_read, "rb", 0),
        stdout=os.fdopen(agent_write, "wb", 0),
        runtime=runtime,
        transport="tcp",
        code=code,
        ciw_pid=os.getpid(),
        log_dir=str(runtime / "logs"),
        x11_backend_factory=lambda: backend,
        x11_config=effective_config,
    )
    threading.Thread(target=agent.start, daemon=True).start()
    wait_for_registry(runtime, code)
    return agent, ciw


def _decode_png_rgb(data: bytes) -> tuple[int, int, bytes]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = 0
    compressed = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height = struct.unpack(">II", payload[:8])
        elif tag == b"IDAT":
            compressed.extend(payload)
    raw = zlib.decompress(bytes(compressed))
    stride = width * 3
    rgb = bytearray()
    offset = 0
    for _ in range(height):
        assert raw[offset] == 0
        offset += 1
        rgb.extend(raw[offset : offset + stride])
        offset += stride
    return width, height, bytes(rgb)


def test_agent_diagnose_filters_owned_top_level_windows_without_ciw_ping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=1680,
        screen_height=1050,
        active_window_id=0x2E001D3,
        focused_window_id=0x2E001D3,
        windows=(
            _window(
                0x2E001D3,
                pid=pid,
                resource_base=0x2E00000,
                rect=(443, 830, 204, 82),
                frame_rect=(440, 801, 210, 114),
                frame_window_id=0xDCF630,
                title="q",
                states=("MODAL", "FOCUSED"),
                window_types=("DIALOG",),
            ),
            # 缺少 PID 时，同一客户端资源前缀的可见窗口仍属于当前 CIW。
            _window(
                0x2E001D4,
                pid=None,
                resource_base=0x2E00000,
                rect=(100, 100, 50, 40),
                title="fallback",
            ),
            # 明确属于其它进程的窗口不能纳入。
            _window(
                0x3A00001,
                pid=pid + 12345,
                resource_base=0x3A00000,
                rect=(0, 0, 300, 200),
                title="other",
            ),
            # 1x1 辅助窗口应被忽略。
            _window(
                0x2E001D5,
                pid=pid,
                resource_base=0x2E00000,
                rect=(0, 0, 1, 1),
                title="helper",
            ),
            # 不可见窗口应被忽略。
            _window(
                0x2E001D6,
                pid=pid,
                resource_base=0x2E00000,
                rect=(0, 0, 80, 60),
                title="hidden",
                viewable=False,
            ),
        ),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        diagnosis = x11.diagnose(timeout=2.0)
        assert diagnosis.x11_state == "ok"
        assert diagnosis.display == ":99"
        assert diagnosis.active_window_id == 0x2E001D3
        assert diagnosis.focused_window_id == 0x2E001D3
        assert {window.window_id for window in diagnosis.windows} == {
            0x2E001D3,
            0x2E001D4,
        }
        modal = next(w for w in diagnosis.windows if w.window_id == 0x2E001D3)
        assert modal.title == "q"
        assert modal.states == ("MODAL", "FOCUSED")
        assert modal.modal is True
        assert modal.active is True
        assert modal.focused is True
        assert modal.client_rect == (443, 830, 204, 82)
        assert modal.frame_rect == (440, 801, 210, 114)
        assert diagnosis.hint == "suspected_modal_dialog"
        # 诊断不能向 CIW 发 PING 或 EXEC。
        assert not any(line.startswith("PING") for line in ciw.lines)
        assert not any(line.startswith("EXEC") for line in ciw.lines)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_diagnose_bypasses_blocked_exec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=1680,
        screen_height=1050,
        windows=(_window(0x2E00008, pid=pid, title="main"),),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def hang_exec() -> None:
            try:
                instance.exec("hang", timeout=5.0)
            except BaseException as exc:  # noqa: BLE001 - test thread must return real failures
                errors.append(exc)

        worker = threading.Thread(target=hang_exec, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending

        started = time.monotonic()
        diagnosis = x11.diagnose(timeout=2.0)
        elapsed = time.monotonic() - started
        assert elapsed < 0.5
        assert diagnosis.x11_state == "ok"
        assert diagnosis.running_request is not None
        assert diagnosis.hint == "operation_in_progress"
        assert diagnosis.queue_depth >= 0
        assert not any(line.startswith("PING") for line in ciw.lines)
    finally:
        client.close()
        worker.join(timeout=2.0)
        agent._cleanup()
        ciw.stop()
    assert errors


def test_lazy_init_and_client_x11_work_while_ciw_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=1680,
        screen_height=1050,
        windows=(_window(0x2E00008, pid=pid, title="main"),),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    x11_client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    worker: threading.Thread | None = None
    try:
        instance = client.instance("AAAA0001")

        def hang_exec() -> None:
            try:
                instance.exec("hang", timeout=5.0)
            except BaseException as exc:  # noqa: BLE001 - test thread must return real failures
                errors.append(exc)

        worker = threading.Thread(target=hang_exec, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        before = sum('"op":"official_functions"' in line for line in ciw.lines)

        started = time.monotonic()
        lazy_instance = x11_client.instance("AAAA0001", lazy_init=True)
        assert time.monotonic() - started < 0.5
        assert lazy_instance._official_functions is None
        assert x11_client.active_instances == (lazy_instance,)
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == before

        x11 = x11_client.x11("AAAA0001")
        assert x11_client.active_instances == (lazy_instance,)
        started = time.monotonic()
        diagnosis = x11.diagnose(timeout=2.0)
        assert time.monotonic() - started < 0.5
        assert diagnosis.x11_state == "ok"
        assert diagnosis.running_request is not None
        assert diagnosis.hint == "operation_in_progress"
    finally:
        x11_client.close()
        client.close()
        if worker is not None:
            worker.join(timeout=2.0)
        agent._cleanup()
        ciw.stop()
    assert errors


def test_agent_diagnose_bypasses_blocked_namespace_op(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=1680,
        screen_height=1050,
        windows=(_window(0x2E00008, pid=pid, title="main"),),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    ciw.slow_delay = 1.0
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def slow_op() -> None:
            try:
                instance.namespace().func.slow()
            except BaseException as exc:  # noqa: BLE001 - test thread must return real failures
                errors.append(exc)

        worker = threading.Thread(target=slow_op, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not any(line.startswith("OP ") and "call_func" in line for line in ciw.lines):
            if time.monotonic() > deadline:
                raise AssertionError("OP did not reach FakeCiw")
            time.sleep(0.01)

        started = time.monotonic()
        diagnosis = x11.diagnose(timeout=2.0)
        elapsed = time.monotonic() - started
        assert elapsed < 0.5
        assert diagnosis.x11_state == "ok"
        assert diagnosis.running_request is not None
        assert diagnosis.hint == "operation_in_progress"
        assert not any(line.startswith("PING") for line in ciw.lines)
        worker.join(2.0)
        assert errors == []
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_diagnose_without_display_returns_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    snapshot = X11Snapshot(screen_width=1680, screen_height=1050, windows=())
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        diagnosis = x11.diagnose(timeout=2.0)
        assert diagnosis.x11_state == "unavailable"
        assert diagnosis.display is None
        assert diagnosis.x11_error is not None
        assert "DISPLAY" in diagnosis.x11_error
        assert diagnosis.windows == ()
        assert diagnosis.active_window_id is None
        assert diagnosis.focused_window_id is None
        assert backend.snapshot_calls == 0
        with pytest.raises(X11Unavailable):
            x11.screenshot(scope="screen", timeout=2.0)
        assert backend.snapshot_calls == 0
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_keys_while_ciw_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    backend.available_keys = ("Escape", "Tab", "Return", "Left", "a")
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    worker: threading.Thread | None = None
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def hang_exec() -> None:
            try:
                instance.exec("hang", timeout=5.0)
            except BaseException as exc:  # noqa: BLE001 - test thread reports failure
                errors.append(exc)

        worker = threading.Thread(target=hang_exec, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        started = time.monotonic()
        assert x11.keys(timeout=2.0) == ("Escape", "Tab", "Return", "Left", "a")
        assert time.monotonic() - started < 0.5
        assert not any(line.startswith("PING") for line in ciw.lines)
    finally:
        client.close()
        if worker is not None:
            worker.join(timeout=2.0)
        agent._cleanup()
        ciw.stop()
    assert errors


def test_client_x11_keys_without_display_returns_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        with pytest.raises(X11Unavailable):
            client.x11("AAAA0001").keys(timeout=2.0)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_crops_and_encodes_png(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        windows=(
            _window(
                0x2E00008,
                pid=pid,
                rect=(10, 20, 30, 20),
                frame_rect=(8, 18, 34, 24),
                frame_window_id=0xDC0001,
                title="main",
            ),
        ),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        shot = x11.screenshot(
            scope="content",
            margin=2,
            include_cursor=False,
            timeout=2.0,
        )
        assert shot.width == 34
        assert shot.height == 24
        assert shot.capture_rect == (8, 18, 34, 24)
        assert shot.window_id == 0x2E00008
        assert shot.frame_window_id == 0xDC0001
        assert shot.client_rect == (10, 20, 30, 20)
        assert shot.frame_rect == (8, 18, 34, 24)
        assert shot.cursor_position is None
        assert backend.image_rects == [(8, 18, 34, 24)]
        width, height, rgb = _decode_png_rgb(shot.png)
        assert (width, height) == (34, 24)
        assert rgb[:3] == bytes((8, 18, 26))
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_selection_scope_and_ownership_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        active_window_id=0x2E00009,
        focused_window_id=0x2E00009,
        windows=(
            _window(
                0x2E00008,
                pid=pid,
                rect=(20, 20, 30, 20),
                frame_rect=(18, 18, 34, 24),
                frame_window_id=0xDC0001,
                title="main",
            ),
            _window(
                0x2E00009,
                pid=pid,
                rect=(50, 40, 20, 10),
                frame_rect=(48, 38, 24, 14),
                frame_window_id=0xDC0002,
                title="dialog",
                states=("MODAL",),
                window_types=("DIALOG",),
            ),
            _window(
                0x3A00001,
                pid=pid + 12345,
                rect=(0, 0, 50, 50),
                title="other",
            ),
        ),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        default_shot = x11.screenshot(include_cursor=False, timeout=2.0)
        assert default_shot.window_id == 0x2E00009
        assert default_shot.frame_window_id == 0xDC0002
        assert default_shot.capture_rect == (48, 38, 24, 14)

        content = x11.screenshot(
            scope="content",
            window_id=0x2E00008,
            include_cursor=False,
            timeout=2.0,
        )
        assert content.window_id == 0x2E00008
        assert content.capture_rect == (20, 20, 30, 20)
        assert content.client_rect == (20, 20, 30, 20)

        screen = x11.screenshot(
            scope="screen",
            include_cursor=False,
            timeout=2.0,
        )
        assert screen.capture_rect == (0, 0, 100, 80)
        assert screen.window_id is None
        assert screen.frame_window_id is None
        assert screen.client_rect is None
        assert screen.frame_rect is None

        with pytest.raises(X11OwnershipMismatch):
            x11.screenshot(window_id=0x3A00001, include_cursor=False, timeout=2.0)
        with pytest.raises(X11TargetGone):
            x11.screenshot(window_id=0xDEADBEEF, include_cursor=False, timeout=2.0)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_margin_is_clipped_to_screen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        windows=(
            _window(
                0x2E00008,
                pid=pid,
                rect=(2, 3, 20, 10),
                frame_rect=(2, 3, 20, 10),
            ),
        ),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        shot = client.x11("AAAA0001").screenshot(
            scope="content",
            margin=5,
            include_cursor=False,
            timeout=2.0,
        )
        assert shot.capture_rect == (0, 0, 27, 18)
        assert backend.image_rects == [(0, 0, 27, 18)]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


@pytest.mark.parametrize(
    ("config", "scope", "error_type"),
    [
        (X11Config(max_pixels=10), "window", ScreenshotTooLarge),
        (X11Config(max_bytes=10), "window", ScreenshotTooLarge),
        (X11Config(screen_scope_enabled=False), "screen", X11Disabled),
    ],
)
def test_agent_screenshot_config_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: X11Config,
    scope: str,
    error_type: type[BaseException],
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        windows=(_window(0x2E00008, pid=pid, rect=(0, 0, 20, 10)),),
    )
    backend = FakeX11Backend(snapshot, solid_rgb=(10, 20, 30))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend, config=config)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        with pytest.raises(error_type):
            x11.screenshot(scope=scope, include_cursor=False, timeout=2.0)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_disabled_still_allows_diagnose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        windows=(_window(0x2E00008, pid=pid),),
    )
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(
        tmp_path,
        "AAAA0001",
        backend,
        config=X11Config(screenshot_enabled=False),
    )
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        assert x11.diagnose(timeout=2.0).x11_state == "ok"
        with pytest.raises(X11Disabled):
            x11.screenshot(include_cursor=False, timeout=2.0)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_cursor_composition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = X11Snapshot(
        screen_width=100,
        screen_height=80,
        windows=(_window(0x2E00008, pid=pid, rect=(0, 0, 10, 10)),),
    )
    cursor = CursorImage(
        x=5,
        y=5,
        xhot=1,
        yhot=1,
        width=2,
        height=1,
        argb=bytes([255, 200, 100, 50, 128, 100, 50, 25]),
    )
    backend = FakeX11Backend(
        snapshot,
        solid_rgb=(10, 20, 30),
        cursor_image=cursor,
    )
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        with_cursor = x11.screenshot(include_cursor=True, timeout=2.0)
        assert with_cursor.cursor_position == (5, 5)
        _, _, rgb = _decode_png_rgb(with_cursor.png)
        opaque = (4 * 10 + 4) * 3
        blended = (4 * 10 + 5) * 3
        assert rgb[opaque : opaque + 3] == bytes((200, 100, 50))
        assert rgb[blended : blended + 3] == bytes((105, 60, 40))

        without_cursor = x11.screenshot(include_cursor=False, timeout=2.0)
        assert without_cursor.cursor_position is None
        _, _, plain = _decode_png_rgb(without_cursor.png)
        assert plain[opaque : opaque + 3] == bytes((10, 20, 30))
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_diagnose_reports_x11_error_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")

    class ExplodingBackend(FakeX11Backend):
        def snapshot(self) -> X11Snapshot:
            raise RuntimeError("boom")

    backend = ExplodingBackend(X11Snapshot(screen_width=100, screen_height=80, windows=()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        diagnosis = client.x11("AAAA0001").diagnose(timeout=2.0)
        assert diagnosis.x11_state == "error"
        assert diagnosis.x11_error is not None
        assert "boom" in diagnosis.x11_error
        assert diagnosis.windows == ()
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_agent_screenshot_queue_full_returns_x11_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()

    class BlockingBackend(FakeX11Backend):
        def __init__(self, snapshot: X11Snapshot) -> None:
            super().__init__(snapshot, solid_rgb=(10, 20, 30))
            self.entered = threading.Event()
            self.release = threading.Event()

        def snapshot(self) -> X11Snapshot:
            self.entered.set()
            self.release.wait(3.0)
            return super().snapshot()

    backend = BlockingBackend(
        X11Snapshot(
            screen_width=100,
            screen_height=80,
            windows=(_window(0x2E00008, pid=pid, rect=(0, 0, 10, 10)),),
        )
    )
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    results: list[object] = []
    errors: list[BaseException] = []
    try:
        x11 = client.x11("AAAA0001")
        barrier = threading.Barrier(10)

        def capture() -> None:
            barrier.wait()
            try:
                results.append(x11.screenshot(include_cursor=False, timeout=4.0))
            except BaseException as exc:  # noqa: BLE001 - test thread returns real failures
                errors.append(exc)

        threads = [threading.Thread(target=capture, daemon=True) for _ in range(10)]
        for thread in threads:
            thread.start()
        assert backend.entered.wait(2.0)
        deadline = time.monotonic() + 2.0
        while not any(isinstance(exc, X11Busy) for exc in errors):
            if time.monotonic() > deadline:
                break
            time.sleep(0.01)
        backend.release.set()
        for thread in threads:
            thread.join(3.0)
        assert any(isinstance(exc, X11Busy) for exc in errors)
        assert len(results) + len(errors) == 10
    finally:
        backend.release.set()
        client.close()
        agent._cleanup()
        ciw.stop()


def _action_snapshot(
    pid: int,
    *,
    active: int | None = 0x2E00008,
    focused: int | None = 0x2E00008,
    protocols: tuple[str, ...] = ("WM_DELETE_WINDOW",),
) -> X11Snapshot:
    return X11Snapshot(
        screen_width=100,
        screen_height=80,
        active_window_id=active,
        focused_window_id=focused,
        windows=(
            _window(
                0x2E00008,
                pid=pid,
                rect=(20, 20, 30, 20),
                frame_rect=(18, 18, 34, 24),
                frame_window_id=0xDC0001,
                title="dialog",
                states=("MODAL",),
                window_types=("DIALOG",),
                protocols=protocols,
            ),
        ),
    )


def test_window_fingerprint_is_stable_and_sensitive_to_changes() -> None:
    original = _window(
        0x2E00008,
        pid=1001,
        rect=(20, 20, 30, 20),
        states=("MODAL",),
    )
    fingerprint = window_fingerprint(original)
    assert len(fingerprint) == 16
    assert window_fingerprint(original) == fingerprint
    assert (
        window_fingerprint(
            _window(
                0x2E00008,
                pid=1001,
                rect=(20, 20, 30, 20),
                states=("MODAL",),
                title="changed",
            )
        )
        != fingerprint
    )
    assert window_fingerprint(_window(0x2E00008, pid=1001, rect=(21, 20, 30, 20))) != fingerprint
    assert (
        window_fingerprint(
            _window(
                0x2E00008,
                pid=1001,
                rect=(20, 20, 30, 20),
                states=("MODAL",),
                protocols=("WM_DELETE_WINDOW",),
            )
        )
        != fingerprint
    )
    assert (
        window_fingerprint(
            _window(
                0x2E00008,
                pid=1001,
                rect=(20, 20, 30, 20),
                states=("MODAL",),
                viewable=False,
            )
        )
        != fingerprint
    )


def test_client_x11_click_and_key_inject_single_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        assert dialog.fingerprint

        shot = x11.screenshot(
            scope="content",
            window_id=dialog.window_id,
            include_cursor=False,
            timeout=2.0,
        )
        assert shot.window_fingerprint == dialog.fingerprint

        x11.click(
            dialog,
            25,
            30,
            button="left",
            timeout=2.0,
        )
        x11.click(
            dialog.window_id,
            30,
            32,
            button="right",
            expect_fingerprint=dialog.fingerprint,
            timeout=2.0,
        )
        x11.key(
            dialog,
            "Escape",
            timeout=2.0,
        )
        assert backend.clicks == [
            (25, 30, "left"),
            (30, 32, "right"),
        ]
        assert backend.keys == ["Escape"]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_gestures_forward_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]

        x11.click(
            dialog,
            25,
            30,
            clicks=2,
            interval=0.2,
            modifiers=("ctrl", "Shift"),
            timeout=2.0,
        )
        x11.key(dialog, "Tab", modifiers=["shift"], timeout=2.0)
        x11.key_active("a", modifiers=["alt", "meta"], timeout=2.0)
        x11.type_text("Hi!\n\t\b", interval=0.0, timeout=2.0)
        x11.scroll(dialog, 25, 30, direction="up", amount=2, timeout=2.0)
        x11.drag(
            dialog,
            (25, 30),
            (70, 75),
            button="middle",
            steps=4,
            duration=0.0,
            timeout=2.0,
        )
        x11.hover(dialog, 25, 30, duration=0.0, timeout=2.0)
        x11.activate_window(dialog, timeout=2.0)

        assert backend.clicks == [(25, 30, "left")]
        assert backend.click_options == [
            {
                "clicks": 2,
                "interval": 0.2,
                "modifiers": ("Control_L", "Shift_L"),
            }
        ]
        assert backend.keys == ["Tab", "a"]
        assert backend.key_options == [
            {"modifiers": ("Shift_L",)},
            {"modifiers": ("Alt_L", "Meta_L")},
        ]
        assert backend.type_calls == [("Hi!\n\t\b", 0.0)]
        assert backend.scrolls == [(25, 30, "up", 2)]
        assert backend.drags == [
            {
                "start": (25, 30),
                "end": (70, 75),
                "button": "middle",
                "steps": 4,
                "duration": 0.0,
            }
        ]
        assert backend.hovers == [(25, 30, 0.0)]
        assert backend.activated == [dialog.window_id]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_gestures_validate_focus_points_and_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = _action_snapshot(pid)
    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]

        with pytest.raises(X11InvalidPoint):
            x11.scroll(dialog, 2, 2, timeout=2.0)
        with pytest.raises(X11InvalidPoint):
            x11.hover(dialog, 2, 2, timeout=2.0)
        with pytest.raises(X11InvalidPoint):
            x11.drag(dialog, (2, 2), (70, 75), duration=0.0, timeout=2.0)
        with pytest.raises(X11InvalidPoint):
            x11.drag(dialog, (25, 30), (100, 75), duration=0.0, timeout=2.0)
        assert backend.scrolls == []
        assert backend.hovers == []
        assert backend.drags == []

        backend.snapshot_value = _action_snapshot(pid, active=None, focused=None)
        with pytest.raises(X11NotActive):
            x11.key_active("a", timeout=2.0)
        with pytest.raises(X11NotActive):
            x11.type_text("a", timeout=2.0)
        with pytest.raises(X11NotActive):
            x11.scroll(dialog, 25, 30, timeout=2.0)
        assert backend.keys == []
        assert backend.type_calls == []
        x11.activate_window(dialog, timeout=2.0)
        assert backend.activated == [dialog.window_id]

        foreign = _window(0x3A00001, pid=pid + 12345, rect=(0, 0, 50, 50))
        backend.snapshot_value = X11Snapshot(
            screen_width=100,
            screen_height=80,
            active_window_id=0x3A00001,
            focused_window_id=0x3A00001,
            windows=(foreign,),
        )
        with pytest.raises(X11NotActive):
            x11.key_active("a", timeout=2.0)
        with pytest.raises(X11OwnershipMismatch):
            x11.activate_window(foreign.window_id, timeout=2.0)
        with pytest.raises(X11TargetGone):
            x11.activate_window(0xDEADBEEF, timeout=2.0)
        assert backend.keys == []
        assert backend.activated == [dialog.window_id]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_gestures_reject_plan_exceeding_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        with pytest.raises(X11Timeout):
            x11.click(
                dialog,
                25,
                30,
                clicks=3,
                interval=2.0,
                timeout=1.0,
            )
        with pytest.raises(X11Timeout):
            x11.type_text("abc", interval=2.0, timeout=1.0)
        with pytest.raises(X11Timeout):
            x11.drag(
                dialog,
                (25, 30),
                (70, 75),
                duration=2.0,
                timeout=1.0,
            )
        with pytest.raises(X11Timeout):
            x11.hover(dialog, 25, 30, duration=2.0, timeout=1.0)
        assert backend.clicks == []
        assert backend.type_calls == []
        assert backend.drags == []
        assert backend.hovers == []
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_action_rejects_stale_or_invalid_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    backend = FakeX11Backend(_action_snapshot(pid))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        fingerprint = dialog.fingerprint

        with pytest.raises(X11FingerprintMismatch):
            x11.click(
                dialog.window_id,
                25,
                30,
                expect_fingerprint="stale",
                timeout=2.0,
            )
        with pytest.raises(X11InvalidPoint):
            x11.click(
                dialog.window_id,
                2,
                2,
                expect_fingerprint=fingerprint,
                timeout=2.0,
            )
        with pytest.raises(X11TargetGone):
            x11.click(
                0xDEADBEEF,
                25,
                30,
                expect_fingerprint=fingerprint,
                timeout=2.0,
            )

        foreign = _window(0x3A00001, pid=pid + 12345, rect=(0, 0, 50, 50))
        backend.snapshot_value = X11Snapshot(
            screen_width=100,
            screen_height=80,
            active_window_id=0x3A00001,
            focused_window_id=0x3A00001,
            windows=(*_action_snapshot(pid).windows, foreign),
        )
        with pytest.raises(X11OwnershipMismatch):
            x11.click(
                foreign.window_id,
                10,
                10,
                expect_fingerprint=window_fingerprint(foreign),
                timeout=2.0,
            )

        backend.snapshot_value = _action_snapshot(pid, active=None, focused=None)
        with pytest.raises(X11NotActive):
            x11.click(
                dialog.window_id,
                25,
                30,
                expect_fingerprint=fingerprint,
                timeout=2.0,
            )
        with pytest.raises(X11NotActive):
            x11.key(
                dialog.window_id,
                "Escape",
                expect_fingerprint=fingerprint,
                timeout=2.0,
            )
        assert backend.clicks == []
        assert backend.keys == []
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_close_window_sends_protocol_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid(), active=None, focused=None))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        assert dialog.protocols == ("WM_DELETE_WINDOW",)

        with pytest.raises(X11FingerprintMismatch):
            x11.close_window(
                dialog.window_id,
                expect_fingerprint="stale",
                timeout=2.0,
            )
        assert backend.close_requests == []

        x11.close_window(dialog, timeout=2.0)
        assert backend.close_requests == [dialog.window_id]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_close_window_requires_wm_delete_protocol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid(), protocols=()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        assert dialog.protocols == ()
        with pytest.raises(X11ActionFailed):
            x11.close_window(
                dialog.window_id,
                expect_fingerprint=dialog.fingerprint,
                timeout=2.0,
            )
        assert backend.close_requests == []
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_actions_disabled_and_failure_not_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    pid = os.getpid()
    snapshot = _action_snapshot(pid)

    backend = FakeX11Backend(snapshot)
    agent, ciw = _start_agent(
        tmp_path,
        "AAAA0001",
        backend,
        config=X11Config(),
    )
    client = Client.local(runtime=tmp_path)
    try:
        x11 = client.x11("AAAA0001")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        with pytest.raises(X11Disabled):
            x11.click(
                dialog.window_id,
                25,
                30,
                expect_fingerprint=dialog.fingerprint,
                timeout=2.0,
            )
        with pytest.raises(X11Disabled):
            x11.close_window(
                dialog.window_id,
                expect_fingerprint=dialog.fingerprint,
                timeout=2.0,
            )
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()

    failing = FakeX11Backend(snapshot)
    calls = []

    def fail_click(x: int, y: int, button: str = "left", **kwargs: Any) -> None:
        calls.append((x, y, button))
        raise X11ActionFailed("injected failure")

    failing.click = fail_click  # type: ignore[method-assign]
    runtime = tmp_path / "failure"
    agent, ciw = _start_agent(runtime, "AAAA0002", failing)
    client = Client.local(runtime=runtime)
    try:
        x11 = client.x11("AAAA0002")
        dialog = x11.diagnose(timeout=2.0).windows[0]
        with pytest.raises(X11ActionFailed):
            x11.click(
                dialog.window_id,
                25,
                30,
                expect_fingerprint=dialog.fingerprint,
                timeout=2.0,
            )
        assert calls == [(25, 30, "left")]
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_click_while_ciw_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    worker: threading.Thread | None = None
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def hang_exec() -> None:
            try:
                instance.exec("hang", timeout=5.0)
            except BaseException as exc:  # noqa: BLE001 - test thread reports failure
                errors.append(exc)

        worker = threading.Thread(target=hang_exec, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending

        dialog = x11.diagnose(timeout=2.0).windows[0]
        started = time.monotonic()
        x11.click(
            dialog.window_id,
            25,
            30,
            expect_fingerprint=dialog.fingerprint,
            timeout=2.0,
        )
        assert time.monotonic() - started < 0.5
        assert backend.clicks == [(25, 30, "left")]
    finally:
        client.close()
        if worker is not None:
            worker.join(timeout=2.0)
        agent._cleanup()
        ciw.stop()
    assert errors


def test_submit_job_blocks_while_x11_action_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    client = Client.local(runtime=tmp_path)
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def script():
            first = instance.exec("hang")
            second = instance.exec("5 + 6")
            return first.value, second.value

        job = client.submit(script)
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        assert job.wait(0) is False

        dialog = x11.diagnose(timeout=2.0).windows[0]
        x11.click(
            dialog.window_id,
            25,
            30,
            expect_fingerprint=dialog.fingerprint,
            timeout=2.0,
        )
        assert backend.clicks == [(25, 30, "left")]

        request_id = next(iter(ciw.pending))
        ciw.respond_late(request_id, 42)
        assert job.result(timeout=2.0) == (42, 11)
    finally:
        client.close()
        agent._cleanup()
        ciw.stop()


def test_client_x11_click_while_namespace_op_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPLAY", ":99")
    backend = FakeX11Backend(_action_snapshot(os.getpid()))
    agent, ciw = _start_agent(tmp_path, "AAAA0001", backend)
    ciw.slow_delay = 1.0
    client = Client.local(runtime=tmp_path)
    errors: list[BaseException] = []
    worker: threading.Thread | None = None
    try:
        instance = client.instance("AAAA0001")
        x11 = client.x11("AAAA0001")

        def slow_op() -> None:
            try:
                instance.namespace().func.slow()
            except BaseException as exc:  # noqa: BLE001 - test thread reports failure
                errors.append(exc)

        worker = threading.Thread(target=slow_op, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not any(line.startswith("OP ") and "call_func" in line for line in ciw.lines):
            if time.monotonic() > deadline:
                raise AssertionError("OP did not reach FakeCiw")
            time.sleep(0.01)

        dialog = x11.diagnose(timeout=2.0).windows[0]
        started = time.monotonic()
        x11.click(
            dialog.window_id,
            25,
            30,
            expect_fingerprint=dialog.fingerprint,
            timeout=2.0,
        )
        assert time.monotonic() - started < 0.5
        assert backend.clicks == [(25, 30, "left")]
        worker.join(2.0)
        assert errors == []
    finally:
        client.close()
        if worker is not None:
            worker.join(timeout=2.0)
        agent._cleanup()
        ciw.stop()
