from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncGenerator


class EventBus:
    """Lightweight in-process async pub/sub bus for SSE clients."""

    def __init__(self, max_queue_size: int = 200) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._max_queue_size = max_queue_size

    async def publish(self, event_type: str, data: dict[str, Any]) -> None:
        message = {
            "event": event_type,
            "data": data,
            "ts": time.time(),
        }
        stale: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                # Drop oldest message to avoid stalling slow clients
                try:
                    q.get_nowait()
                    q.put_nowait(message)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    stale.append(q)
        for q in stale:
            self._subscribers.discard(q)

    def publish_threadsafe(self, loop: asyncio.AbstractEventLoop, event_type: str, data: dict[str, Any]) -> None:
        if loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self.publish(event_type, data), loop)

    async def subscribe(self) -> AsyncGenerator[str, None]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        try:
            yield self._format_sse("connected", {"ok": True, "ts": time.time()})
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield self._format_sse(msg["event"], msg["data"])
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            self._subscribers.discard(queue)

    @staticmethod
    def _format_sse(event: str, data: dict[str, Any]) -> str:
        payload = json.dumps(data, ensure_ascii=False)
        return f"event: {event}\ndata: {payload}\n\n"
