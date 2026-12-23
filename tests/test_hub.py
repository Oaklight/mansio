"""AgentHub: shared poller, bounded connections, independent processes,
missed-hint reconciliation, lease recovery and fencing (light, local)."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

from mansio_v1.hub import AgentHub
from mansio_v1.mailbox import Mailbox
from mansio_v1.scheduler import MailboxQueue, Task


def _add(q: MailboxQueue, tid: str, project: str, requires: list[str] | None = None) -> None:
    q.add(Task(id=tid, project_id=project, title=tid, requires=requires or []))


def _run(hub: AgentHub, until, timeout_s: float = 10.0) -> None:
    async def main() -> None:
        runner = asyncio.ensure_future(hub.run(timeout_s=timeout_s))
        t0 = time.monotonic()
        while not until() and time.monotonic() - t0 < timeout_s:
            await asyncio.sleep(0.01)
        hub.stop()
        await runner

    asyncio.run(main())


def test_many_agents_few_connections_and_dependency_order(tmp_path: Path) -> None:
    q = MailboxQueue(tmp_path / "m.db", lease_ms=5000)
    order: list[str] = []
    hub = AgentHub(q, db_threads=3, poll_interval_s=0.01)

    async def fn(task: Task) -> str:
        await asyncio.sleep(0.005)
        order.append(task.id)
        return "r:" + task.id

    for i in range(60):  # 60 agents, 20 projects
        hub.register(f"a{i}", [f"p{i % 20}", f"p{(i + 1) % 20}"], fn)
    _add(q, "t-b", "p1", requires=["t-a"])
    _add(q, "t-a", "p0")
    for i in range(2, 20):
        _add(q, f"t{i}", f"p{i}")
    _run(hub, lambda: len(order) == 20)
    assert len(order) == 20
    assert order.index("t-a") < order.index("t-b")
    assert hub.stats.done == 20 and hub.stats.stale_acks == 0
    assert hub.stats.claim_attempts < 60  # not one attempt per agent per tick
    with Mailbox(str(tmp_path / "m.db")) as mb:
        assert {m.status for m in mb.list_messages()} == {"acked"}
        assert mb.get("t-a").result == "r:t-a"
    assert threading.active_count() == 1  # pools shut down


def test_sync_fn_runs_on_work_threads(tmp_path: Path) -> None:
    q = MailboxQueue(tmp_path / "m.db", lease_ms=5000)
    hub = AgentHub(q, db_threads=2, work_threads=2, poll_interval_s=0.01)
    seen: set[str] = set()

    def fn(task: Task) -> str:
        seen.add(threading.current_thread().name)
        return "ok"

    hub.register("a", ["p"], fn)
    for i in range(3):
        _add(q, f"t{i}", "p")
    _run(hub, lambda: hub.stats.done == 3)
    assert hub.stats.done == 3
    assert all(n.startswith("hub-work") for n in seen)


def test_missed_hint_and_external_producer_are_reconciled(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.02)
    done: list[str] = []

    async def fn(task: Task) -> str:
        done.append(task.id)
        return "x"

    hub.register("a", ["p"], fn)

    def producer() -> None:  # another connection, no notify() ever called
        time.sleep(0.1)
        with Mailbox(str(db)) as mb:
            mb.enqueue("p", '{"title":"t","payload":{},"requires":[]}', sender="p", message_id="late")

    th = threading.Thread(target=producer)
    th.start()
    _run(hub, lambda: done == ["late"])
    th.join()
    assert done == ["late"]


def test_independent_process_style_claimer_never_double_acks(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    hub = AgentHub(q, db_threads=2, poll_interval_s=0.01)
    hub_done: list[str] = []
    ext_done: list[str] = []

    async def fn(task: Task) -> str:
        hub_done.append(task.id)
        return "hub"

    hub.register("h1", ["p"], fn)
    hub.register("h2", ["p"], fn)
    for i in range(40):
        _add(q, f"t{i}", "p")
    stop = threading.Event()

    def external() -> None:
        eq = MailboxQueue(db, lease_ms=5000)
        while not stop.is_set():
            t = eq.claim("ext", "p")
            if t is None:
                time.sleep(0.005)
                continue
            eq.done("ext", t.id, "ext", claim=t.claim)
            ext_done.append(t.id)

    th = threading.Thread(target=external)
    th.start()
    _run(hub, lambda: len(hub_done) + len(ext_done) >= 40)
    stop.set()
    th.join()
    assert sorted(hub_done + ext_done) == sorted(f"t{i}" for i in range(40))
    assert hub.stats.stale_acks == 0


def test_expired_lease_is_recovered_and_stale_ack_fenced(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=1000)
    _add(q, "t0", "p")
    dead = q.claim("crashed", "p")  # a crashed peer holds the lease and never acks
    assert dead is not None
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.02)
    done: list[str] = []

    async def fn(task: Task) -> str:
        done.append(task.id)
        return "recovered"

    hub.register("a", ["p"], fn)
    _run(hub, lambda: done == ["t0"], timeout_s=6.0)
    assert done == ["t0"] and hub.stats.recoveries >= 1
    try:
        q.done("crashed", "t0", "late", claim=dead.claim)
        raise AssertionError("stale ack accepted")
    except PermissionError:
        pass
    with Mailbox(str(db)) as mb:
        assert mb.get("t0").result == "recovered"


# -- failure, shutdown and fairness behaviour (review questions) -------------


def _status(db: Path, tid: str):
    with Mailbox(str(db)) as mb:
        m = mb.get(tid)
        return m.status, m.fence, m.result


def test_agent_exception_acks_error_outcome(tmp_path: Path) -> None:
    """Same contract as BipartiteScheduler: an exception is ACKed as ``error:<exc>``."""
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.01)

    async def boom(task: Task) -> str:
        raise RuntimeError("bad")

    hub.register("a", ["p"], boom)
    _add(q, "t0", "p")
    _run(hub, lambda: hub.stats.done == 1)
    assert _status(db, "t0") == ("acked", 1, "error:bad")


def test_cancel_inflight_releases_claim_and_fences_old_receipt(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=60000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.01)
    started = threading.Event()
    claimed: list[Task] = []

    async def slow(task: Task) -> str:
        claimed.append(task)
        started.set()
        await asyncio.sleep(30)
        return "never"

    hub.register("a", ["p"], slow)
    _add(q, "t0", "p")

    async def main() -> None:
        runner = asyncio.ensure_future(hub.run(timeout_s=20))
        while not started.is_set():
            await asyncio.sleep(0.01)
        hub.stop(cancel_inflight=True)
        await runner

    asyncio.run(main())
    status, fence, _ = _status(db, "t0")
    assert status == "pending" and fence == 2  # released at once, not left to expiry
    assert hub.stats.released == 1
    try:
        q.done("a", "t0", "late", claim=claimed[0].claim)
        raise AssertionError("stale ack accepted")
    except PermissionError:
        pass


def test_default_shutdown_lets_inflight_task_finish_and_ack(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.01)
    started = threading.Event()

    async def fn(task: Task) -> str:
        started.set()
        await asyncio.sleep(0.2)
        return "finished"

    hub.register("a", ["p"], fn)
    _add(q, "t0", "p")

    async def main() -> None:
        runner = asyncio.ensure_future(hub.run(timeout_s=20))
        while not started.is_set():
            await asyncio.sleep(0.01)
        hub.stop()
        await runner

    asyncio.run(main())
    assert _status(db, "t0") == ("acked", 1, "finished")


def test_async_timeout_releases_and_another_agent_retries(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=60000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.01, task_timeout_s=0.2)
    calls: list[str] = []

    async def fn(task: Task) -> str:
        calls.append(task.id)
        if len(calls) == 1:
            await asyncio.sleep(5)  # hangs: times out
        return "second"

    hub.register("a", ["p"], fn)
    _add(q, "t0", "p")
    _run(hub, lambda: hub.stats.done == 1)
    assert hub.stats.timeouts == 1 and hub.stats.released == 1
    assert _status(db, "t0") == ("acked", 3, "second")  # claim, release, claim


def test_fairness_with_fewer_db_threads_than_busy_agents(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=20000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.01)
    per_project: dict[str, int] = {}

    async def fn(task: Task) -> str:
        await asyncio.sleep(0.02)
        per_project[task.project_id] = per_project.get(task.project_id, 0) + 1
        return "x"

    for i in range(30):
        hub.register(f"a{i}", [f"p{i % 10}"], fn)
    for p in range(10):
        for k in range(4):
            _add(q, f"t{p}-{k}", f"p{p}")
    _run(hub, lambda: hub.stats.done == 40, timeout_s=20)
    assert per_project == {f"p{p}": 4 for p in range(10)}  # no project starved


def test_stale_pending_counts_cost_one_claim_per_interval(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.02)
    real = Mailbox.pending_counts
    monkeypatch.setattr(Mailbox, "pending_counts", lambda self, recipients=None: {**real(self, recipients), "ghost": 50})
    done: list[str] = []

    async def fn(task: Task) -> str:
        done.append(task.id)
        return "x"

    for i in range(5):
        hub.register(f"g{i}", ["ghost"], fn)
    hub.register("a", ["p"], fn)
    _add(q, "t0", "p")
    t0 = time.monotonic()
    _run(hub, lambda: done == ["t0"])
    # ghost inbox is over-reported 50x but is probed at most once per tick
    ticks = hub.stats.ticks
    assert done == ["t0"]
    assert hub.stats.empty_claims <= ticks
    assert time.monotonic() - t0 < 5


def test_hub_in_a_second_process_shares_the_database(tmp_path: Path) -> None:
    import subprocess
    import sys

    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=5000)
    for i in range(30):
        _add(q, f"t{i}", "p")
    child = f"""
