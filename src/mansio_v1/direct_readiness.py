"""Readiness-off adapter for the factorial ``mansio_elastic_only`` arm.

It supplies only the minimal ``Readiness`` protocol required by
``ElasticScheduler``: no hub, no scanner thread, and no SQLite connection.
Workers still use the unchanged durable mailbox claim/ACK/release paths.  Each
subscription permits one immediate attempt, then sleeps a bounded poll interval
between attempts so empty polls do not spin on the event loop.
"""

from __future__ import annotations

import asyncio
import threading

from mansio_v1.readiness import WaitStatus


class DirectSubscription:
    def __init__(self, hub: DirectReadiness, agent_id: str, project_id: str) -> None:
        self.hub = hub
        self.agent_id = agent_id
        self.project_id = project_id
        self._first = True
        self._closed = False

    async def wait(self) -> WaitStatus:
        if self._closed:
            return WaitStatus.CLOSED
        if self._first:
            self._first = False
            return WaitStatus.READY
        if self.hub.poll_s > 0:
            await asyncio.sleep(self.hub.poll_s)
        return WaitStatus.CLOSED if self._closed else WaitStatus.READY

    def claim_finished(self, *, claimed: bool) -> None:
        # No shared hints: keep the bounded poll interval after every attempt.
        self._first = False


class DirectReadiness:
    """Minimal readiness implementation with no shared hub or scanner."""

    def __init__(self, poll_s: float = 0.02) -> None:
        if poll_s < 0:
            raise ValueError("poll_s must be nonnegative")
        self.poll_s = float(poll_s)
        self._closed = False
        self._lock = threading.Lock()
        self._subscriptions: list[DirectSubscription] = []

    def subscribe(self, agent_id: str, project_id: str) -> DirectSubscription:
        with self._lock:
            sub = DirectSubscription(self, agent_id, project_id)
            self._subscriptions.append(sub)
            return sub

    def notify(
        self, agent_id: str | None = None, project_id: str | None = None
    ) -> None:
        return None

    async def start(self) -> DirectReadiness:
        return self

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            for subscription in self._subscriptions:
                subscription._closed = True
            self._subscriptions.clear()

    def snapshot(self) -> dict[str, object]:
        return {"mode": "direct", "scans": 0, "scan_errors": 0, "poll_s": self.poll_s}


__all__ = ["DirectReadiness", "DirectSubscription"]
