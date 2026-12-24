"""Shared reader-thread plumbing for transports."""

from __future__ import annotations

import contextlib
import queue
import threading
from typing import IO, Any

from .. import protocol
from ..errors import TransportError, WireError


class ReaderPump:
    def __init__(self, stream: IO[bytes], *, magic: bool = False) -> None:
        self.reader = protocol.FrameReader(stream)
        self.magic = magic
        self.queue: queue.Queue[dict[str, Any] | protocol.BinaryFrame | None] = queue.Queue()
        # 按 request_id / arg_id 注册的回复队列；同一条连接上的多个请求各自收帧，
        # 避免一个等待方把另一个请求的应答取走丢弃。
        self.routes: dict[str, queue.Queue[Any]] = {}
        self._routes_lock = threading.Lock()
        # 默认队列只服务握手与无法路由的帧，保留少量即可，避免晚到回复无限堆积。
        self._default_limit = 64
        self.error: BaseException | None = None
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, name="frame-reader", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        try:
            if self.magic:
                self.reader.read_magic()
            while True:
                message = self.reader.read()
                if message is None:
                    break
                if not self._route(message):
                    self._put_default(message)
        except BaseException as exc:  # noqa: BLE001 - propagated to the caller
            self.error = exc
        finally:
            self.closed.set()
            with self._routes_lock:
                targets = list(self.routes.values())
            for target in targets:
                target.put(self.error)
            self._put_default(self.error)

    def expect(self, key: str) -> queue.Queue[Any]:
        """为指定 key 注册回复队列；已关闭时立刻投递结束标记。"""

        target: queue.Queue[Any] = queue.Queue()
        with self._routes_lock:
            self.routes[key] = target
        if self.closed.is_set():
            target.put(self.error)
        return target

    def release(self, key: str) -> None:
        with self._routes_lock:
            self.routes.pop(key, None)

    def _route(self, message: dict[str, Any] | protocol.BinaryFrame) -> bool:
        meta = message.meta if isinstance(message, protocol.BinaryFrame) else message
        key = meta.get("request_id") or meta.get("arg_id")
        if not key:
            return False
        with self._routes_lock:
            target = self.routes.get(str(key))
        if target is None:
            return False
        target.put(message)
        return True

    def _put_default(self, item: Any) -> None:
        if self.queue.qsize() >= self._default_limit:
            with contextlib.suppress(queue.Empty):
                self.queue.get_nowait()
        self.queue.put(item)

    def recv(self, timeout: float | None = None) -> dict[str, Any] | protocol.BinaryFrame | None:
        try:
            item = self.queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TransportError("timed out waiting for a frame") from exc
        if isinstance(item, BaseException):
            if isinstance(item, WireError):
                raise item
            raise TransportError(str(item)) from item
        if item is None:
            if self.error is not None:
                if isinstance(self.error, WireError):
                    raise self.error
                raise TransportError(str(self.error)) from self.error
            return None
        return item

    def join(self) -> None:
        self.thread.join(timeout=2.0)

    def close(self) -> None:
        """唤醒正在等待 recv 的调用方；底层流随后由 transport 关闭。"""

        self.closed.set()
        # 请求专属队列里的等待方也必须被唤醒，否则 close 后仍会等到超时。
        with self._routes_lock:
            targets = list(self.routes.values())
        for target in targets:
            target.put(self.error)
        self.queue.put(None)
