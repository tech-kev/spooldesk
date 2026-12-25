"""Einfacher In-Process-Event-Bus für Server-Sent Events."""

import asyncio
import json
import logging
from typing import Any

log = logging.getLogger(__name__)


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    @property
    def active(self) -> bool:
        """Hört gerade jemand zu (mindestens eine offene Seite)?"""
        return bool(self._subscribers)

    def publish(self, event: str, data: Any = None) -> None:
        message = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                log.debug("SSE-Queue voll, Event %s verworfen", event)
