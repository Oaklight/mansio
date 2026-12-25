"""Fast checks for the Stage-A harness: workload determinism, queue contract parity,
loop equivalence with the production BipartiteScheduler."""

from __future__ import annotations

import json
import threading
import time

import pytest
from research.v1_scale.queues import StaleAck, make_system
from research.v1_scale.runner import Cell, hist_merge, hist_summary, matrix
from research.v1_scale.shard import Hist, Stats
from research.v1_scale.workload import Params, build, membership, output_of

from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, MailboxQueue, Task


def test_workload_deterministic_and_wellformed():
    a, b = build(Params(32, 7)), build(Params(32, 7))
    assert [t.id for t in a.tasks] == [t.id for t in b.tasks]
    assert a.expected == b.expected
    assert len(a.tasks) == 12 * 32
    ids = {t.id for t in a.tasks}
    pos = {t.id: i for i, t in enumerate(a.tasks)}
    for t in a.tasks:
        assert all(d in ids and pos[d] < pos[t.id] for d in t.deps)
    assert a.meta["cross_project_deps"] > 0
    assert build(Params(32, 8)).expected != a.expected


def test_membership_degree_two_and_overlap():
    projects, agents = membership(128)
    assert len(projects) == 32
    assert all(len(set(v)) == 2 for v in agents.values())


def test_cross_project_dep_crosses_projects():
    w = build(Params(32, 3))
    spec = w.spec()
    crossing = [
        t
        for t in w.tasks
        if len(t.deps) == 2
        and spec[t.deps[0]].project != t.project
        or len(t.deps) == 2
        and spec[t.deps[1]].project != t.project
    ]
    assert crossing


@pytest.mark.parametrize("name", ["mansio", "indexed", "indexed_pl"])
def test_queue_contract(tmp_path, name):
    from research.v1_scale.workload import TaskSpec

    s = make_system(name, tmp_path / "q.db", 1000)
    s.setup()
    h = s.handle()
    root = TaskSpec("t0", "p", 0, 0, (), 0.0, 0.0)
    child = TaskSpec("t1", "p", 0, 1, ("t0",), 0.0, 0.0)
    h.add(child)
    h.add(root)
    h.add(root)  # idempotent
    assert h.claim("a1", "q") is None  # wrong project
    g = h.claim("a1", "p")
    assert g.task_id == "t0" and g.fence == 1
    assert h.claim("a2", "p") is None  # child blocked, root claimed
    h.done("a1", g, "R0")
    assert h.result_of("t0") == "R0"
    g1 = h.claim("a2", "p")
    assert g1.task_id == "t1" and g1.requires == ["t0"]
    with pytest.raises(StaleAck):
        h.done("a1", g1, "x")  # wrong owner
    time.sleep(1.1)  # lease expires
    g2 = h.claim("a3", "p")
    assert g2.task_id == "t1" and g2.attempt == 2 and g2.fence == 2
    with pytest.raises(StaleAck):
        h.done("a2", g1, "late")  # stale fence
    h.done("a3", g2, "R1")
    assert h.result_of("t1") == "R1"


@pytest.mark.parametrize("name", ["mansio", "indexed"])
def test_history_seed_does_not_leak_into_ready(tmp_path, name):
    s = make_system(name, tmp_path / "q.db", 1000)
    s.setup()
    s.seed_history(["h1", "h2", "h3"], ["p"])
    assert s.hist_max() >= 3
    assert s.handle().claim("a", "p") is None


def test_hist_percentiles():
    h = Hist()
    for x in [0.001] * 90 + [0.1] * 10:
        h.add(x)
    s = hist_summary(hist_merge([h.dump(), h.dump()]))
    assert s["n"] == 200
    assert 0.9 < s["p50_ms"] < 1.1
    assert 80 < s["p99_ms"] < 120


