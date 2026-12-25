"""Bounded execution for many logical agents over shared readiness hints.

Logical agents are asynchronous state machines, not OS threads. A fixed DB pool
executes every mailbox claim/ACK/release/read and a fixed work pool executes
blocking agent functions. Async agent functions run on the event loop. The
readiness hub only supplies hints; this module retains the durable
``MailboxQueue`` claim, dependency, lease, fence, and ACK paths.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import queue as queue_module
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol, TypeVar

from mansio_v1.profiling import context_initializer, is_enabled, region, wrap_thread_target
from mansio_v1.scheduler import AgentSpec, MailboxQueue, RunResult, Task

T = TypeVar("T")


class ReadinessSubscription(Protocol):
    """Structural interface implemented by the shared readiness owner."""

    async def wait(self) -> Any: ...

    def claim_finished(self, *, claimed: bool) -> None: ...


class Readiness(Protocol):
    """Readiness lifecycle used by :class:`ElasticScheduler`."""

    def subscribe(self, agent_id: str, project_id: str) -> ReadinessSubscription: ...

    def notify(
        self, agent_id: str | None = None, project_id: str | None = None
    ) -> None: ...

    async def start(self) -> Any: ...

    async def close(self) -> None: ...


@dataclass
class ElasticStats:
    """Execution counters; latency/resource histograms belong to the harness."""

    claims: int = 0
    empty_claims: int = 0
    done: int = 0
    released: int = 0
    stale_acks: int = 0
    stale_releases: int = 0
    sync_calls: int = 0
    async_calls: int = 0
    lock_retries: int = 0
    errors: int = 0

    def snapshot(self) -> dict[str, int]:
        return asdict(self)


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


class ElasticRunError(RuntimeError):
    """Infrastructure or fatal agent failures from a run."""

    def __init__(self, errors: list[BaseException]) -> None:
        self.errors = tuple(errors)
        super().__init__(f"{len(errors)} elastic worker error(s); first: {errors[0]!r}")


class _DbPool:
    """Fixed threads which close their own thread-local mailbox on exit."""

    def __init__(self, size: int, queue: MailboxQueue) -> None:
        self._size = size
        self._queue = queue
        self._jobs: queue_module.SimpleQueue[Any] = queue_module.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._local = threading.local()
        self._closed = False
        self._started = False
        self.exit_errors: list[BaseException] = []

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            if self._closed:
                raise RuntimeError("DB pool is shut down")
            self._started = True
            for index in range(self._size):
                thread = threading.Thread(
                    target=wrap_thread_target(self._worker),
                    name=f"mansio-elastic-db-{index}",
                    daemon=True,
                )
                self._threads.append(thread)
                thread.start()

    def submit(
        self, fn: Callable[..., T], *args: Any, **kwargs: Any
    ) -> concurrent.futures.Future[T]:
        future: concurrent.futures.Future[T] = concurrent.futures.Future()
        with self._lock:
            if not self._started or self._closed:
                raise RuntimeError("DB pool is not running")
            self._jobs.put((future, fn, args, kwargs))
        return future

    def in_worker(self) -> bool:
        return getattr(self._local, "active", False)

    def _worker(self) -> None:
        self._local.active = True
        try:
            with region("dispatch"):
                while True:
                    item = self._jobs.get()
                    if item is None:
                        break
                    future, fn, args, kwargs = item
                    if not future.set_running_or_notify_cancel():
                        continue
                    try:
                        future.set_result(fn(*args, **kwargs))
                    except BaseException as exc:  # noqa: BLE001 - returned to caller
                        future.set_exception(exc)
        finally:
            try:
                self._queue.close_thread()
            except BaseException as exc:  # noqa: BLE001 - reported by shutdown
                with self._lock:
                    self.exit_errors.append(exc)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            threads = list(self._threads)
        for _ in threads:
            self._jobs.put(None)
        for thread in threads:
            thread.join()
        if self.exit_errors:
            raise RuntimeError(
                f"{len(self.exit_errors)} DB connection close error(s)"
            ) from self.exit_errors[0]


@dataclass
class _AgentState:
    spec: AgentSpec
    subscriptions: dict[str, ReadinessSubscription]


class ElasticScheduler:
    """Multiplex logical agents over fixed DB and blocking-work pools.

    The scheduler owns its subscriptions and closes the supplied readiness hub
    during run cleanup. ``request_stop()`` is thread-safe. Synchronous claims
    are bounded by ``work_workers`` before leasing, so queued calls cannot expire
    while waiting for a work thread. Waiting agents wake
    as CLOSED; a claim already returned is fenced-released before any user code;
    a running function finishes and ACKs normally. No agent task is cancelled to
    implement shutdown, so a claim cannot be stranded between pools.
    ``max_inflight`` bounds submitted claims and their dependent reads/ACKs;
    it defaults to ``max(8, 64 * db_workers)`` and is acquired before claim
    submission for both async and synchronous functions.

    ``run`` is single-use. A synchronous function that never returns prevents
    cleanup from finishing. Failures are raised as :class:`ElasticRunError`
    after cleanup; ordinary function exceptions are ACKed as ``error:<exc>``.
    A stale ACK is contained: its old receipt is not retried or reported as a
    success, readiness is notified, and unrelated healthy agents continue.
    Transient SQLite lock/busy errors get at most three ACK attempts with the
    same receipt (idempotent replay); stale PermissionError is never retried.
    Contended claims are nonfatal and counted in ``stats.lock_retries``.
    """

    def __init__(
        self,
        queue: MailboxQueue,
        agents: list[AgentSpec],
        readiness: Readiness,
        *,
        db_workers: int = 4,
        work_workers: int = 4,
        idle_rotation_s: float = 1.0,
        max_inflight: int | None = None,
    ) -> None:
        if db_workers < 1 or work_workers < 1:
            raise ValueError("db_workers and work_workers must be positive")
        if idle_rotation_s <= 0:
            raise ValueError("idle_rotation_s must be positive")
        if max_inflight is not None and max_inflight <= 0:
            raise ValueError("max_inflight must be positive")
        ids = [agent.id for agent in agents]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate AgentSpec ids are not allowed")
        for agent in agents:
            if not agent.projects:
                raise ValueError(f"AgentSpec {agent.id!r} must have at least one project")
            if len(agent.projects) != len(set(agent.projects)):
                raise ValueError(f"duplicate project in AgentSpec {agent.id!r}")
        self.queue = queue
        self.agents = agents
        self.readiness = readiness
        self.db_workers = db_workers
        self.work_workers = work_workers
        self.idle_rotation_s = idle_rotation_s
        self.max_inflight = (
            max(8, 64 * db_workers) if max_inflight is None else max_inflight
        )
        self.stats = ElasticStats()
        self.results: list[RunResult] = []
        self.errors: list[BaseException] = []
        self._db_pool: _DbPool | None = None
        self._work: concurrent.futures.ThreadPoolExecutor | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_async: asyncio.Event | None = None
        self._sync_slots: asyncio.Semaphore | None = None
        self._inflight_slots: asyncio.Semaphore | None = None
        self._stop_threading = threading.Event()
        self._started = False
        self._closed = False

    def request_stop(self) -> None:
        """Request graceful stop; safe from DB and work threads."""
        self._stop_threading.set()
        loop = self._loop
        stop = self._stop_async
        if loop is not None and stop is not None:
            try:
                loop.call_soon_threadsafe(stop.set)
            except RuntimeError:
                pass

    @property
    def stop_requested(self) -> bool:
        return self._stop_threading.is_set()

    async def db(
        self, fn: Callable[..., T], *args: Any, **kwargs: Any
    ) -> T:
        """Run a mailbox read/write on the bounded DB pool."""
        pool = self._db_pool
        if pool is None or self._closed:
            raise RuntimeError("elastic scheduler is not running")
        return await asyncio.wrap_future(pool.submit(fn, *args, **kwargs))

    def db_blocking(
        self, fn: Callable[..., T], *args: Any, **kwargs: Any
    ) -> T:
        """Synchronous-function counterpart of :meth:`db`.

        This keeps dependency reads on DB threads rather than opening a
        connection on a work thread. It must not be called by a DB worker.
        """
        pool = self._db_pool
        if pool is None or self._closed:
            raise RuntimeError("elastic scheduler is not running")
        if pool.in_worker():
            raise RuntimeError("db_blocking() would deadlock on a DB worker")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError("db_blocking() on the event loop; await db() instead")
        return pool.submit(fn, *args, **kwargs).result()

    async def run(self, timeout_s: float | None = 10) -> list[RunResult]:
        """Run until stop, all agents exit, or ``timeout_s``; then clean up."""
        if self._started:
            raise RuntimeError("ElasticScheduler.run() is single-use")
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("timeout_s must be positive or None")
        self._started = True
        self._loop = asyncio.get_running_loop()
        self._stop_async = asyncio.Event()
        self._sync_slots = asyncio.Semaphore(self.work_workers)
        self._inflight_slots = asyncio.Semaphore(self.max_inflight)
        if self._stop_threading.is_set():
            self._stop_async.set()
        self._db_pool = _DbPool(self.db_workers, self.queue)
        self._work = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.work_workers,
            thread_name_prefix="mansio-elastic-work",
            initializer=context_initializer() if is_enabled() else None,
        )
        agent_tasks: list[asyncio.Task[None]] = []
        all_agents: asyncio.Future[list[None]] | None = None
        stop_wait: asyncio.Task[bool] | None = None
        try:
            states = self._make_states()
            await self.readiness.start()
            assert self._db_pool is not None
            self._db_pool.start()
            agent_tasks = [
                asyncio.create_task(
                    self._agent_main(state), name=f"mansio-agent-{state.spec.id}"
                )
                for state in states
            ]
            all_agents = asyncio.gather(*agent_tasks, return_exceptions=True)
            assert self._stop_async is not None
            stop_wait = asyncio.create_task(self._stop_async.wait())
            done, _ = await asyncio.wait(
                {stop_wait, all_agents},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done or all_agents in done:
                self.request_stop()
        finally:
            self.request_stop()
            if stop_wait is not None:
                stop_wait.cancel()
                await asyncio.gather(stop_wait, return_exceptions=True)
            await self._cleanup(agent_tasks, all_agents)
        if self.errors:
            raise ElasticRunError(self.errors)
        return self.results

    def _make_states(self) -> list[_AgentState]:
        states = []
        for spec in self.agents:
            subscriptions = {
                project: self.readiness.subscribe(spec.id, project)
                for project in spec.projects
            }
            states.append(_AgentState(spec, subscriptions))
        return states

    async def _cleanup(
        self,
        agent_tasks: list[asyncio.Task[None]],
        all_agents: asyncio.Future[list[None]] | None,
    ) -> None:
        try:
            await self.readiness.close()
        except BaseException as exc:  # noqa: BLE001 - finish remaining cleanup
            self._record_error(exc)
        if all_agents is not None:
            try:
                await all_agents
            except BaseException as exc:  # noqa: BLE001 - finish remaining cleanup
                self._record_error(exc)
        elif agent_tasks:
            await asyncio.gather(*agent_tasks, return_exceptions=True)
        pool = self._db_pool
        if pool is not None:
            try:
                pool.shutdown()
            except BaseException as exc:  # noqa: BLE001
                self._record_error(exc)
        work = self._work
        if work is not None:
            try:
                work.shutdown(wait=True)
            except BaseException as exc:  # noqa: BLE001
                self._record_error(exc)
        self._closed = True
        self._loop = None

    def _record_error(self, exc: BaseException) -> None:
        self.errors.append(exc)
        self.stats.errors += 1
        self.request_stop()

    async def _agent_main(self, state: _AgentState) -> None:
        try:
            await self._agent_loop(state)
        except asyncio.CancelledError:
            if not self.stop_requested:
                self._record_error(asyncio.CancelledError())
        except BaseException as exc:  # noqa: BLE001 - propagated after cleanup
            self._record_error(exc)

    async def _agent_loop(self, state: _AgentState) -> None:
        spec = state.spec
        rotation = 0
        projects = spec.projects
        while not self.stop_requested:
            for offset in range(len(projects)):
                if self.stop_requested:
                    return
                project = projects[(rotation + offset) % len(projects)]
                subscription = state.subscriptions[project]
                try:
                    status = await asyncio.wait_for(
                        subscription.wait(), timeout=self.idle_rotation_s
                    )
                except TimeoutError:
                    # Empty or dependency-blocked projects may not publish a
                    # hint; rotate so an agent with other projects is not
                    # starved behind one silent project.
                    continue
                status_value = self._status_value(status)
                if status_value == "closed" or self.stop_requested:
                    return
                if status_value not in {"ready", "retry"}:
                    raise RuntimeError(f"unknown readiness status: {status!r}")
                claimed = False
                slot_acquired = False
                inflight_acquired = False
                try:
                    if self.stop_requested:
                        return
                    if not self._is_async_fn(spec.fn):
                        # Backpressure must precede the durable claim: queued
                        # synchronous work must not hold a lease while waiting
                        # for one of the fixed work threads. Acquire this first
                        # so work-pool waiters do not consume global slots.
                        assert self._sync_slots is not None
                        await self._sync_slots.acquire()
                        slot_acquired = True
                        if self.stop_requested:
                            return
                    # Bound submitted work before a durable lease exists. The
                    # slot covers dependency reads, execution, ACK and release.
                    assert self._inflight_slots is not None
                    await self._inflight_slots.acquire()
                    inflight_acquired = True
                    if self.stop_requested:
                        return
                    try:
                        task = await self.db(self.queue.claim, spec.id, project)
                    except sqlite3.OperationalError as exc:
                        # BEGIN IMMEDIATE failed before a durable claim exists.
                        # Treat contention as an empty attempt, not a fatal worker
                        # error; normal readiness feedback paces the next attempt.
                        if not _is_lock_error(exc):
                            raise
                        self.stats.lock_retries += 1
                        task = None
                    claimed = task is not None
                    if claimed:
                        self.stats.claims += 1
                    else:
                        self.stats.empty_claims += 1
                    if task is None:
                        continue
                    if self.stop_requested:
                        await self._release(spec.id, task, project)
                        return
                    rotation = (rotation + offset + 1) % len(projects)
                    await self._execute(state, task, project)
                    break
                finally:
                    # One feedback call for every READY/RETRY, including claim
                    # errors and stop-boundary releases. The hub never sees the
                    # durable receipt and cannot ACK or alter the lease.
                    try:
                        subscription.claim_finished(claimed=claimed)
                    finally:
                        if slot_acquired:
                            assert self._sync_slots is not None
                            self._sync_slots.release()
                        if inflight_acquired:
                            assert self._inflight_slots is not None
                            self._inflight_slots.release()
            # A claimed agent immediately rotates to its next project. Empty
            # attempts are paced by readiness feedback, not per-agent threads.

    @staticmethod
    def _is_async_fn(fn: Callable[..., Any]) -> bool:
        return inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(
            getattr(fn, "__call__", None)  # noqa: B004 - inspect async callables
        )

    @staticmethod
    def _status_value(status: Any) -> str:
        value = getattr(status, "value", status)
        return str(value).lower()

    async def _execute(self, state: _AgentState, task: Task, project: str) -> None:
        spec = state.spec
        start = time.monotonic()
        try:
            if self._is_async_fn(spec.fn):
                self.stats.async_calls += 1
                outcome = await spec.fn(task)
            else:
                self.stats.sync_calls += 1
                assert self._work is not None
                loop = asyncio.get_running_loop()

                def _invoke() -> Any:
                    with region("dispatch"):
                        return spec.fn(task)

                outcome = await loop.run_in_executor(self._work, _invoke)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
        except Exception as exc:  # noqa: BLE001 - durable error outcome
            outcome = f"error:{exc}"
        except BaseException:
            # No normal outcome exists. Release only when no ACK was attempted;
            # the receipt still fences the release against a racing owner.
            await self._release(spec.id, task, project)
            raise
        outcome = str(outcome)
        wall = int((time.monotonic() - start) * 1000)
        for attempt in range(3):
            try:
                await self.db(
                    self.queue.done, spec.id, task.id, outcome, claim=task.claim
                )
                break
            except PermissionError:
                # A lease takeover/supersession won. Never retry or publish this
                # old receipt as successful; the current owner remains authoritative.
                self.stats.stale_acks += 1
                self.readiness.notify()
                return
            except sqlite3.OperationalError as exc:
                if not _is_lock_error(exc) or attempt == 2:
                    raise
                # Same claim/outcome replay is idempotent if an earlier commit
                # succeeded but its response was lost. Lock/busy errors only;
                # PermissionError above remains terminal on every attempt.
                self.stats.lock_retries += 1
        self.stats.done += 1
        self.results.append(
            RunResult(
                task.project_id,
                task.id,
                spec.id,
                outcome,
                wall,
                time.time(),
            )
        )
        # Dependency readiness is only a hint; periodic scans remain authoritative.
        self.readiness.notify()

    async def _release(self, agent_id: str, task: Task, project: str) -> None:
        try:
            await self.db(self.queue.release, agent_id, task.id, claim=task.claim)
        except PermissionError:
            self.stats.stale_releases += 1
            return
        self.stats.released += 1
        self.readiness.notify()
