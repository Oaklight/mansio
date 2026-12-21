from pathlib import Path
import sys
import tempfile

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def test_flock_overlap_8x3() -> None:
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task
    from research.flock_comparator import FlockQueue

    tmp = Path(tempfile.mkdtemp())
    q: FlockQueue = FlockQueue(tmp / "queue")
    for proj in ["P1", "P2", "P3"]:
        for i, stage in enumerate(["stage0", "stage1", "stage2"]):
            q.add(Task(id=f"{proj}-{stage}", project_id=proj, title=f"{proj} {stage}", payload={"stage": stage}, requires=[f"{proj}-stage{i - 1}"] if i > 0 else []))
    specs = [
        AgentSpec("A", ["P1", "P2"], lambda t: f"done-{t.id}"),
        AgentSpec("B", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("C", ["P1"], lambda t: f"done-{t.id}"),
        AgentSpec("D", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("E", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("F", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("G", ["P2", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("H", ["P3"], lambda t: f"done-{t.id}"),
    ]
    res = BipartiteScheduler(q, specs).run(timeout_s=3)
    assert len(res) == 9
    assert len({r.task_id for r in res}) == 9
    assert all(r.task_id.startswith(r.project_id) for r in res)
    # deterministic stage ordering per project
    for proj in ["P1", "P2", "P3"]:
        stages = [r.task_id for r in sorted(res, key=lambda x: x.ts) if r.project_id == proj]
        assert stages == [f"{proj}-stage0", f"{proj}-stage1", f"{proj}-stage2"]


def test_isolation_no_cross_project_leak() -> None:
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task
    from research.flock_comparator import FlockQueue

    tmp = Path(tempfile.mkdtemp())
    q: FlockQueue = FlockQueue(tmp / "queue")
    q.add(Task(id="P1-t1", project_id="P1", title="p1 task"))
    specs = [AgentSpec("X", ["P2"], lambda t: f"done-{t.id}")]
    res = BipartiteScheduler(q, specs).run(timeout_s=1)
    assert len(res) == 0


def test_mailbox_overlap() -> None:
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db")
    for proj in ["P1", "P2"]:
        q.add(Task(id=f"{proj}-s0", project_id=proj, title=f"{proj} s0"))
    specs = [AgentSpec("A", ["P1", "P2"], lambda t: f"done-{t.id}"), AgentSpec("B", ["P2"], lambda t: f"done-{t.id}")]
    res = BipartiteScheduler(q, specs).run(timeout_s=3)
    assert len(res) == 2


def test_concurrent_claims_no_dup() -> None:
    """Many agents racing for same project should not duplicate."""
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task
    from research.flock_comparator import FlockQueue

    tmp = Path(tempfile.mkdtemp())
    q: FlockQueue = FlockQueue(tmp / "queue")
    for i in range(5):
        q.add(Task(id=f"P1-t{i}", project_id="P1", title=f"task {i}"))
    specs = [AgentSpec(f"A{i}", ["P1"], lambda t: f"done-{t.id}") for i in range(4)]
    res = BipartiteScheduler(q, specs).run(timeout_s=2)
    assert len(res) == 5
    assert len({r.task_id for r in res}) == 5


def test_provenance_manifest_exists() -> None:
    """Scheduler run writes events; verify provenance artifact."""
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task
    from research.flock_comparator import FlockQueue
    import json

    tmp = Path(tempfile.mkdtemp())
    q: FlockQueue = FlockQueue(tmp / "queue")
    q.add(Task(id="P1-s0", project_id="P1", title="p1 s0"))
    res = BipartiteScheduler(q, [AgentSpec("A", ["P1"], lambda t: "ok")]).run(timeout_s=1)
    assert len(res) == 1
    events = [json.loads(ln) for ln in open(tmp / "queue" / "events.log") if ln.strip()]
    assert any(e["op"] == "add" for e in events)
    assert any(e["op"] == "claim" for e in events)
    assert any(e["op"] == "done" for e in events)

def test_mailbox_dependency_order() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db")
    q.add(Task(id="P1-s0", project_id="P1", title="s0"))
    q.add(Task(id="P1-s1", project_id="P1", title="s1", requires=["P1-s0"]))
    c1 = q.claim("A", "P1")
    assert c1 is not None and c1.id == "P1-s0"
    # s1 blocked until s0 done
    c2 = q.claim("B", "P1")
    assert c2 is None
    q.done("A", "P1-s0", "ok", claim=c1.claim)
    c3 = q.claim("B", "P1")
    assert c3 is not None and c3.id == "P1-s1"


def test_stale_fence_rejected() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task
    import time

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=5000)
    q.add(Task(id="T1", project_id="P1", title="t1"))
    c_first = q.claim("A", "P1")
    time.sleep(5.2)
    c2 = q.claim("B", "P1")
    assert c2 is not None
    try:
        q.done("A", "T1", "stale", claim=c_first.claim)
        raise AssertionError("stale should be rejected")
    except (PermissionError, KeyError):
        pass


def test_release_requeues() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db")
    q.add(Task(id="T1", project_id="P1", title="t1"))
    c = q.claim("A", "P1")
    q.release("A", "T1", claim=c.claim)
    c = q.claim("B", "P1")
    assert c is not None and c.id == "T1"


def test_cross_thread_add() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task
    import threading

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db")
    q.add(Task(id="T0", project_id="P1", title="t0"))
    errs: list[str] = []

    def add_in_thread() -> None:
        try:
            q.add(Task(id="T1", project_id="P1", title="t1"))
        except Exception as e:
            errs.append(str(e))

    th = threading.Thread(target=add_in_thread)
    th.start()
    th.join()
    assert not errs, errs

def test_same_agent_stale_done_fenced() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=1000)
    q.add(Task(id="T3", project_id="P1", title="t3"))
    c1 = q.claim("A", "P1")
    assert c1 is not None
    import time
    time.sleep(1.3)
    c2 = q.claim("A", "P1")
    assert c2 is not None
    assert c2.claim.fence != c1.claim.fence  # type: ignore[union-attr]
    # stale receipt should be rejected
    try:
        q.done("A", "T3", "stale-A-outcome", claim=c1.claim)
        raise AssertionError("stale fence should be rejected")
    except PermissionError:
        pass
    # current receipt succeeds
    q.done("A", "T3", "new-A-outcome", claim=c2.claim)


def test_dependency_head_of_line_no_livelock() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db")
    q.add(Task(id="blocked", project_id="P1", title="blocked", requires=["never-done"]))
    q.add(Task(id="ready", project_id="P1", title="ready"))
    c = q.claim("A", "P1")
    assert c is not None and c.id == "ready"
    q.done("A", "ready", "ok", claim=c.claim)
    # blocked still pending, not dead
    import sqlite3
    con = sqlite3.connect(str(tmp / "mbox.db"))
    row = con.execute("SELECT status, attempt FROM mailbox_messages WHERE id='blocked'").fetchone()
    assert row[0] == "pending"
    assert row[1] == 0


def test_all_blocked_polls_no_attempt_inflation() -> None:
    """All-blocked dependency polling must not claim, inflate attempts, or dead-letter."""
    from mansio_v1.scheduler import MailboxQueue, Task
    import sqlite3
    import time

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=1000)
    q.add(Task(id="s0", project_id="P1", title="s0"))
    q.add(Task(id="s1", project_id="P1", title="s1", requires=["s0"]))
    c0 = q.claim("A", "P1")
    assert c0 is not None and c0.id == "s0"
    for _ in range(3):
        assert q.claim("B", "P1") is None
    con = sqlite3.connect(str(tmp / "mbox.db"))
    row = con.execute("SELECT status, attempt, fence FROM mailbox_messages WHERE id='s1'").fetchone()
    assert row == ("pending", 0, 0)
    con.close()
    # Consumer A's lease expires: next poll must recover s0, not dead-letter s1.
    time.sleep(1.2)
    c_recover = q.claim("B", "P1")
    assert c_recover is not None and c_recover.id == "s0"
    # c_recover has the current receipt for s0
    q.done("B", "s0", "ok", claim=c_recover.claim)
    c1 = q.claim("B", "P1")
    assert c1 is not None and c1.id == "s1"
    con = sqlite3.connect(str(tmp / "mbox.db"))
    row = con.execute("SELECT status, attempt FROM mailbox_messages WHERE id='s1'").fetchone()
    assert row == ("claimed", 1)
    con.close()


def test_mailbox_fence_is_mandatory() -> None:
    """done/release without a fence token must be rejected (no None bypass)."""
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=1000)
    q.add(Task(id="T1", project_id="P1", title="t1"))
    q.claim("A", "P1")
    for call in (lambda: q.done("A", "T1", "x"), lambda: q.release("A", "T1")):
        try:
            call()
            raise AssertionError("omitted fence must not be accepted")
        except TypeError:
            pass


def test_same_agent_stale_release_rejected() -> None:
    from mansio_v1.scheduler import MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=1000)
    q.add(Task(id="T3", project_id="P1", title="t3"))
    c1 = q.claim("A", "P1")
    assert c1 is not None
    import time

    time.sleep(1.3)
    c2 = q.claim("A", "P1")
    assert c2 is not None
    assert c2.claim.fence != c1.claim.fence
    # stale release with old receipt is rejected; live claim remains
    try:
        q.release("A", "T3", claim=c1.claim)
        raise AssertionError("stale release should be rejected")
    except PermissionError:
        pass
    assert q.claim("A", "P1") is None  # still held by c2
    q.done("A", "T3", "ok", claim=c2.claim)


def test_duplicate_agent_ids_rejected_for_single_flight() -> None:
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler
    from research.flock_comparator import FlockQueue

    tmp = Path(tempfile.mkdtemp())
    q = FlockQueue(tmp / "queue")
    try:
        BipartiteScheduler(q, [AgentSpec("A", ["P1"], lambda t: "x"), AgentSpec("A", ["P2"], lambda t: "x")])
        raise AssertionError("duplicate agent id must be rejected")
    except ValueError:
        pass


def test_flock_crash_recovery_requeues() -> None:
    from mansio_v1.scheduler import Task
    from research.flock_comparator import FlockQueue

    tmp = Path(tempfile.mkdtemp())
    q = FlockQueue(tmp / "queue")
    q.add(Task(id="P1-t1", project_id="P1", title="t1"))
    t = q.claim("A", "P1")
    assert t is not None and t.id == "P1-t1"
    q.crash_release("A")
    t2 = q.claim("B", "P1")
    assert t2 is not None and t2.id == "P1-t1"


def test_mailbox_overlap_8x3_full_e2e() -> None:
    """L2 MailboxQueue 8 agents x 3 projects dependent DAG via public L1 API."""
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, MailboxQueue, Task

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=5000)
    for proj in ["P1", "P2", "P3"]:
        for i, stage in enumerate(["stage0", "stage1", "stage2"]):
            q.add(
                Task(
                    id=f"{proj}-{stage}",
                    project_id=proj,
                    title=f"{proj} {stage}",
                    payload={"stage": stage},
                    requires=[f"{proj}-stage{i - 1}"] if i > 0 else [],
                )
            )
    specs = [
        AgentSpec("A", ["P1", "P2"], lambda t: f"done-{t.id}"),
        AgentSpec("B", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("C", ["P1"], lambda t: f"done-{t.id}"),
        AgentSpec("D", ["P1", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("E", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("F", ["P2"], lambda t: f"done-{t.id}"),
        AgentSpec("G", ["P2", "P3"], lambda t: f"done-{t.id}"),
        AgentSpec("H", ["P3"], lambda t: f"done-{t.id}"),
    ]
    res = BipartiteScheduler(q, specs).run(timeout_s=8)
    assert len(res) == 9
    assert len({r.task_id for r in res}) == 9
    assert all(r.task_id.startswith(r.project_id) for r in res)
    for proj in ["P1", "P2", "P3"]:
        stages = [r.task_id for r in sorted(res, key=lambda x: x.ts) if r.project_id == proj]
        assert stages == [f"{proj}-stage0", f"{proj}-stage1", f"{proj}-stage2"]


def test_drain_does_not_stop_with_busy_worker() -> None:
    """Drain heuristic must not stop while a worker is still running a task."""
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, MailboxQueue, Task
    import threading
    import time

    tmp = Path(tempfile.mkdtemp())
    q = MailboxQueue(tmp / "mbox.db", lease_ms=5000)

    def add_later() -> None:
        time.sleep(0.05)
        q.add(Task(id="P1-slow", project_id="P1", title="slow"))

    threading.Thread(target=add_later, daemon=True).start()
    specs = [
        AgentSpec("A", ["P1"], lambda t: (time.sleep(0.35), "done")[1]),
        AgentSpec("B", ["P2"], lambda t: "done"),
    ]
    res = BipartiteScheduler(q, specs).run(timeout_s=5, drain_idle_s=0.1)
    assert len(res) == 1
    assert res[0].task_id == "P1-slow"
    msg = q._mbox().get("P1-slow")
    assert msg is not None and msg.status == "acked"