import asyncio, sys
from pathlib import Path
from mansio_v1.hub import AgentHub
from mansio_v1.scheduler import MailboxQueue
hub = AgentHub(MailboxQueue(Path({str(db)!r}), lease_ms=5000), db_threads=2, poll_interval_s=0.01)
async def fn(task):
    await asyncio.sleep(0.01)
    return "child"
hub.register("c1", ["p"], fn)
hub.register("c2", ["p"], fn)
asyncio.run(hub.run(timeout_s=2.5))
print(hub.stats.done, hub.stats.stale_acks)
"""
    proc = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, text=True)
    hub = AgentHub(q, db_threads=2, poll_interval_s=0.01)

    async def fn(task: Task) -> str:
        await asyncio.sleep(0.01)
        return "parent"

    hub.register("p1", ["p"], fn)
    hub.register("p2", ["p"], fn)
    _run(hub, lambda: False, timeout_s=2.5)
    out, _ = proc.communicate(timeout=20)
    child_done, child_stale = map(int, out.split())
    assert child_done + hub.stats.done == 30
    assert child_stale == 0 and hub.stats.stale_acks == 0
    with Mailbox(str(db)) as mb:
        assert {m.status for m in mb.list_messages()} == {"acked"}


def test_notify_without_running_loop_is_a_noop_and_polling_still_delivers(tmp_path: Path) -> None:
    q = MailboxQueue(tmp_path / "m.db", lease_ms=5000)
    hub = AgentHub(q, db_threads=1, poll_interval_s=0.05)
    hub.notify()  # no loop yet: lost hint
    done: list[str] = []

    async def fn(task: Task) -> str:
        done.append(task.id)
        return "x"

    hub.register("a", ["p"], fn)
    _add(q, "t0", "p")
    _run(hub, lambda: done == ["t0"])
    assert done == ["t0"]


def test_scoped_scan_queries_use_the_inbox_index_and_ignore_history(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    q = MailboxQueue(db, lease_ms=1000)
    for i in range(50):
        _add(q, f"h{i}", "hist")  # an unrelated inbox with history
    for i in range(3):
        _add(q, f"t{i}", "p")
    claimed = q.claim("x", "p")
    assert claimed is not None
    with Mailbox(str(db)) as mb:
        assert mb.pending_counts(["p", "nobody"]) == {"p": 2}
        assert mb.pending_counts() == {"hist": 50, "p": 2}
        assert mb.expired_recipients(["p", "hist"]) == set()
        plan = " ".join(
            str(r[3]) for r in mb._conn.execute(
                "EXPLAIN QUERY PLAN SELECT recipient, COUNT(*) FROM mailbox_messages "
                "WHERE recipient IN (?, ?) AND status = 'pending' GROUP BY recipient", ["p", "q"]
            )
        )
        assert "idx_mailbox_messages_inbox" in plan and "recipient=? AND status=?" in plan
    time.sleep(1.1)
    with Mailbox(str(db)) as mb:
        assert mb.expired_recipients(["p", "hist"]) == {"p"}
