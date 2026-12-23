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
import concurrent.futures
import inspect
import queue as _queue
import sqlite3
import threading
import time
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


class _DbPool:
    """``size`` daemon threads, each owning its thread-local connection.

    A thread that receives the stop sentinel runs ``on_exit`` (closes its own
    connection) and exits, so it cannot take a second sentinel: every thread
    closes exactly its own connection, with no scheduling assumption.
    """

    def __init__(self, size: int, on_exit: Callable[[], None]) -> None:
        self._size = size
        self._on_exit = on_exit
        self._jobs: _queue.SimpleQueue[Any] = _queue.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._closed = False
        self.exit_errors = 0

    def submit(self, fn: Callable[..., Any], *args: Any) -> concurrent.futures.Future[Any]:
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("DB pool is shut down")
            if len(self._threads) < self._size:
                t = threading.Thread(
                    target=self._worker, name=f"hub-db-{len(self._threads)}", daemon=True
                )
                self._threads.append(t)
                t.start()
            self._jobs.put((fut, fn, args))
        return fut

    def _worker(self) -> None:
        while True:
            item = self._jobs.get()
            if item is None:
                break
            fut, fn, args = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001
                fut.set_exception(exc)
        try:
            self._on_exit()
        except Exception:  # noqa: BLE001
            self.exit_errors += 1

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            threads = list(self._threads)
        for _ in threads:
            self._jobs.put(None)
        for t in threads:
            t.join()

    @property
    def closed(self) -> bool:
        return self._closed


@dataclass
class _Fatal:
    """A ``KeyboardInterrupt``/``SystemExit`` raised by an agent function."""

    exc: BaseException


async def _guard_async(coro: Awaitable[Any]) -> Any:
    try:
        return await coro
    except (KeyboardInterrupt, SystemExit) as exc:
        return _Fatal(exc)


def _guard_sync(fn: Callable[..., Any], task: Task) -> Any:
    try:
        return fn(task)
    except (KeyboardInterrupt, SystemExit) as exc:
        return _Fatal(exc)


@dataclass
class _Agent:
    id: str
    projects: list[str]
    fn: Callable[..., Any]
    busy: bool = False


