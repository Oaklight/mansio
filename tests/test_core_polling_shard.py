"""Offline correctness tests for the canonical candidate Stage-A shard.

No lambda10 cell is launched here. The subprocess tests use tiny local Stage-A
workloads and the same parent drain/SIGTERM lifecycle as the frozen runner.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from research.core_polling.shard import ShardQueue, _arm, dump
from research.v1_scale import shard as base_shard
from research.v1_scale.queues import MansioSystem
from research.v1_scale.workload import Params, build

from mansio_v1.scheduler import Task

REPO = Path(__file__).resolve().parents[1]


def small_params() -> Params:
    return Params(
        n_agents=8,
        seed=20270250,
        jobs_per_agent=1,
        stages=4,
        preload_frac=1.0,
        window_s=0.0,
        work_mean_s=0.001,
        work_sigma=0.0,
        work_cap_s=0.001,
        history_per_agent=0,
    )


def arm() -> dict:
    return {
        "system": "mansio_readiness",
        "db_workers": 2,
        "work_workers": 2,
        "readiness_min_interval_s": 0.005,
        "readiness_max_interval_s": 0.05,
        "sync_work": False,
        "local_write_admission": False,
        "max_inflight": 128,
    }


def test_real_subprocess_stage_a_oracle_and_clean_shutdown(tmp_path: Path) -> None:
    params = small_params()
    workload = build(params)
    spec = workload.spec()
    system = MansioSystem(tmp_path / "q.db", 5000)
    system.setup()
    handle = system.handle()
    for task in workload.tasks:
        handle.add(task)
    cfg = {
        "role": "shard",
        "shard": 0,
        "agents": sorted(workload.agents),
        "system": "mansio_readiness",
        "db": str(tmp_path / "q.db"),
        "lease_ms": 5000,
        "params": params.__dict__,
        "t0": time.time(),
        "poll_s": 0.005,
        "out": str(tmp_path / "shard0.out.json"),
        "arm": arm(),
    }
    config_path = tmp_path / "shard0.cfg.json"
    config_path.write_text(json.dumps(cfg))
    env = dict(
        os.environ,
        PYTHONPATH=f"{REPO / 'src'}:{REPO}",
        PYTHONDONTWRITEBYTECODE="1",
    )
    with (tmp_path / "shard0.log").open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "research.core_polling.shard", str(config_path)],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        connection = sqlite3.connect(tmp_path / "q.db", timeout=5, isolation_level=None)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                counts = dict(
                    connection.execute(
                        "SELECT status, count(*) FROM mailbox_messages GROUP BY status"
                    ).fetchall()
                )
                if counts.get("acked", 0) == len(workload.tasks):
                    break
                if process.poll() is not None:
                    raise AssertionError(f"candidate exited early: {process.returncode}")
                time.sleep(0.01)
            else:
                raise AssertionError(f"candidate did not drain: {counts}")
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            connection.close()

    output = json.loads((tmp_path / "shard0.out.json").read_text())
    assert output["errors"] == {}
    assert len(output["claims"]) == len(workload.tasks)
    assert output["extra"]["elastic"]["done"] == len(workload.tasks)
    assert output["extra"]["readiness"]["closed"] is True
    assert output["extra"]["readiness"]["scan_errors"] == 0
    assert output["extra"]["queue_connection_threads"] == 2
    assert output["extra"]["queue_connections_closed"] == 2
    assert output["proc"]["threads"] <= 32
    assert output["proc"]["threads_current"] == 1
    assert output["extra"]["dependency_coverage"] == {
        "same_project_edges": 24,
        "cross_project_edges": 6,
        "mixed_dependency_tasks": 6,
        "intra_only_tasks": 18,
        "inter_only_tasks": 0,
    }
    claim_log = (tmp_path / "shard0.claims.jsonl").read_text().splitlines()
    assert len(claim_log) == len(workload.tasks)
    assert not list(tmp_path.glob("*.tmp-*"))

    connection = sqlite3.connect(tmp_path / "q.db")
    connection.row_factory = sqlite3.Row
    rows = {row["id"]: row for row in connection.execute("SELECT * FROM mailbox_messages")}
    connection.close()
    assert all(rows[task.id]["result"] == workload.expected[task.id] for task in workload.tasks)
    for claim in output["claims"]:
        assert claim[7] == "ok"
        for dependency in spec[claim[0]].deps:
            assert claim[4] * 1000 >= rows[dependency]["acked_at_ms"]


def test_atomic_dump_is_single_json_and_replaces_complete_snapshot(tmp_path: Path) -> None:
    stats = base_shard.Stats()
    cfg = {"role": "shard", "shard": 0, "out": str(tmp_path / "shard.out.json"), "_extra": {}}
    dump(cfg, stats, durable=True)
    first = json.loads((tmp_path / "shard.out.json").read_text())
    assert first["role"] == "shard"
    stats.err("example")
    dump(cfg, stats, durable=True)
    second = json.loads((tmp_path / "shard.out.json").read_text())
    assert second["errors"] == {"example": 1}
    assert not list(tmp_path.glob("*.tmp-*"))


def test_stale_ack_is_recorded_and_rejected_then_lease_recovers(tmp_path: Path) -> None:
    cfg = {"db": str(tmp_path / "q.db"), "lease_ms": 1000, "out": str(tmp_path / "shard.out.json"), "_extra": {}}
    stats = base_shard.Stats()
    queue = ShardQueue(cfg, stats)
    try:
        queue.add(Task(id="T", project_id="P", title="work"))
        first = queue.claim("A", "P")
        assert first is not None and first.claim is not None
        time.sleep(1.1)
        second = queue.claim("B", "P")
        assert second is not None and second.claim is not None
        assert second.claim.fence != first.claim.fence
        with pytest.raises(PermissionError):
            queue.done("A", "T", "stale", claim=first.claim)
        queue.done("B", "T", "current", claim=second.claim)
        row = queue._mbox().get("T")
        assert row is not None
        assert (row.status, row.result) == ("acked", "current")
        records = {record[3]: record for record in stats.claims}
        assert records[first.claim.fence][7] == "stale"
        assert records[second.claim.fence][7] == "ok"
        assert stats.errors == {}
        assert len((tmp_path / "shard.claims.jsonl").read_text().splitlines()) == 2
    finally:
        queue.close_thread()
        queue.close()


def test_arm_validation_and_role_guard() -> None:
    with pytest.raises(TypeError, match="cfg"):
        _arm({})
    with pytest.raises(ValueError, match="positive"):
        _arm({"arm": {"db_workers": 0, "work_workers": 2}})


def test_dump_rejects_non_finite_metrics(tmp_path: Path) -> None:
    stats = base_shard.Stats()
    stats.h["claim_hit"].sum = float("nan")
    cfg = {"role": "shard", "shard": 0, "out": str(tmp_path / "shard.out.json"), "_extra": {}}
    with pytest.raises(ValueError, match="Out of range"):
        dump(cfg, stats, durable=True)
    assert not (tmp_path / "shard.out.json").exists()
    assert not list(tmp_path.glob("*.tmp-*"))


def test_initial_extra_has_periodic_snapshot_metrics_shape() -> None:
    from research.core_polling.shard import initial_extra

    extra = initial_extra({}, {"db_workers": 2, "work_workers": 2, "max_inflight": 128}, {"intra_edges": 1})
    assert extra["max_inflight"] == 128
    assert extra["dump_errors"] == []
    assert extra["readiness"] == {"scan_errors": 0}
    assert extra["elastic"] == {"errors": 0, "lock_retries": 0}
