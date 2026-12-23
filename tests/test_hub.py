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