class AgentHub:
    """Many logical agents over one poller and ``db_threads`` connections.

    Invariant: every claim a DB thread returns is handed to exactly one
    ``_run_task`` coroutine in the same loop step, and that coroutine ends in an
    ACK or a fenced release (a crash is left to lease expiry). The hub never
    uses ``Task.cancel``: shutdown and cancellation are signalled with events,
    so no claim can be dropped between a thread and a coroutine.
    """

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
        if task_timeout_s is not None and task_timeout_s <= 0:
            raise ValueError("task_timeout_s must be positive")
        self.queue = queue
        self.poll_interval_s = poll_interval_s
        self._task_timeout_s = task_timeout_s
        self.stats = HubStats()
        self._db_threads = db_threads
        self._db = _DbPool(db_threads, queue.close_thread)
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
        self._cancel: asyncio.Event | None = None
        self._stop_requested = False
        self._cancel_requested = False
        self._started = False
        self._lock = threading.Lock()
        self._drains: set[asyncio.Task[None]] = set()
        self._runs: set[asyncio.Task[None]] = set()

    # -- registration and hints -----------------------------------------

    def register(
        self, agent_id: str, projects: list[str], fn: Callable[..., Any]
    ) -> None:
        """Register one agent. ``fn(task)`` may be sync or ``async``; its return
        value (str) is the ACK outcome, an exception becomes ``error:<exc>``."""
        if self._started:
            raise RuntimeError("register() must be called before run()")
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
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass  # loop already closed: run() has finished

    def stop(self, *, cancel_inflight: bool = False) -> None:
        """Stop polling; thread-safe, may be called before :meth:`run`.

        New claims stop at once; a claim already taken but not yet handed to its
        agent is released. In-flight agent work finishes and ACKs, unless
        ``cancel_inflight``: then async work is cancelled and its claim released
        (fenced). An ACK already in progress is never interrupted.
        """
        with self._lock:
            self._stop_requested = True
            self._cancel_requested = self._cancel_requested or cancel_inflight
            loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._signal)
            except RuntimeError:
                pass  # loop already closed: run() has finished

    def _signal(self) -> None:
        if self._cancel_requested and self._cancel is not None:
            self._cancel.set()
        if self._stop is not None:
            self._stop.set()
        if self._wake is not None:
            self._wake.set()

    # -- bounded database access ------------------------------------------

    def db(self, fn: Callable[..., Any], *args: Any) -> Awaitable[Any]:
        """Run ``fn(*args)`` on a DB thread (its thread-local connection)."""
        return asyncio.wrap_future(self._db.submit(fn, *args))

    def db_blocking(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Same as :meth:`db` for a work thread; blocks until done."""
        return self._db.submit(fn, *args).result()

    def _hook(self, fn: Callable[..., None] | None, *args: Any) -> None:
        """Call an observer; its failure must never affect a claim."""
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001
            self.stats.err("hook:" + type(exc).__name__)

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
        """Poll until :meth:`stop` or ``timeout_s``; then shut down in order.

        Shutdown: no new claims; in-flight claims are released or handed to
        their agents; agent work finishes (or is cancelled and released);
        then DB-thread connections are closed. Single use per instance.

        Limits (see DESIGN.md): shutdown waits for running agent functions, so
        an async agent or a sync function that never returns keeps ``run()``
        from returning; cancelling ``run()`` is deferred until cleanup
        finishes and re-raised after. Under ``cancel_inflight`` (and on a
        task timeout) the claim is released and the agent's result is
        discarded, also when the agent swallows ``CancelledError``; the task
        is redelivered, and a sync function's thread keeps running, so side
        effects can repeat. An async agent that blocks the event loop defeats
        ``task_timeout_s``. After three failed ACK attempts the claim stays
        claimed until lease expiry. ``KeyboardInterrupt``/``SystemExit`` in an
        agent releases that claim, but ``asyncio.run`` teardown may leave other
        in-flight claims to lease expiry. The pool shutdowns block, so they run
        on a worker thread. A sync agent function must not call
        :meth:`db_blocking` after ``run()`` has returned (the pool is closed).
        """
        with self._lock:
            if self._started:
                raise RuntimeError("AgentHub.run() can be called only once")
            self._started = True
            self._loop = asyncio.get_running_loop()
            self._wake = asyncio.Event()
            self._stop = asyncio.Event()
            self._cancel = asyncio.Event()
            if self._stop_requested:
                self._signal()
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        try:
            while not self._stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                self._wake.clear()  # before the tick: a hint set during it survives
                await self._tick()
                waiter = asyncio.ensure_future(self._wake.wait())
                try:
                    await asyncio.wait({waiter}, timeout=self.poll_interval_s)
                finally:
                    waiter.cancel()
        finally:
            await self._shielded_shutdown()

    async def _shielded_shutdown(self) -> None:
        """Run the shutdown to completion even if ``run()`` is cancelled meanwhile.

        An external cancel of ``run()`` is held until cleanup has finished
        (claims released or ACKed, connections closed, pools stopped), then
        re-raised.
        """
        cleanup = asyncio.ensure_future(self._shutdown())
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                if cleanup.cancelled():
                    break
                cancelled = True
        self._loop = None  # stop()/notify() after run() are no-ops
        if not cleanup.cancelled():
            cleanup.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _shutdown(self) -> None:
        self._stop.set()  # type: ignore[union-attr]
        try:
            # Drains first (a claim in flight is released); only then are runs final.
            for group in (self._drains, self._runs):
                pending = [t for t in group if not t.done()]
                if pending:
                    await asyncio.wait(pending)
        finally:
            await asyncio.to_thread(self._stop_pools)

    def _stop_pools(self) -> None:
        try:
            if self._work is not None:
                self._work.shutdown(wait=True)
        finally:
            self._db.shutdown()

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
                self._spawn(self._drain(project, n), self._drains)

    @staticmethod
    def _spawn(coro: Awaitable[None], group: set[asyncio.Task[None]]) -> None:
        task = asyncio.ensure_future(coro)
        group.add(task)
        task.add_done_callback(group.discard)

    async def _drain(self, project: str, pending: int) -> None:
        """Claim for one inbox, one attempt at a time, for at most ``pending`` rows.

        Serial per inbox: the first claim that finds nothing ready (dependencies,
        a lost race, or an over-reported count) ends the attempt, so a stale
        count costs one claim per interval, not one per idle agent. Inboxes are
        drained concurrently. Agents rotate so none is starved. Never cancelled:
        a claim returned by a DB thread is always handed on or released here.
        """
        try:
            agents = self._subs[project]
            for _ in range(pending):
                if self._stop.is_set():  # type: ignore[union-attr]
                    return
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
                except Exception as exc:  # noqa: BLE001
                    agent.busy = False
                    self.stats.err("claim:" + type(exc).__name__)
                    return
                self._hook(self._on_attempt, time.perf_counter() - t0, task is not None)
                if task is None:
                    agent.busy = False
                    self.stats.empty_claims += 1
                    self._blocked_until[project] = time.monotonic() + self.poll_interval_s
                    return
                self.stats.claims += 1
                if self._stop.is_set():  # type: ignore[union-attr]
                    # Claimed after stop was requested: no agent ever saw it.
                    try:
                        await self._release(task)
                    finally:
                        agent.busy = False
                    return
                self._spawn(self._run_task(agent, task), self._runs)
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
        acked = False
        try:
            self._hook(self._on_claim, task, agent.id)
            outcome = await self._work_phase(agent, task)
            if outcome is None:  # timed out or cancelled: already released
                return
            status = await self._ack_phase(agent, task, outcome)
            self._hook(self._on_done, task, agent.id, status)
            acked = True
        finally:
            agent.busy = False
            if acked:
                # The ACK may unblock dependents and this agent is free again.
                self._blocked_until.clear()
                self._wake.set()  # type: ignore[union-attr]

    async def _work_phase(self, agent: _Agent, task: Task) -> str | None:
        """Run the agent function. Returns the outcome, or ``None`` after a release.

        A timeout is decided here (nothing finished in time), never from the
        exception type: an agent that raises ``TimeoutError`` is an error outcome.
        """
        loop = asyncio.get_running_loop()
        fn = agent.fn

        async def call() -> Any:
            if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(
                getattr(fn, "__call__", None)
            ):
                return await _guard_async(fn(task))
            result = await loop.run_in_executor(self._work_pool(), _guard_sync, fn, task)
            if inspect.isawaitable(result):  # a plain function returning a coroutine
                result = await _guard_async(result)
            return result

        work: asyncio.Future[Any] = asyncio.ensure_future(call())
        cancel = asyncio.ensure_future(self._cancel.wait())  # type: ignore[union-attr]
        try:
            done, _ = await asyncio.wait(
                {work, cancel},
                timeout=self._task_timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            cancel.cancel()
        if work in done:
            try:
                result = work.result()
                if isinstance(result, _Fatal):
                    # Give the claim back (fenced) before the process-level exit.
                    await self._release(task)
                    raise result.exc
                return str(result)
            except Exception as exc:  # noqa: BLE001
                return f"error:{exc}"
            except asyncio.CancelledError:  # the agent coroutine cancelled itself
                return "error:CancelledError"
        # Not finished: hub cancelled, or the task timed out. Give the claim back
        # now (fenced); a sync function's thread cannot be interrupted and its
        # late result is discarded.
        if not self._cancel.is_set():  # type: ignore[union-attr]
            self.stats.timeouts += 1
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        await self._release(task)
        return None

    async def _ack_phase(self, agent: _Agent, task: Task, outcome: str) -> str:
        status = "error"
        for _ in range(3):  # same retry budget as the per-agent harness loop
            try:
                await self.db(
                    lambda: self.queue.done(agent.id, task.id, outcome, claim=task.claim)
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
        return status
