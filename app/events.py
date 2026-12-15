"""In-process async EventBus for Server-Sent Events (SSE) realtime updates."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator


class EventBus:
    """Lightweight non-blocking pub/sub hub for single-process FastAPI."""

    def __init__(self, max_queue_size: int = 500) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._seq: int = 0
        self._max_queue_size = max_queue_size

    def publish(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        payload = {"id": self._seq, "event": event, "data": data}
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
        return payload

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subs.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._subs.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)


bus = EventBus()
