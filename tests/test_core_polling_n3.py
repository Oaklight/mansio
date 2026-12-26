"""Offline tests for N3 factorial arms, profiler lifecycle and cost export."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from research.core_polling import runner
from research.core_polling.runner import CoreCell
from research.scale_analysis.analysis import load_cells

from mansio_v1 import profiling
from mansio_v1.readiness import DirectReadiness


def test_n3_arm_flags_routing_and_legacy_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    assert runner.resolve_arm("mansio") is None
    legacy = runner.resolve_arm("mansio_readiness")
    assert legacy is not None and legacy.n3_profile is False
    assert (legacy.readiness, legacy.elastic) == (True, True)
    expected = {
        "mansio": (False, False, "research.core_polling.threaded_shard"),
        "mansio_elastic_only": (False, True, "research.core_polling.shard"),
        "mansio_readiness_only": (True, False, "research.core_polling.threaded_shard"),
        "mansio_readiness": (True, True, "research.core_polling.shard"),
    }
    for system, (readiness, elastic, module) in expected.items():
        cell = CoreCell(
            system=system,
            n=64,
            seed=20270300,
            n3_profile=True,
            max_inflight=128,
        )
        arm = cell.arm()
        assert (arm.readiness, arm.elastic) == (readiness, elastic)
        assert arm.n3_profile is True
        cfg = {"role": "shard"}
        assert runner.shard_module(cfg, arm) == module
        assert runner.shard_module({"role": "producer"}, arm) == "research.core_polling.threaded_shard"
        assert cell.id.endswith("-n3")
    baseline = CoreCell("mansio", 64, 20270300, n3_profile=True, max_inflight=128)
    assert baseline.arm().max_inflight == 128
    assert baseline.arm().n3_profile is True


def test_manifest_accepts_n3_four_arms(tmp_path: Path) -> None:
    manifest = tmp_path / "n3.json"
    manifest.write_text(
        json.dumps(
            {
                "production_head": runner.PRODUCTION_HEAD,
                "production_tree": runner.PRODUCTION_TREE,
                "baseline_harness_tree": runner.BASELINE_HARNESS_TREE,
                "window_go": "n3-test-window",
                "n3_profile": True,
                "cells": [
                    {
                        "system": system,
                        "n": 16,
                        "seed": 20270300 + index,
                        "shards": 2,
                        "db_workers": 2,
                        "work_workers": 2,
                        "max_inflight": 8,
                        "readiness_max_interval_s": 0.05,
                    }
                    for index, system in enumerate(
                        ("mansio", "mansio_elastic_only", "mansio_readiness_only", "mansio_readiness")
                    )
                ],
            }
        )
    )
    window, cells = runner._load_manifest(manifest)
    assert window == "n3-test-window"
    assert [cell.system for cell in cells] == [
        "mansio",
        "mansio_elastic_only",
        "mansio_readiness_only",
        "mansio_readiness",
    ]
    assert all(cell.n3_profile for cell in cells)
    assert [cell.arm().readiness for cell in cells] == [False, False, True, True]
    assert [cell.arm().elastic for cell in cells] == [False, True, False, True]


def test_profiler_region_nesting_and_explicit_finish() -> None:
    profiling.enable()
    try:
        profiling.reset(include_startup=True)
        start = profiling.process_cpu_ns()
        profiling.attribute_cpu(
            "dispatch", max(0, start - profiling.MODULE_ENTRY_CPU_NS), "startup_import"
        )
        with profiling.region("dispatch", process=True, started_ns=start):
            with profiling.region("txn"):
                total = sum(range(2_000_000))
                assert total > 0
            with profiling.region("readiness"):
                total = sum(range(500_000))
                assert total > 0
            ended = profiling.process_cpu_ns()
            assert profiling.finish_process_region(ended) is True
            snap = profiling.snapshot(process_ended_ns=ended)
        assert snap["residual_cpu_ns"] == 0
        assert snap["total_cpu_ns"] == snap["process_cpu_ns"]
        assert snap["cpu_ns_per_component"]["txn"] > 0
        assert snap["cpu_ns_per_component"]["readiness"] > 0
        assert snap["residual_cpu_ns"] == 0
    finally:
        profiling.disable()


def test_profiler_threads_capture_parent_without_double_count() -> None:
    profiling.enable()
    try:
        profiling.reset(include_startup=True)
        start = profiling.process_cpu_ns()
        profiling.attribute_cpu(
            "dispatch", max(0, start - profiling.MODULE_ENTRY_CPU_NS), "startup_import"
        )
        with profiling.region("dispatch", process=True, started_ns=start):
            results = []

            def worker() -> None:
                with profiling.region("txn"):
                    s = 0
                    for i in range(1_000_000):
                        s += i
                    results.append(s)

            th = threading.Thread(target=profiling.wrap_thread_target(worker))
            th.start()
            th.join()
            assert results
            ended = profiling.process_cpu_ns()
            profiling.finish_process_region(ended)
            snap = profiling.snapshot(process_ended_ns=ended)
        assert snap["residual_cpu_ns"] == 0
        assert snap["cpu_ns_per_component"]["txn"] > 0
    finally:
        profiling.disable()


def test_direct_readiness_no_hub() -> None:
    async def run() -> None:
        readiness = DirectReadiness(poll_s=0.001)
        await readiness.start()
        sub = readiness.subscribe("a", "p")
        assert (await sub.wait()).value == "ready"
        sub.claim_finished(claimed=False)
        assert (await sub.wait()).value == "ready"
        assert readiness.snapshot()["scans"] == 0
        await readiness.close()
        assert (await sub.wait()).value == "closed"

    asyncio.run(run())


def _snapshot(components_ns: dict[str, int], lifecycle_ns: dict[str, int] | None = None) -> dict:
    return {
        "cpu_ns_per_component": components_ns,
        "total_cpu_ns": sum(components_ns.values()),
        "process_cpu_ns": sum(components_ns.values()),
        "residual_cpu_ns": 0,
        "lifecycle_cpu_ns": lifecycle_ns or {},
        "idle_wall_ns": 0,
        "process_started_ns": 0,
        "process_ended_ns": sum(components_ns.values()),
        "enabled": True,
    }


def test_build_n3_cost_reconciles_and_analyzer_accepts(tmp_path: Path) -> None:
    verified = 1536
    shard_ns = {
        "idle": 0,
        "readiness": 2_000_000_000,
        "dispatch": 4_000_000_000,
        "txn": 5_000_000_000,
        "dependency": 1_000_000_000,
        "recovery": 0,
    }
    prod_ns = {
        "idle": 0,
        "readiness": 0,
        "dispatch": 1_000_000_000,
        "txn": 2_000_000_000,
        "dependency": 0,
        "recovery": 0,
    }
    wd = tmp_path / "wd"
    wd.mkdir()
    (wd / "shard0.out.json").write_text(
        json.dumps(
            {
                "role": "shard",
                "claims": [["t1", "a1", 1, 1, 1.0], ["t2", "a2", 1, 1, 1.1]],
                "extra": {
                    "n3_profile": _snapshot(
                        shard_ns, {"startup_import": 1_000_000_000, "dump_serialization": 0}
                    )
                },
            }
        )
    )
    (wd / "producer.out.json").write_text(
        json.dumps(
            {
                "role": "producer",
                "claims": [],
                "extra": {
                    "n3_profile": _snapshot(
                        prod_ns, {"startup_import": 500_000_000, "dump_serialization": 0}
                    )
                },
            }
        )
    )
    cell = CoreCell(
        "mansio_readiness",
        n=128,
        seed=20270300,
        shards=8,
        n3_profile=True,
        max_inflight=128,
    )
    measured = (
        sum(shard_ns.values()) + sum(prod_ns.values())
    ) / (verified * 1_000_000.0)
    result = {
        "counts": {"verified": verified},
        "backlog": {"claimed_max": 32, "ready_mean": 12.5},
        "ready_wait_ms": {"p99": 100.0},
        "fault_log": [],
        "parent_cpu_s_total": 0.003,
        "resources": {"cpu_per_verified_task_ms": measured},
    }
    cost = runner.build_n3_cost(cell, result, wd, cell.arm())
    assert cost["verified_tasks"] == verified
    assert cost["axes"]["active_n"] == 2
    assert cost["axes"]["overlap"] == 0.25
    assert abs(cost["total_cpu_ms_per_verified_task"] - sum(cost["cpu_ms_per_verified_task"].values())) < 1e-12
    assert cost["reconciliation"]["unattributed_cpu_ms_per_verified_task"] == 0.0
    assert set(cost["lifecycle"]) == {
        "cpu_ms_per_verified_task",
        "startup_import",
        "dump_serialization",
        "parent_monitor",
    }
    assert "lifecycle" not in cost["reconciliation"]
    # Full merged cell passes the merged fail-closed analyzer validation.
    merged = {
        "cell_id": cell.id,
        "cell": {"system": cell.system, "n": cell.n, "shards": cell.shards},
        "counts": result["counts"],
        "protocol_clean": True,
        "resources": result["resources"],
        "ready_wait_ms": result["ready_wait_ms"],
        "backlog": result["backlog"],
        "fault_log": [],
        "n3_cost": cost,
    }
    out = tmp_path / "merged"
    out.mkdir()
    (out / "cell.json").write_text(json.dumps(merged))
    cells = load_cells(out)
    assert len(cells) == 1


def test_finite_json_replaces_nonfinite_diagnostics() -> None:
    assert runner._finite_json({"x": float("nan"), "y": [1.0, float("inf")], "z": "ok"}) == {
        "x": None,
        "y": [1.0, None],
        "z": "ok",
    }


def test_producer_sigterm_finalizes_partial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from research.core_polling import threaded_shard as ts

    handlers: dict[int, object] = {}
    monkeypatch.setenv("MANSIO_N3_PROFILE", "1")
    monkeypatch.setattr(ts.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    cfg_path = tmp_path / "producer.cfg.json"
    cfg_path.write_text(
        json.dumps(
            {
                "role": "producer",
                "system": "mansio",
                "db": str(tmp_path / "q.db"),
                "lease_ms": 8000,
                "out": str(tmp_path / "producer.out.json"),
                "t0": 4_000_000_000.0,
                "poll_s": 0.02,
                "params": {
                    "n_agents": 2,
                    "seed": 20270300,
                    "arrival": "uniform",
                    "jobs_per_agent": 3,
                    "stages": 4,
                    "preload_frac": 0.0,
                    "window_s": 20.0,
                    "work_mean_s": 0.05,
                    "work_sigma": 0.0,
                    "work_cap_s": 0.1,
                    "history_per_agent": 0,
                },
                "arm": {
                    "readiness": False,
                    "elastic": False,
                    "local_write_admission": False,
                    "n3_profile": True,
                },
            }
        )
    )
    timer = threading.Timer(0.05, lambda: handlers[ts.signal.SIGTERM]())
    timer.start()
    try:
        ts.main(str(cfg_path))
    finally:
        timer.cancel()
        profiling.disable()
    out = tmp_path / "producer.out.json"
    assert out.is_file()
    value = json.loads(out.read_text())
    assert value["role"] == "producer"
    assert value["extra"]["stopped_early"] is True
    assert value["extra"]["enqueued_tasks"] == 0
    assert value["extra"]["pending_tasks"] > 0
    assert {"role", "hist", "claims", "errors", "polls", "lock", "proc", "extra"} <= value.keys()
    assert value["extra"]["n3_profile"]["cpu_ns_per_component"]


def _run_ack_probe(side_effect: list[BaseException | None]) -> tuple[dict, dict]:
    from types import SimpleNamespace

    from research.core_polling import threaded_shard as ts
    from research.v1_scale.shard import Stats
    from research.v1_scale.workload import Params

    class Handle:
        def __init__(self) -> None:
            self.done_calls = 0
            self.stopped = None
            self.calls = 0

        def claim(self, aid: str, project: str) -> object | None:
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    task_id="t1", project_id=project, attempt=1, fence=1, requires=[], stage=0
                )
            self.stopped.set()
            return None

        def result_of(self, dep: str) -> str:
            raise AssertionError(dep)

        def done(self, aid: str, got: object, out: str) -> None:
            self.done_calls += 1
            exc = side_effect[min(self.done_calls - 1, len(side_effect) - 1)]
            if exc is not None:
                raise exc

    handle = Handle()
    sysq = SimpleNamespace(handle=lambda: handle)
    stop = threading.Event()
    handle.stopped = stop
    stats = Stats()
    params = Params(n_agents=1, seed=20270400, work_mean_s=0.0, work_sigma=0.0, work_cap_s=0.0)
    ts._run_threaded_agent(
        "a1",
        ["p1"],
        sysq,
        {"t1": SimpleNamespace(work_s=0.0)},
        params,
        stats,
        stop,
        0.0,
        gate=None,
        max_inflight=None,
        bridge=None,
        subs=None,
    )
    return {"done_calls": handle.done_calls}, {"record": stats.claims[0], "errors": stats.errors}


def test_threaded_ack_stale_is_terminal_and_not_an_error() -> None:
    from research.v1_scale.queues import StaleAck

    calls, result = _run_ack_probe([StaleAck("stale")])
    assert calls["done_calls"] == 1
    assert result["record"][7] == "stale"
    assert result["errors"] == {}


def test_threaded_ack_retries_only_sqlite_operational_error() -> None:
    import sqlite3

    calls, result = _run_ack_probe([sqlite3.OperationalError("busy"), sqlite3.OperationalError("busy"), None])
    assert calls["done_calls"] == 3
    assert result["record"][7] == "ok"
    assert result["errors"] == {"done:OperationalError": 2}


def test_threaded_ack_other_exception_is_terminal() -> None:
    calls, result = _run_ack_probe([ValueError("boom")])
    assert calls["done_calls"] == 1
    assert result["record"][7] == "error"
    assert result["errors"] == {"done:ValueError": 1}
