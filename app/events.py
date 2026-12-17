"""In-process async EventBus for Server-Sent Events (SSE) realtime updates."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, AsyncIterator


class EventBus:
    """Lightweight non-blocking pub/sub hub for single-process FastAPI."""

    def __init__(self, max_queue_size: int = 500) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._seq: int = 0
        self._max_queue_size = max_queue_size
        self._buffer: deque[dict[str, Any]] = deque(maxlen=200)

    def publish(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        payload = {"id": self._seq, "event": event, "data": data}
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                loop.call_soon_threadsafe(self._deliver, payload)
                return payload
        self._deliver(payload)
        return payload

    def _deliver(self, payload: dict[str, Any]) -> None:
        self._buffer.append(payload)
        for queue in list(self._subs):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def subscribe(self, last_event_id: int = 0) -> AsyncIterator[dict[str, Any]]:
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subs.add(queue)
        try:
            if last_event_id > 0:
                for payload in list(self._buffer):
                    if payload["id"] > last_event_id:
                        yield payload
            while True:
                yield await queue.get()
        finally:
            self._subs.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)


bus = EventBus()
