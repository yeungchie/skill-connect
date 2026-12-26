"""Shared reply-routing helpers for fake transports."""

from __future__ import annotations

import queue
import threading
from typing import Any

from skill_connect import protocol


class RoutedReplies:
    """按 request_id / arg_id 分发回复，与 ReaderPump 的路由行为保持一致。"""

    def __init__(self) -> None:
        self._routes: dict[str, queue.Queue[Any]] = {}
        self._lock = threading.Lock()
        self.default: queue.Queue[Any] = queue.Queue()

    def expect(self, key: str) -> queue.Queue[Any]:
        target: queue.Queue[Any] = queue.Queue()
        with self._lock:
            self._routes[key] = target
        return target

    def release(self, key: str) -> None:
        with self._lock:
            self._routes.pop(key, None)

    def deliver(self, message: dict[str, Any] | protocol.BinaryFrame | None) -> None:
        key = None
        if message is not None:
            meta = protocol.frame_meta(message)
            key = meta.get("request_id") or meta.get("arg_id")
        target = None
        if key:
            with self._lock:
                target = self._routes.get(str(key))
        if target is not None:
            target.put(message)
        else:
            self.default.put(message)

    def close(self, error: BaseException | None = None) -> None:
        with self._lock:
            targets = list(self._routes.values())
        for target in targets:
            target.put(error)
        self.default.put(error)

    def recv(
        self,
        timeout: float | None = None,
    ) -> dict[str, Any] | protocol.BinaryFrame | None:
        try:
            item = self.default.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(item, BaseException):
            raise item
        return item
