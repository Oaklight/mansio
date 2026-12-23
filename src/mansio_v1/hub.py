"""Shared polling hub: one poller and bounded DB connections for many agents.

Thread-per-agent polling (``BipartiteScheduler``) costs one thread, one SQLite
connection and several queries per agent per poll interval, even when idle.
``AgentHub`` keeps agents as cheap in-memory records and does this instead:

* **One poller.** Each tick runs one ``Mailbox.pending_counts`` query (plus one
  ``expired_recipients`` check) over its inboxes, for all agents, then attempts claims only for
  inboxes that have pending rows and idle subscribed agents.
* **Bounded DB connections.** Every database call (scan, claim, ACK, release)
  runs on one of ``db_threads`` threads; each owns one ``Mailbox`` connection
  through ``MailboxQueue``. Connections do not grow with agent count.
* **Async or threaded work.** An ``async def`` agent function runs on the event
  loop, so a waiting agent holds no thread. A plain function runs on a work
  thread pool.

Durability, fencing and dependency isolation are unchanged: claims, readiness
checks and ACKs call the same ``MailboxQueue``/``Mailbox`` code and the same
``synchronous=FULL`` connections, and the claim receipt fences every ACK.

Wake is a hint, as in the worker: ``notify()`` only ends the tick wait early.
The database is the only source of truth, so a missed hint, a producer in
another process, or a process that claims through ``MailboxQueue`` directly is
handled by the periodic scan alone. Expired leases (a crashed peer) are
recovered by the scan. Independent processes may run their own hubs or plain
pollers on the same database; ``claim_specific`` serialises them.
"""

from __future__ import annotations

import asyncio
import inspect
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from mansio_v1.scheduler import MailboxQueue, Task


@dataclass
class HubStats:
    ticks: int = 0
    scan_queries: int = 0
    claim_attempts: int = 0
    claims: int = 0
    empty_claims: int = 0
    done: int = 0
    stale_acks: int = 0
    recoveries: int = 0
    timeouts: int = 0
    released: int = 0
    errors: dict[str, int] = field(default_factory=dict)

    def err(self, name: str) -> None:
        self.errors[name] = self.errors.get(name, 0) + 1


@dataclass
class _Agent:
    id: str
    projects: list[str]
    fn: Callable[..., Any]
    rot: int = 0
    busy: bool = False


