"""InferenceGate: in-process bound on concurrent model calls, distinct from the number of agent identities.

The cross-process limiter (hard cap) is applied by the caller inside the gate; the gate only guarantees that at most
`limit` identities of this process are in a model call, FIFO (asyncio.Semaphore wakes waiters in order), and that waiting
holds no thread. `wait_s` is recorded for the `gate_wait_s` event key."""

from __future__ import annotations

import asyncio
import time


class InferenceGate:
    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = limit
        self._sem = asyncio.Semaphore(limit)
        self.in_flight = 0
        self.max_in_flight = 0
        self.waiting = 0

    def slot(self) -> "_Slot":
        return _Slot(self)


class _Slot:
    def __init__(self, gate: InferenceGate):
        self.g, self.wait_s = gate, 0.0

    async def __aenter__(self):
        g = self.g
        t0 = time.monotonic()
        g.waiting += 1
        try:
            await g._sem.acquire()
        finally:
            g.waiting -= 1
        self.wait_s = time.monotonic() - t0
        g.in_flight += 1
        g.max_in_flight = max(g.max_in_flight, g.in_flight)
        return self

    async def __aexit__(self, *exc):
        self.g.in_flight -= 1
        self.g._sem.release()
        return False