def test_matrix_sizes():
    assert len(matrix("main")) == 5 * 2 * 2 * 3
    assert len(matrix("shape")) == 2 * 2 * 2 * 3
    assert len(matrix("validation")) == 2 * 2 * 3
    assert len(matrix("faults")) == 2 * 2 * 3
    assert len(matrix("poll250")) == 3 * 3 * 2 * 2
    assert Cell("mansio", 8, 1, shards=0).k == 8


def test_production_scheduler_verifies_same_oracle(tmp_path):
    """The production BipartiteScheduler reproduces the harness oracle on a small workload."""
    w = build(Params(8, 5, work_mean_s=0.01, work_cap_s=0.03, window_s=0.0, preload_frac=1.0))
    spec = w.spec()
    q = MailboxQueue(tmp_path / "prod.db", lease_ms=5000)
    for t in w.tasks:
        q.add(Task(t.id, t.project, t.id, payload={"stage": t.stage}, requires=list(t.deps)))

    def fn(task):
        deps = [(d, q._mbox().get(d).result) for d in task.requires]
        time.sleep(spec[task.id].work_s)
        return output_of(task.id, 5, task.payload["stage"], deps)

    agents = [AgentSpec(a, prs, fn) for a, prs in w.agents.items()]
    res = BipartiteScheduler(q, agents).run(timeout_s=60, drain_idle_s=0.5)
    assert len(res) == len(w.tasks)
    assert all(r.outcome == w.expected[r.task_id] for r in res)
    assert {r.task_id for r in res} == set(w.expected)


@pytest.mark.parametrize("system", ["mansio", "indexed"])
def test_harness_cell_end_to_end(system):
    """The harness loop (shard processes + producer + oracle) verifies every task."""
    from research.v1_scale.runner import run_cell

    r = run_cell(Cell(system, 8, 11, 0, work_mean_s=0.02, window_s=1.0, cap_s=40.0))
    assert r["end_reason"] == "drained"
    assert r["checks"]["all_verified"], r["counts"]
    assert r["checks"]["dep_order_violations"] == 0
    assert r["concurrency"]["shard_processes"] == 8



def test_shard_dump_signal_reentry_uses_independent_temporary_files(tmp_path, monkeypatch):
    from research.v1_scale import shard

    outer_cfg = {"role": "outer", "out": str(tmp_path / "shard.out.json")}
    inner_cfg = {"role": "inner", "out": str(tmp_path / "shard.out.json")}
    original_json_dump = shard.json.dump
    reentered = False

    def reentrant_json_dump(out, handle):
        nonlocal reentered
        if not reentered:
            reentered = True
            shard.dump(inner_cfg, Stats())
        original_json_dump(out, handle)

    monkeypatch.setattr(shard.json, "dump", reentrant_json_dump)
    shard.dump(outer_cfg, Stats())
    assert json.loads((tmp_path / "shard.out.json").read_text())["role"] == "outer"
    assert list(tmp_path.glob("*.tmp")) == []


def test_shard_dump_concurrent_writers_leave_valid_json(tmp_path, monkeypatch):
    from research.v1_scale import shard

    original_json_dump = shard.json.dump

    def slow_json_dump(out, handle):
        time.sleep(0.002)
        original_json_dump(out, handle)
        time.sleep(0.002)

    monkeypatch.setattr(shard.json, "dump", slow_json_dump)
    output = tmp_path / "shard.out.json"
    barrier = threading.Barrier(5)
    errors = []

    def writer(index):
        cfg = {
            "role": "shard",
            "shard": index,
            "out": str(output),
            "_extra": {"payload": str(index) * 10000},
        }
        stats = Stats()
        barrier.wait()
        try:
            for _ in range(5):
                shard.dump(cfg, stats)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
    assert json.loads(output.read_text())["role"] == "shard"
    assert list(tmp_path.glob("*.tmp")) == []


def test_runner_rejects_malformed_output_artifact(tmp_path):
    from research.v1_scale import runner

    (tmp_path / "shard0.out.json").write_text("{} }")
    with pytest.raises(ValueError, match="invalid output artifact"):
        runner.analyze_cell(None, None, None, None, tmp_path, 0, 0, [], [], 0)
