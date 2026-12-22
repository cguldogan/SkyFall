"""Real-time WebSocket event pub/sub hub for Web UI and CLI subscribers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from cua_fleet.models import utc_now


class EventBus:
    """Broadcasts events with single-pass JSON serialization and ring-buffer backpressure."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._dict_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe_raw(self) -> asyncio.Queue[str]:
        """Subscribe to pre-serialized JSON frames (zero per-client re-encoding)."""
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe_raw(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Subscribe to decoded event dicts (used by in-process consumers & tests)."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._dict_subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._dict_subscribers.discard(queue)

    @staticmethod
    def _enqueue_ring(queue: asyncio.Queue[Any], item: Any) -> None:
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            # Drop the oldest buffered event instead of silently killing a live subscriber
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                pass

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self._subscribers and not self._dict_subscribers:
            return
        message = {
            "type": event_type,
            "timestamp": utc_now(),
            "payload": payload,
        }
        if self._subscribers:
            encoded = json.dumps(message, separators=(",", ":"))
            for queue in list(self._subscribers):
                self._enqueue_ring(queue, encoded)
        if self._dict_subscribers:
            for dqueue in list(self._dict_subscribers):
                self._enqueue_ring(dqueue, message)
