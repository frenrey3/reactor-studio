"""Thread-safe event bus and rolling telemetry buffer for SSE streaming."""

from __future__ import annotations

import collections
import queue
import threading
from datetime import datetime, timezone
from typing import Any


class EventBus:
    """Broadcasts structured studio events to connected SSE clients and keeps recent telemetry."""

    def __init__(self, max_telemetry: int = 160) -> None:
        self._lock = threading.RLock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._telemetry: collections.deque[dict[str, Any]] = collections.deque(maxlen=max_telemetry)
        self._seq = 0

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        subscriber: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=128)
        with self._lock:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(subscriber)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        envelope = {
            "type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "payload": payload,
        }
        with self._lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(envelope)
            except queue.Full:
                # Un cliente lento no debe bloquear al estudio: se descarta lo más viejo.
                try:
                    subscriber.get_nowait()
                    subscriber.put_nowait(envelope)
                except queue.Empty:
                    pass

    def emit_telemetry(self, level: str, source: str, message: str) -> dict[str, Any]:
        """Record a Mission Control telemetry log entry and broadcast it to subscribers."""
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "level": level.upper(),
                "source": source.upper(),
                "message": message,
            }
            self._telemetry.append(entry)
        self.publish("telemetry", entry)
        return entry

    def recent_telemetry(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._telemetry)
