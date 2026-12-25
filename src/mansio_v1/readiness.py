"""Shared, multiplexed mailbox readiness hints for many logical agents.

The hub owns only read-only scanning and adaptive wake scheduling. It never
claims, ACKs, releases, recovers, or executes agent work. Workers retain the
unchanged ``MailboxQueue``/``Mailbox`` durability and fencing paths.

A wait result is a hint, not delivery proof. Every :attr:`WaitStatus.READY` or
:attr:`WaitStatus.RETRY` result must be paired with exactly one
:meth:`ReadinessSubscription.claim_finished` call in ``finally``. READY means a
dependency-ready row was observed; RETRY means only an expired claim was
observed. Both permit the worker's normal claim attempt and differ only in
backoff policy. :attr:`WaitStatus.CLOSED` means no new claim may be started.

Periodic scans are authoritative: lost hints and external producers are
reconciled without requiring producer integration. One dedicated thread and
SQLite connection serve each hub; logical agents own no hub thread or
connection while idle.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Self

import mansio_v1.profiling as profiling
from mansio_v1.mailbox import InboxActivity, Mailbox


class WaitStatus(Enum):
    """Result of waiting for a readiness hint."""

    READY = "ready"
    RETRY = "retry"
    CLOSED = "closed"


@dataclass(slots=True)
class ReadinessStats:
    """Counters for diagnostics and formal benchmark provenance."""

    scans: int = 0
    db_scans: int = 0
    scan_errors: int = 0
    projects_scanned: int = 0
    rows_scanned: int = 0
    dependency_lookups: int = 0
    parse_errors: int = 0
    ready_hints: int = 0
    retry_hints: int = 0
    claimed_feedback: int = 0
    empty_feedback: int = 0
    backoffs: int = 0
    cancelled_hints: int = 0
    skipped_no_waiters: int = 0


@dataclass(frozen=True, slots=True)
class _ScanRequest:
    project_id: str
    cursor: int


@dataclass(frozen=True, slots=True)
class _ProjectScan:
    project_id: str
    cursor: int
    ready: int
    expired: int
    rows: int
    lookups: int
    parse_errors: int
    exhausted: bool


@dataclass(frozen=True, slots=True)
class _ScanResult:
    activity: dict[str, InboxActivity]
    projects: tuple[_ProjectScan, ...]


@dataclass(slots=True)
class _AgentState:
    available: asyncio.Event = field(default_factory=asyncio.Event)
    hint: ReadinessSubscription | None = None

    def __post_init__(self) -> None:
        self.available.set()


@dataclass(slots=True)
class _ProjectState:
    waiters: deque[ReadinessSubscription] = field(default_factory=deque)
    cursor: int = 0
    empty_streak: int = 0
    retry_handle: asyncio.TimerHandle | None = None


class ReadinessSubscription:
    """One logical agent's interest in one project inbox.

    A subscription has at most one outstanding :meth:`wait`. After READY or
    RETRY, call :meth:`claim_finished` exactly once around the worker's normal
    claim attempt. The hub uses this feedback to enforce agent single-flight
    and to back off stale/empty hints; it does not receive the claim receipt.
    """

    def __init__(self, hub: ReadinessHub, agent_id: str, project_id: str) -> None:
        self.hub = hub
        self.agent_id = agent_id
        self.project_id = project_id
        self.closed = False
        self._waiting = False
        self._notified = False
        self._future: asyncio.Future[None] | None = None
        self._last_status: WaitStatus | None = None

    async def wait(self) -> WaitStatus:
        """Wait for a hint, cancellation, subscription close, or hub close."""
        hub = self.hub
        hub._require_loop_thread()
        if self.closed or hub.closed:
            return WaitStatus.CLOSED
        if not hub.started:
            raise RuntimeError("ReadinessHub must be started before wait()")
        if self._waiting or self._notified:
            raise RuntimeError("subscription already has an outstanding hint/wait")
        self._waiting = True
        try:
            while True:
                agent = hub._agents[self.agent_id]
                if agent.hint is not None:
                    # Another project hint is outstanding for this logical agent.
                    await agent.available.wait()
                    if self.closed or hub.closed:
                        return WaitStatus.CLOSED
                    continue
                project = hub._projects[self.project_id]
                future = asyncio.get_running_loop().create_future()
                self._future = future
                project.waiters.append(self)
                hub._waiting_count += 1
                if hub._waiting_count == 1:
                    # New capacity must not inherit a long idle backoff.
                    hub._interval_s = hub.min_interval_s
                    if hub._wake is not None:
                        hub._wake.set()
                try:
                    await future
                finally:
                    self._future = None
                    if not self._notified:
                        try:
                            project.waiters.remove(self)
                        except ValueError:
                            pass
                        else:
                            hub._waiting_count -= 1
                if self.closed or hub.closed:
                    return WaitStatus.CLOSED
                assert self._notified and self._last_status is not None
                return self._last_status
        except asyncio.CancelledError:
            if self._notified:
                # Cancellation won the race after dispatch but before wait()
                # returned. No worker received a hint, so return the credit.
                hub._cancel_dispatched_hint(self)
            raise
        finally:
            self._waiting = False

    def claim_finished(self, *, claimed: bool) -> None:
        """Release the hint credit after the worker's claim attempt finishes.

        ``claimed`` is ``task is not None``; claim exceptions use ``False``.
        This method neither receives nor alters the durable claim receipt.
        """
        self.hub._claim_finished(self, claimed=claimed)

    def close(self) -> None:
        """Close this subscription; an outstanding hint must be finished first."""
        self.hub._close_subscription(self)


class ReadinessHub:
    """Multiplex readiness for any number of logical ``(agent, project)`` pairs.

    Use as an async context manager. Subscriptions may be registered before
    startup or dynamically from the hub's event-loop thread. ``notify`` is
    thread-safe and optional; periodic fallback scans always remain active.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        min_interval_s: float = 0.02,
        max_interval_s: float = 1.0,
        page_size: int = 64,
        max_scan_rows_per_project: int = 256,
        max_projects_per_scan: int = 128,
        max_hints_per_scan: int = 256,
        local_write_admission: bool = False,
    ) -> None:
        if min_interval_s <= 0 or max_interval_s < min_interval_s:
            raise ValueError("require 0 < min_interval_s <= max_interval_s")
        if page_size < 1 or max_scan_rows_per_project < 1:
            raise ValueError("scan sizes must be positive")
        if max_projects_per_scan < 1 or max_hints_per_scan < 1:
            raise ValueError("scan/hint bounds must be positive")
        self.db_path = str(db_path)
        self.min_interval_s = min_interval_s
        self.max_interval_s = max_interval_s
        self.page_size = page_size
        self.max_scan_rows_per_project = max_scan_rows_per_project
        self.max_projects_per_scan = max_projects_per_scan
        self.max_hints_per_scan = max_hints_per_scan
        self.local_write_admission = local_write_admission
        self.stats = ReadinessStats()
        self._agents: dict[str, _AgentState] = {}
        self._projects: dict[str, _ProjectState] = {}
        self._subscriptions: dict[tuple[str, str], ReadinessSubscription] = {}
        self._scan_cursor = 0
        self._waiting_count = 0
        self._interval_s = min_interval_s
        self._wake: asyncio.Event | None = None
        self._runner: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._mailbox: Mailbox | None = None  # accessed only by executor thread
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._lock = threading.Lock()
        self._close_lock = asyncio.Lock()
        self._notify_requested = False
        self.started = False
        self.closed = False

    def subscribe(self, agent_id: str, project_id: str) -> ReadinessSubscription:
        """Register one unique logical-agent/project pair."""
        if not agent_id or not project_id:
            raise ValueError("agent_id and project_id must be non-empty")
        self._require_loop_thread(allow_before_start=True)
        if self.closed:
            raise RuntimeError("ReadinessHub is closed")
        key = (agent_id, project_id)
        if key in self._subscriptions:
            raise ValueError(f"duplicate subscription: {key!r}")
        subscription = ReadinessSubscription(self, agent_id, project_id)
        self._subscriptions[key] = subscription
        self._agents.setdefault(agent_id, _AgentState())
        self._projects.setdefault(project_id, _ProjectState())
        return subscription

    async def start(self) -> Self:
        """Start the single scanner task and its dedicated DB thread."""
        self._require_loop_thread(allow_before_start=True)
        if self.closed:
            raise RuntimeError("ReadinessHub is closed")
        if self.started:
            return self
        self.started = True
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._wake = asyncio.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="mansio-readiness",
            initializer=profiling.context_initializer() if profiling.is_enabled() else None,
        )
        self._runner = asyncio.create_task(self._run(), name="mansio-readiness")
        with self._lock:
            requested = self._notify_requested
        if requested:
            self._notify_on_loop()
        return self

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    def notify(self, agent_id: str | None = None, project_id: str | None = None) -> None:
        """Thread-safe hint to rescan; never a delivery or durability signal.

        Identity-specific hints clear only that project's backoff; an
        identity-free hint clears all projects. Cross-project dependency changes
        are always reconciled by the periodic fallback scan. Unknown identities
        are harmless because the database remains authoritative.
        """
        if (agent_id is None) != (project_id is None):
            raise ValueError("agent_id and project_id must be supplied together")
        with self._lock:
            if self.closed:
                return
            self._notify_requested = True
            loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._notify_on_loop, agent_id, project_id)
            except RuntimeError:
                pass  # loop closed during interpreter shutdown

    def snapshot(self) -> dict[str, object]:
        """Return a point-in-time diagnostic counter snapshot."""
        result: dict[str, object] = asdict(self.stats)
        result.update(
            subscriptions=len(self._subscriptions),
            projects=len(self._projects),
            waiters=sum(len(project.waiters) for project in self._projects.values()),
            interval_s=self._interval_s,
            started=self.started,
            closed=self.closed,
        )
        return result

    async def close(self) -> None:
        """Stop scanning, wake every waiter as CLOSED, and close the DB thread."""
        self._require_loop_thread(allow_before_start=True)
        async with self._close_lock:
            await self._close_impl()

    async def _close_impl(self) -> None:
        with self._lock:
            if self.closed and self._runner is None:
                return
            self.closed = True
            self._notify_requested = False
        for subscription in list(self._subscriptions.values()):
            subscription.closed = True
            future = subscription._future
            if future is not None and not future.done():
                future.set_result(None)
        for agent in self._agents.values():
            agent.available.set()
        for project in self._projects.values():
            project.waiters.clear()
            if project.retry_handle is not None:
                project.retry_handle.cancel()
                project.retry_handle = None
        self._waiting_count = 0
        if self._wake is not None:
            self._wake.set()
        runner = self._runner
        if runner is not None:
            await runner
        executor = self._executor
        if executor is not None:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(executor, self._close_mailbox)
            executor.shutdown(wait=True)
            self._executor = None
        self._runner = None
        self._loop = None
        # Retain the owning thread identity after close: late claim_finished
        # must release credit on that thread, not mutate state from any thread.

    # -- event-loop state -------------------------------------------------

    def _require_loop_thread(self, *, allow_before_start: bool = False) -> None:
        if self._loop_thread is not None and threading.get_ident() != self._loop_thread:
            raise RuntimeError("this operation requires the ReadinessHub event-loop thread")
        if not allow_before_start and not self.started:
            raise RuntimeError("ReadinessHub is not started")

    def _notify_on_loop(
        self, agent_id: str | None = None, project_id: str | None = None
    ) -> None:
        with self._lock:
            self._notify_requested = False
        if self.closed:
            return
        projects = (
            list(self._projects.values())
            if project_id is None
            else [self._projects[project_id]]
            if project_id in self._projects
            else []
        )
        _ = agent_id
        for project in projects:
            if project.retry_handle is not None:
                project.retry_handle.cancel()
                project.retry_handle = None
        self._interval_s = self.min_interval_s
        if self._wake is not None:
            self._wake.set()

    def _take_waiter(self, project: _ProjectState) -> ReadinessSubscription | None:
        skipped: list[ReadinessSubscription] = []
        try:
            while project.waiters:
                subscription = project.waiters.popleft()
                if subscription.closed:
                    self._waiting_count -= 1
                    continue
                agent = self._agents[subscription.agent_id]
                if agent.hint is not None:
                    skipped.append(subscription)
                    continue
                self._waiting_count -= 1
                return subscription
            return None
        finally:
            project.waiters.extendleft(reversed(skipped))
            self._waiting_count += len(skipped)

    @profiling.instrument("readiness", inherit=False)
    def _dispatch(self, subscription: ReadinessSubscription, status: WaitStatus) -> None:
        agent = self._agents[subscription.agent_id]
        assert agent.hint is None and subscription._future is not None
        agent.hint = subscription
        agent.available.clear()
        subscription._notified = True
        subscription._last_status = status
        future = subscription._future
        if not future.done():
            future.set_result(None)
        if status is WaitStatus.READY:
            self.stats.ready_hints += 1
        else:
            self.stats.retry_hints += 1

    def _cancel_dispatched_hint(self, subscription: ReadinessSubscription) -> None:
        agent = self._agents.get(subscription.agent_id)
        if agent is None or agent.hint is not subscription:
            return
        agent.hint = None
        agent.available.set()
        subscription._notified = False
        subscription._last_status = None
        self.stats.cancelled_hints += 1
        self._notify_on_loop(subscription.agent_id, subscription.project_id)

    @profiling.instrument("readiness", inherit=False)
    def _claim_finished(self, subscription: ReadinessSubscription, *, claimed: bool) -> None:
        self._require_loop_thread()
        if not subscription._notified:
            raise RuntimeError("claim_finished requires an outstanding READY/RETRY hint")
        agent = self._agents[subscription.agent_id]
        if agent.hint is not subscription:
            raise RuntimeError("hint credit belongs to another subscription")
        agent.hint = None
        agent.available.set()
        subscription._notified = False
        status = subscription._last_status
        subscription._last_status = None
        if self.closed or subscription.closed:
            return
        project = self._projects[subscription.project_id]
        if claimed:
            self.stats.claimed_feedback += 1
            project.empty_streak = 0
            if project.retry_handle is not None:
                project.retry_handle.cancel()
                project.retry_handle = None
            self._notify_on_loop(subscription.agent_id, subscription.project_id)
            return
        self.stats.empty_feedback += 1
        minimum = self.min_interval_s * (2 if status is WaitStatus.RETRY else 1)
        self._schedule_backoff(subscription.project_id, minimum=minimum)

    def _schedule_backoff(self, project_id: str, *, minimum: float | None = None) -> None:
        project = self._projects[project_id]
        project.empty_streak += 1
        exponent = max(0, project.empty_streak - 1)
        floor = self.min_interval_s if minimum is None else minimum
        delay = min(self.max_interval_s, max(floor, self.min_interval_s * (2**exponent)))
        self.stats.backoffs += 1
        if project.retry_handle is not None:
            project.retry_handle.cancel()
        project.retry_handle = asyncio.get_running_loop().call_later(
            delay, self._retry_project, project_id
        )

    def _retry_project(self, project_id: str) -> None:
        project = self._projects.get(project_id)
        if project is not None:
            project.retry_handle = None
        if self._wake is not None and not self.closed:
            self._wake.set()

    def _close_subscription(self, subscription: ReadinessSubscription) -> None:
        self._require_loop_thread(allow_before_start=True)
        if subscription.closed:
            return
        if subscription._notified:
            raise RuntimeError("finish the outstanding hint before closing subscription")
        subscription.closed = True
        future = subscription._future
        if future is not None and not future.done():
            future.set_result(None)
        self._subscriptions.pop((subscription.agent_id, subscription.project_id), None)

    # -- scanner ----------------------------------------------------------

    async def _run(self) -> None:
        assert self._wake is not None
        while not self.closed:
            self._wake.clear()
            await self._scan_once()
            if self.closed:
                break
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._interval_s)
            except TimeoutError:
                pass

    async def _scan_once(self) -> None:
        self.stats.scans += 1
        project_ids = list(self._projects)
        if not project_ids:
            self._backoff_idle()
            return
        if self._waiting_count == 0:
            # Saturated logical agents need no readiness reads. Claim feedback
            # or a new waiter explicitly wakes the scanner.
            self.stats.skipped_no_waiters += 1
            self._backoff_idle()
            return
        start = self._scan_cursor % len(project_ids)
        ordered = project_ids[start:] + project_ids[:start]
        self._scan_cursor = (start + self.max_projects_per_scan) % len(project_ids)
        now = time.monotonic()
        candidates = [
            _ScanRequest(project_id, self._projects[project_id].cursor)
            for project_id in ordered
            if self._projects[project_id].retry_handle is None
            or self._projects[project_id].retry_handle.when() <= now
        ]
        loop = asyncio.get_running_loop()
        assert self._executor is not None
        self.stats.db_scans += 1
        try:
            result = await loop.run_in_executor(
                self._executor, self._scan_sync, ordered, candidates
            )
        except Exception:  # noqa: BLE001 - scanner errors are observed and retried
            self.stats.scan_errors += 1
            self._backoff_idle()
            return
        scanned_ids: set[str] = set()
        hints = 0
        more_hints = False
        for scan in result.projects:
            scanned_ids.add(scan.project_id)
            project = self._projects[scan.project_id]
            project.cursor = scan.cursor
            self.stats.projects_scanned += 1
            self.stats.rows_scanned += scan.rows
            self.stats.dependency_lookups += scan.lookups
            self.stats.parse_errors += scan.parse_errors
            if scan.ready:
                project.empty_streak = 0
                if project.retry_handle is not None:
                    project.retry_handle.cancel()
                    project.retry_handle = None
            elif scan.exhausted and not scan.expired:
                self._schedule_backoff(scan.project_id)
            if hints >= self.max_hints_per_scan:
                more_hints = more_hints or (
                    bool(scan.ready or scan.expired) and self._has_eligible_waiter(project)
                )
                continue
            ready_left = scan.ready
            retry_left = 1 if scan.expired else 0
            while ready_left + retry_left > 0 and hints < self.max_hints_per_scan:
                subscription = self._take_waiter(project)
                if subscription is None:
                    break
                if ready_left:
                    self._dispatch(subscription, WaitStatus.READY)
                    ready_left -= 1
                else:
                    self._dispatch(subscription, WaitStatus.RETRY)
                    retry_left -= 1
                hints += 1
            more_hints = more_hints or bool(
                (ready_left or retry_left) and self._has_eligible_waiter(project)
            )
        active_unscanned = any(
            project_id not in scanned_ids
            and project_id in result.activity
            and self._projects[project_id].retry_handle is None
            for project_id in ordered
        )
        more_rows = any(
            not scan.exhausted and not scan.ready for scan in result.projects
        )
        if hints or active_unscanned or more_rows:
            # Rotate/continue bounded work without spinning on blocked inboxes.
            self._interval_s = self.min_interval_s
        else:
            self._backoff_idle()
        if more_hints and not self.closed and self._wake is not None:
            self._wake.set()

    def _has_eligible_waiter(self, project: _ProjectState) -> bool:
        return any(
            not subscription.closed
            and self._agents[subscription.agent_id].hint is None
            for subscription in project.waiters
        )

    def _backoff_idle(self) -> None:
        self._interval_s = min(
            self.max_interval_s, max(self.min_interval_s, self._interval_s * 1.5)
        )

    def _get_mailbox(self) -> Mailbox:
        if self._mailbox is None:
            self._mailbox = Mailbox(
                self.db_path, local_write_admission=self.local_write_admission
            )
        return self._mailbox

    def _close_mailbox(self) -> None:
        if self._mailbox is not None:
            self._mailbox.close()
            self._mailbox = None

    @profiling.instrument("readiness", inherit=False)
    def _scan_sync(
        self, recipients: list[str], candidates: list[_ScanRequest]
    ) -> _ScanResult:
        mailbox = self._get_mailbox()
        activity = mailbox.inbox_activity(recipients)
        scans: list[_ProjectScan] = []
        for request in candidates:
            state = activity.get(request.project_id)
            if state is None:
                continue
            scans.append(self._scan_project(mailbox, request, state))
            if len(scans) >= self.max_projects_per_scan:
                break
        return _ScanResult(activity=activity, projects=tuple(scans))

    def _scan_project(
        self, mailbox: Mailbox, request: _ScanRequest, activity: InboxActivity
    ) -> _ProjectScan:
        if not activity.pending:
            return _ProjectScan(
                request.project_id, 0, 0, activity.expired, 0, 0, 0, True
            )
        cursor = request.cursor
        initial_cursor = cursor
        wrapped = False
        rows = 0
        lookups = 0
        parse_errors = 0
        while rows < self.max_scan_rows_per_project:
            page_after = cursor
            page = mailbox.peek_pending(
                request.project_id, limit=self.page_size, after_rowid=cursor
            )
            if not page:
                if initial_cursor and not wrapped:
                    cursor = 0
                    initial_cursor = 0
                    wrapped = True
                    continue
                return _ProjectScan(
                    request.project_id, 0, 0, activity.expired,
                    rows, lookups, parse_errors, True,
                )
            rows += len(page)
            parsed: list[tuple[object, list[str]]] = []
            for ref in page:
                try:
                    body = json.loads(ref.body)
                    requires = body.get("requires", [])
                    if not isinstance(requires, list) or not all(
                        isinstance(dep, str) for dep in requires
                    ):
                        raise ValueError("requires must be a list of strings")
                    parsed.append((ref, requires))
                except (ValueError, TypeError, AttributeError):
                    # Conservatively wake the worker; its unchanged claim path
                    # owns parsing/error behavior. A hint never alters the row.
                    parse_errors += 1
                    parsed.append((ref, []))
            wanted = {dep for _, dependencies in parsed for dep in dependencies}
            acked = mailbox.acked_ids(wanted) if wanted else set()
            lookups += 1
            ready = sum(
                all(dep in acked for dep in dependencies)
                for _, dependencies in parsed
            )
            if ready:
                # Re-read the ready page on the next scan so unused wake credits
                # remain available; already scanned blocked prefixes stay behind.
                return _ProjectScan(
                    request.project_id, page_after, ready, activity.expired,
                    rows, lookups, parse_errors, len(page) < self.page_size,
                )
            cursor = page[-1].rowid
            if len(page) < self.page_size:
                if initial_cursor and not wrapped:
                    cursor = 0
                    initial_cursor = 0
                    wrapped = True
                    continue
                return _ProjectScan(
                    request.project_id, 0, 0, activity.expired,
                    rows, lookups, parse_errors, True,
                )
        return _ProjectScan(
            request.project_id, cursor, 0, activity.expired,
            rows, lookups, parse_errors, False,
        )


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



__all__ = [
    "ReadinessHub",
    "ReadinessStats",
    "ReadinessSubscription",
    "WaitStatus",
    "DirectReadiness",
    "DirectSubscription",
]