class AgentHub:
    """Many logical agents over one poller and ``db_threads`` connections."""

    def __init__(
        self,
        queue: MailboxQueue,
        *,
        db_threads: int = 4,
        work_threads: int | None = None,
        poll_interval_s: float = 0.02,
        task_timeout_s: float | None = None,
        on_claim: Callable[[Task, str], None] | None = None,
        on_done: Callable[[Task, str, str], None] | None = None,
        on_claim_attempt: Callable[[float, bool], None] | None = None,
    ) -> None:
        if db_threads < 1:
            raise ValueError("db_threads must be positive")
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be positive")
        self.queue = queue
        self.poll_interval_s = poll_interval_s
        self._task_timeout_s = task_timeout_s
        self._cancel_inflight = False
        self.stats = HubStats()
        self._db = ThreadPoolExecutor(db_threads, thread_name_prefix="hub-db")
        self._work_threads = work_threads
        self._work: ThreadPoolExecutor | None = None
        self._agents: dict[str, _Agent] = {}
        self._subs: dict[str, list[_Agent]] = {}
        self._blocked_until: dict[str, float] = {}
        self._draining: set[str] = set()
        self._on_claim = on_claim
        self._on_done = on_done
        self._on_attempt = on_claim_attempt
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._stop: asyncio.Event | None = None
        self._lock = threading.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    # -- registration and hints -----------------------------------------

    def register(
        self, agent_id: str, projects: list[str], fn: Callable[..., Any]
    ) -> None:
        """Register one agent. ``fn(task)`` may be sync or ``async``; its return
        value (str) is the ACK outcome, an exception becomes ``error:<exc>``."""
        if agent_id in self._agents:
            raise ValueError(f"duplicate agent id: {agent_id}")
        if not projects:
            raise ValueError("an agent needs at least one project")
        agent = _Agent(agent_id, list(projects), fn)
        self._agents[agent_id] = agent
        for project in agent.projects:
            self._subs.setdefault(project, []).append(agent)

    def notify(self) -> None:
        """Thread-safe hint: scan now instead of at the next interval."""
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            loop.call_soon_threadsafe(wake.set)

    def stop(self, *, cancel_inflight: bool = False) -> None:
        """Stop polling. In-flight tasks finish and ACK, unless ``cancel_inflight``:
        then they are cancelled and their claims released (fenced) at once."""
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None:
            self._cancel_inflight = cancel_inflight
            loop.call_soon_threadsafe(stop.set)
            loop.call_soon_threadsafe(self._wake.set)  # type: ignore[union-attr]

    # -- bounded database access ------------------------------------------

    def db(self, fn: Callable[..., Any], *args: Any) -> Awaitable[Any]:
        """Run ``fn(*args)`` on a DB thread (its thread-local connection)."""
        return asyncio.get_running_loop().run_in_executor(self._db, fn, *args)

    def db_blocking(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Same as :meth:`db` for a work thread; blocks until done."""
        return self._db.submit(fn, *args).result()

    # -- main loop -----------------------------------------------------------

    def _scan(self) -> tuple[dict[str, int], int]:
        """One tick's reads: pending counts and expired leases of subscribed inboxes."""
        mbox = self.queue._mbox()
        recipients = list(self._subs)
        counts = mbox.pending_counts(recipients)
        expired = mbox.expired_recipients(recipients)
        for recipient in expired:
            mbox.recover_expired(recipient=recipient)
        return counts, len(expired)

    def _work_pool(self) -> ThreadPoolExecutor:
        if self._work is None:
            self._work = ThreadPoolExecutor(
                self._work_threads or max(1, len(self._agents)),
                thread_name_prefix="hub-work",
            )
        return self._work

    async def run(self, *, timeout_s: float | None = None) -> None:
        """Poll until :meth:`stop` or ``timeout_s``; in-flight work finishes."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        try:
            while not self._stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                await self._tick()
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), self.poll_interval_s)
                except asyncio.TimeoutError:
                    pass
        finally:
            if self._tasks:
                if self._cancel_inflight:
                    for t in self._tasks:
                        t.cancel()
                await asyncio.gather(*self._tasks, return_exceptions=True)
            self._db.shutdown(wait=True)
            if self._work is not None:
                self._work.shutdown(wait=True)

    async def _tick(self) -> None:
        self.stats.ticks += 1
        try:
            counts, expired = await self.db(self._scan)
        except Exception as exc:  # noqa: BLE001
            self.stats.err("scan:" + type(exc).__name__)
            return
        self.stats.scan_queries += 1
        if expired:
            self.stats.recoveries += expired
            # Expired claims became pending; rescan next tick sees them.
            self._wake.set()  # type: ignore[union-attr]
        now = time.monotonic()
        for project, n in counts.items():
            if (
                n > 0
                and project in self._subs
                and project not in self._draining
                and self._blocked_until.get(project, 0.0) <= now
            ):
                self._draining.add(project)
                self._spawn(self._drain(project, n))

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain(self, project: str, pending: int) -> None:
        """Claim for one inbox, one attempt at a time, for at most ``pending`` rows.

        Serial per inbox: the first claim that finds nothing ready (dependencies,
        a lost race, or an over-reported count) ends the attempt, so a stale
        count costs one claim per interval, not one per idle agent. Inboxes are
        drained concurrently. Agents rotate so none is starved.
        """
        try:
            agents = self._subs[project]
            for _ in range(pending):
                agent = next((a for a in agents if not a.busy), None)
                if agent is None:
                    return
                agents.remove(agent)
                agents.append(agent)
                agent.busy = True
                self.stats.claim_attempts += 1
                t0 = time.perf_counter()
                try:
                    task = await self.db(self.queue.claim, agent.id, project)
                    if self._on_attempt is not None:
                        self._on_attempt(time.perf_counter() - t0, task is not None)
                except Exception as exc:  # noqa: BLE001
                    agent.busy = False
                    self.stats.err("claim:" + type(exc).__name__)
                    return
                if task is None:
                    agent.busy = False
                    self.stats.empty_claims += 1
                    self._blocked_until[project] = time.monotonic() + self.poll_interval_s
                    return
                self.stats.claims += 1
                self._spawn(self._run_task(agent, task))
        finally:
            self._draining.discard(project)

    async def _release(self, task: Task) -> None:
        try:
            await self.db(
                lambda: self.queue.release(
                    task.claim.owner, task.id, claim=task.claim  # type: ignore[union-attr]
                )
            )
            self.stats.released += 1
        except PermissionError:
            self.stats.stale_acks += 1  # lease already lost: expiry recovery owns it
        except Exception as exc:  # noqa: BLE001
            self.stats.err("release:" + type(exc).__name__)

    async def _run_task(self, agent: _Agent, task: Task) -> None:
        released = False
        try:
            if self._on_claim is not None:
                self._on_claim(task, agent.id)
            try:
                if inspect.iscoroutinefunction(agent.fn):
                    work: Awaitable[Any] = agent.fn(task)
                else:
                    work = asyncio.get_running_loop().run_in_executor(
                        self._work_pool(), agent.fn, task
                    )
                outcome = await asyncio.wait_for(work, self._task_timeout_s)
            except asyncio.TimeoutError:
                # No result: give the task back now (fenced) so another agent
                # retries it; a sync function's thread cannot be interrupted and
                # its late result is discarded.
                self.stats.timeouts += 1
                await self._release(task)
                return
            except asyncio.CancelledError:
                await asyncio.shield(self._release(task))
                raise
            except Exception as exc:  # noqa: BLE001
                outcome = f"error:{exc}"
            status = "error"
            for _ in range(3):  # same retry budget as the per-agent harness loop
                try:
                    await self.db(
                        lambda: self.queue.done(
                            agent.id, task.id, str(outcome), claim=task.claim
                        )
                    )
                    self.stats.done += 1
                    status = "ok"
                except PermissionError:
                    self.stats.stale_acks += 1
                    status = "stale"
                except sqlite3.OperationalError as exc:
                    self.stats.err("done:" + type(exc).__name__)
                    continue
                except Exception as exc:  # noqa: BLE001
                    self.stats.err("done:" + type(exc).__name__)
                break
            if self._on_done is not None:
                self._on_done(task, agent.id, status)
            released = True
        finally:
            agent.busy = False
            if released:
                # The ACK may unblock dependents and this agent is free again.
                self._blocked_until.clear()
                self._wake.set()  # type: ignore[union-attr]
