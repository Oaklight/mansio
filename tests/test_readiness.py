"""Correctness contracts for shared readiness hints (tiny offline cells only)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from mansio_v1.mailbox import (
    InboxActivity,
    InvalidTransition,
    Mailbox,
    RevisionConflict,
    StaleFence,
)
from mansio_v1.readiness import ReadinessHub, ReadinessSubscription, WaitStatus, _ScanRequest
from mansio_v1.scheduler import MailboxQueue, Task


def _run(coro) -> object:
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


def _body(requires: list[str] | None = None) -> str:
    return json.dumps({"title": "t", "payload": {}, "requires": requires or []})


def _queue(db: Path) -> MailboxQueue:
    return MailboxQueue(db, lease_ms=1000)


async def _claim_after_hint(
    subscription: ReadinessSubscription, queue: MailboxQueue, project: str
) -> tuple[WaitStatus, Task | None]:
    status = await subscription.wait()
    if status is WaitStatus.CLOSED:
        return status, None
    task = None
    try:
        task = queue.claim(subscription.agent_id, project)
    finally:
        subscription.claim_finished(claimed=task is not None)
    return status, task


def test_inbox_activity_is_batched_scoped_and_read_only(tmp_path: Path) -> None:
    db = str(tmp_path / "activity.db")
    with Mailbox(db) as mailbox:
        recipients = [f"r{i}" for i in range(1005)]
        with mailbox._tx() as conn:
            conn.executemany(
                "INSERT INTO mailbox_messages (id, recipient, sender, body, status, "
                "revision, attempt, fence, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, '', '', 'pending', 1, 0, 0, 1, 1)",
                [(f"m{i}", recipient) for i, recipient in enumerate(recipients)],
            )
        mailbox.enqueue("expired", "b", message_id="old")
        mailbox.claim("expired", "owner", lease_ms=1)
        time.sleep(0.002)
        statements: list[str] = []
        mailbox._conn.set_trace_callback(statements.append)
        activity = mailbox.inbox_activity([*recipients, "expired", "missing"])
        selects = [sql for sql in statements if sql.startswith("SELECT recipient")]
        assert len(selects) == 3  # 1006 recipients / 400-recipient chunks
        assert activity["r0"].pending == 1
        assert activity["r1004"].pending == 1
        assert activity["expired"].expired == 1
        assert "missing" not in activity
        assert mailbox.inbox_activity([]) == {}
        mailbox._conn.set_trace_callback(None)

        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            assert mailbox.inbox_activity(["r0"])["r0"].pending == 1
        finally:
            holder.execute("ROLLBACK")
            holder.close()


def test_blocked_scan_is_bounded_and_finds_ready_tail(tmp_path: Path) -> None:
    with Mailbox(tmp_path / "scan.db") as mailbox:
        for i in range(130):
            mailbox.enqueue("p", _body(["missing"]), message_id=f"b{i}")
        hub = ReadinessHub(tmp_path / "scan.db", page_size=64, max_scan_rows_per_project=128)
        blocked = hub._scan_project(
            mailbox, _ScanRequest("p", 0), InboxActivity(pending=130, expired=0)
        )
        assert blocked.ready == 0
        assert blocked.rows == 128
        assert blocked.cursor > 0
        assert not blocked.exhausted
        mailbox.enqueue("p", _body(), message_id="ready")
        found = hub._scan_project(
            mailbox, _ScanRequest("p", blocked.cursor), InboxActivity(pending=131, expired=0)
        )
        assert found.ready == 1
        assert found.rows == 3
        assert found.cursor > 0


def test_ready_hints_preserve_claim_ack_and_dependency_order(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "dag.db"
        queue = _queue(db)
        queue.add(Task(id="root", project_id="p", title="root"))
        queue.add(Task(id="child", project_id="p", title="child", requires=["root"]))
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.05)
        subscription = hub.subscribe("a", "p")
        async with hub:
            status, root = await _claim_after_hint(subscription, queue, "p")
            assert status is WaitStatus.READY
            assert root is not None and root.id == "root"
            queue.done("a", root.id, "ok", claim=root.claim)
            hub.notify()  # cross-project-safe invalidation after durable ACK
            status, child = await _claim_after_hint(subscription, queue, "p")
            assert status is WaitStatus.READY
            assert child is not None and child.id == "child"
            queue.done("a", child.id, "ok", claim=child.claim)
        assert queue._mbox().get("root").status == "acked"
        assert queue._mbox().get("child").status == "acked"
        queue._mbox().close()

    _run(scenario())


def test_blocked_rows_do_not_wake_or_inflate_attempts(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "blocked.db"
        queue = _queue(db)
        queue.add(Task(id="blocked", project_id="p", title="b", requires=["missing"]))
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        async with hub:
            waiter = asyncio.create_task(subscription.wait())
            await asyncio.sleep(0.06)
            assert not waiter.done()
            snapshot = hub.snapshot()
            assert snapshot["ready_hints"] == 0
            assert snapshot["rows_scanned"] > 0
            assert snapshot["backoffs"] >= 1
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
        row = queue._mbox().get("blocked")
        assert (row.status, row.attempt, row.fence) == ("pending", 0, 0)
        queue._mbox().close()

    _run(scenario())


def test_no_capacity_means_no_database_scan_until_waiter_arrives(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "capacity.db"
        queue = _queue(db)
        queue.add(Task(id="t", project_id="p", title="t"))
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        async with hub:
            await asyncio.sleep(0.04)
            assert hub.snapshot()["projects_scanned"] == 0
            assert hub.snapshot()["skipped_no_waiters"] >= 1
            status, task = await _claim_after_hint(subscription, queue, "p")
            assert status is WaitStatus.READY
            assert task is not None
            queue.done("a", "t", "ok", claim=task.claim)
        queue._mbox().close()

    _run(scenario())


def test_external_producer_is_reconciled_without_notify(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "external.db"
        with Mailbox(db):
            pass  # initialize schema without any pending row
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        async with hub:
            waiter = asyncio.create_task(subscription.wait())
            await asyncio.sleep(0.01)
            with Mailbox(db) as producer:
                producer.enqueue("p", _body(), message_id="external")
            assert await waiter is WaitStatus.READY
            queue = _queue(db)
            task = None
            try:
                task = queue.claim("a", "p")
            finally:
                subscription.claim_finished(claimed=task is not None)
            assert task is not None and task.id == "external"
            queue.done("a", task.id, "ok", claim=task.claim)
            queue._mbox().close()

    _run(scenario())

def test_cancellation_racing_dispatch_returns_hint_credit(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "cancel.db"
        queue = _queue(db)
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        async with hub:
            waiter = asyncio.create_task(subscription.wait())
            await asyncio.sleep(0)
            original = hub._dispatch

            def cancel_after_dispatch(sub, status) -> None:
                original(sub, status)
                waiter.cancel()

            hub._dispatch = cancel_after_dispatch
            queue.add(Task(id="t", project_id="p", title="t"))
            hub.notify()
            await asyncio.gather(waiter, return_exceptions=True)
            hub._dispatch = original
            assert hub.stats.cancelled_hints == 1
            assert hub._agents["a"].hint is None
            status, task = await _claim_after_hint(subscription, queue, "p")
            assert status is WaitStatus.READY
            assert task is not None
            queue.done("a", "t", "ok", claim=task.claim)
        queue._mbox().close()

    _run(scenario())


def test_agent_is_single_flight_across_project_subscriptions(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "single.db"
        queue = _queue(db)
        queue.add(Task(id="t1", project_id="p1", title="1"))
        queue.add(Task(id="t2", project_id="p2", title="2"))
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        first = hub.subscribe("a", "p1")
        second = hub.subscribe("a", "p2")
        async with hub:
            waits = [asyncio.create_task(first.wait()), asyncio.create_task(second.wait())]
            await asyncio.sleep(0.04)
            assert sum(wait.done() for wait in waits) == 1
            done_index = next(i for i, wait in enumerate(waits) if wait.done())
            subscriptions = [first, second]
            assert waits[done_index].result() is WaitStatus.READY
            subscriptions[done_index].claim_finished(claimed=False)
            other = waits[1 - done_index]
            assert await other is WaitStatus.READY
            subscriptions[1 - done_index].claim_finished(claimed=False)
        queue._mbox().close()

    _run(scenario())


def test_expired_claim_retry_recovers_and_stale_ack_is_rejected(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "expired.db"
        queue = _queue(db)
        queue.add(Task(id="t", project_id="p", title="t"))
        old_box = Mailbox(db)
        old = old_box.claim("p", "old-owner", lease_ms=1)
        assert old is not None
        await asyncio.sleep(0.003)
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        async with hub:
            status, task = await _claim_after_hint(subscription, queue, "p")
            assert status is WaitStatus.RETRY
            assert task is not None and task.id == "t"
            queue.done("a", "t", "new", claim=task.claim)
        with pytest.raises((StaleFence, RevisionConflict, InvalidTransition)):
            old_box.ack(old, result="stale")
        assert old_box.get("t").result == "new"
        old_box.close()
        queue._mbox().close()

    _run(scenario())


def test_close_wakes_waiters_and_outstanding_feedback_is_safe(tmp_path: Path) -> None:
    async def scenario() -> None:
        db = tmp_path / "close.db"
        queue = _queue(db)
        queue.add(Task(id="t", project_id="p", title="t"))
        hub = ReadinessHub(db, min_interval_s=0.005, max_interval_s=0.04)
        subscription = hub.subscribe("a", "p")
        waiting = hub.subscribe("b", "empty")
        before_threads = {thread.ident for thread in threading.enumerate()}
        await hub.start()
        status = await subscription.wait()
        assert status is WaitStatus.READY
        pending = asyncio.create_task(waiting.wait())
        await asyncio.sleep(0)
        await asyncio.gather(hub.close(), hub.close())  # concurrent close is safe
        assert await pending is WaitStatus.CLOSED
        with pytest.raises(RuntimeError, match="event-loop thread"):
            await asyncio.to_thread(subscription.claim_finished, claimed=False)
        subscription.claim_finished(claimed=False)  # close race: no raise/no leak
        assert hub._agents["a"].hint is None
        assert hub._agents["a"].available.is_set()
        assert await waiting.wait() is WaitStatus.CLOSED
        leaked = [
            thread.name
            for thread in threading.enumerate()
            if thread.ident not in before_threads and thread.name.startswith("mansio-readiness")
        ]
        assert leaked == []
        queue._mbox().close()

    _run(scenario())


def test_duplicate_subscription_and_feedback_contract(tmp_path: Path) -> None:
    async def scenario() -> None:
        hub = ReadinessHub(tmp_path / "contract.db")
        subscription = hub.subscribe("a", "p")
        with pytest.raises(ValueError):
            hub.subscribe("a", "p")
        async with hub:
            with pytest.raises(RuntimeError):
                subscription.claim_finished(claimed=False)
            waiter = asyncio.create_task(subscription.wait())
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError):
                await subscription.wait()
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
        with pytest.raises(RuntimeError):
            hub.subscribe("b", "p")

    _run(scenario())
