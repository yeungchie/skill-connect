"""Shared reader-thread plumbing for transports."""

import queue
import threading
from typing import IO, Any

from .. import protocol
from ..errors import TransportError, WireError


class ReaderPump:
    def __init__(self, stream: IO[bytes], *, magic: bool = False) -> None:
        self.reader = protocol.FrameReader(stream)
        self.magic = magic
        self.queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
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
                self.queue.put(message)
        except BaseException as exc:  # noqa: BLE001 - propagated to the caller
            self.error = exc
        finally:
            self.closed.set()
            self.queue.put(None)

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            item = self.queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TransportError("timed out waiting for a frame") from exc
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
        self.queue.put(None)
