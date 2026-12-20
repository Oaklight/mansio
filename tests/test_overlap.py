from pathlib import Path
import tempfile


def test_flock_overlap_8x3() -> None:
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, FlockQueue, Task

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
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, FlockQueue, Task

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
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, FlockQueue, Task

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
    from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, FlockQueue, Task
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
