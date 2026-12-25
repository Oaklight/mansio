from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from research.a7_perf import scale_k_diag as diag
from research.v1_scale.workload import Params, TaskSpec, Workload, output_of


def test_frozen_cells_and_decision_boundaries():
    cells = diag.diagnostic_cells()
    assert [cell.k for cell in cells] == [2, 4, 1]
    assert len({cell.id for cell in cells}) == 3
    for cell in cells:
        assert (cell.n, cell.seed, cell.hist_per_agent) == (4096, 20270140, 0)
        assert (cell.poll_s, cell.cap_s, cell.lease_ms) == (0.16, 400.0, 8000)
        assert cell.fault == "" and cell.arrival == "uniform"

    def record(k, verified, clean):
        return {"cell_id": f"k{k}", "shards": k, "verified": verified, "n_tasks": 100, "clean_sustained": clean}

    assert diag.decision_for([record(2, 100, True), record(4, 90, False), record(1, 100, True)])["association"]
    assert not diag.decision_for([record(2, 80, False), record(4, 90, False), record(1, 100, True)])["association"]
    assert not diag.decision_for([record(2, 100, True), record(4, 100, True), record(1, 100, True)])["association"]
    assert diag.decision_for([record(1, 100, True)])["status"] == "not_evaluated_incomplete"


def test_root_refusal_and_redirection(tmp_path):
    parent = tmp_path / "runs"
    root = parent / "fresh"
    cells, work = diag.prepare_run_root(root, parent)
    assert cells == root / "cells" and work == root / "work"
    assert work.is_dir()
    with pytest.raises(diag.EvidenceError):
        diag.prepare_run_root(root, parent)
    with pytest.raises(diag.EvidenceError):
        diag.prepare_run_root(tmp_path / "elsewhere" / "fresh", parent)


def test_execution_context_refuses_wrong_host(monkeypatch):
    monkeypatch.setattr(diag, "require_lambda10", lambda _: (_ for _ in ()).throw(SystemExit("wrong host")))
    with pytest.raises(SystemExit):
        diag.verify_execution_context()


def test_execution_context_requires_gate_and_affinity(monkeypatch):
    monkeypatch.setattr(diag, "require_lambda10", lambda _: None)
    monkeypatch.setenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", "1")
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: {0, 1})
    monkeypatch.setattr(os, "nice", lambda _: 10)
    with pytest.raises(diag.EvidenceError, match="cores"):
        diag.verify_execution_context()


def small_workload():
    tasks = [
        TaskSpec("a", "p", 0, 0, (), 0.0, 0.0),
        TaskSpec("b", "p", 0, 1, ("a",), 0.0, 0.0),
        TaskSpec("c", "p", 0, 2, ("b",), 0.0, 0.0),
        TaskSpec("d", "p", 1, 0, (), 1.0, 0.0),
        TaskSpec("e", "p", 1, 1, ("d",), 1.0, 0.0),
    ]
    expected = {}
    for task in tasks:
        expected[task.id] = output_of(task.id, 1, task.stage, [(d, expected[d]) for d in task.deps])
    return Workload(Params(1, 1), ["p"], {"a": ["p"]}, tasks, expected, {})


def row(status, attempt=0):
    return {"status": status, "attempt": attempt, "fence": attempt, "acked_at_ms": 1, "result": None}


def test_dependency_partition_covers_claimed_and_dead_descendants():
    workload = small_workload()
    rows = {
        "a": row("acked", 3),
        "b": row("pending"),
        "c": row("pending"),
        "d": row("acked", 1),
        "e": row("claimed", 1),
    }
    rows["a"]["status"] = "dead"
    result = diag.classify_tasks(workload, rows, {"a", "d", "e"}, set(rows))
    assert result["counts"] == {
        "not_enqueued": 0,
        "dead_descendant": 2,
        "claimed_unresolved": 2,
        "ready_unexplained": 0,
        "blocked_unresolved": 0,
    }
    assert result["acknowledged"] == 1
    assert result["acknowledged"] == 1
    assert sum(result["counts"].values()) + result["acknowledged"] == len(workload.tasks)


def test_dependency_partition_not_enqueued_and_ready():
    workload = small_workload()
    rows = {"a": row("acked", 1), "b": row("pending"), "d": row("acked", 1)}
    result = diag.classify_tasks(workload, rows, {"a", "d"}, set(rows))
    assert result["counts"]["ready_unexplained"] == 1
    assert result["counts"]["not_enqueued"] == 2
    assert result["counts"]["blocked_unresolved"] == 0


def test_attempt_claim_disagreement_is_evidence_failure():
    workload = small_workload()
    rows = {"a": row("pending", 0), "b": row("pending", 0), "c": row("pending", 0), "d": row("pending", 0), "e": row("pending", 0)}
    with pytest.raises(diag.EvidenceError, match="no durable claim"):
        diag.classify_tasks(workload, {**rows, "a": row("pending", 1)}, set(), set(rows))


def test_event_hash_and_torn_claim_log(tmp_path):
    path = tmp_path / "events.json.gz"
    with gzip.open(path, "wt") as handle:
        json.dump({"claims": []}, handle)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert diag.load_events(path, digest) == {"claims": []}
    with pytest.raises(diag.EvidenceError, match="hash mismatch"):
        diag.load_events(path, "0" * 64)
    log = tmp_path / "claims.jsonl"
    log.write_text('["a", "agent", 1]\n{bad')
    with pytest.raises(diag.EvidenceError):
        diag.read_claim_log(log)


def test_sqlite_backup_preserves_committed_wal_rows(tmp_path):
    source_path = tmp_path / "source.db"
    connection = sqlite3.connect(source_path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE mailbox_messages(id TEXT PRIMARY KEY,status TEXT,attempt INT,fence INT,acked_at_ms INT,result TEXT)")
    connection.execute("INSERT INTO mailbox_messages VALUES ('a','pending',0,0,NULL,NULL)")
    connection.commit()
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("INSERT INTO mailbox_messages VALUES ('b','acked',1,1,1,'ok')")
    connection.commit()
    assert Path(str(source_path) + "-wal").stat().st_size > 0
    before = hashlib.sha256(source_path.read_bytes()).hexdigest()
    rows, integrity = diag.read_final_rows(source_path, tmp_path)
    assert integrity == "ok" and set(rows) == {"a", "b"}
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == before
    connection.close()


def test_provenance_allows_only_declared_diagnostic_additions(tmp_path):
    base = tmp_path / "base"
    candidate = tmp_path / "candidate"
    for root, head in ((base, diag.BASE_HEAD), (candidate, "1" * 40)):
        (root / "src").mkdir(parents=True)
        (root / "research/v1_scale").mkdir(parents=True)
        (root / "src/core.py").write_text("core")
        (root / "research/v1_scale/runner.py").write_text("runner")
        (root / "TREE_HEAD").write_text(head)
    for relative in diag.DIAGNOSTIC_PATHS:
        path = candidate / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative)
    result = diag.verify_provenance(candidate, base, "1" * 40)
    assert result["base_head"] == diag.BASE_HEAD
    (candidate / "src/core.py").write_text("changed")
    with pytest.raises(diag.EvidenceError, match="differs"):
        diag.verify_provenance(candidate, base, "1" * 40)


def test_manifest_excludes_itself_and_hashes_retained_files(tmp_path):
    (tmp_path / "cell.json").write_text("{}")
    diag.write_manifest(tmp_path)
    first = (tmp_path / diag.MANIFEST_NAME).read_text()
    assert "cell.json" in first and diag.MANIFEST_NAME not in first
    (tmp_path / "cell.json").write_text("{\"x\":1}")
    diag.write_manifest(tmp_path)
    assert (tmp_path / diag.MANIFEST_NAME).read_text() != first


def test_process_group_cleanup_terminates_grandchild(tmp_path):
    marker = tmp_path / "grandchild.pid"
    code = (
        "import subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"open({str(marker)!r},'w').write(str(p.pid)); "
        "time.sleep(60)"
    )
    process = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert marker.exists()
    grandchild = int(marker.read_text())
    cleanup = diag.terminate_process_group(process)
    assert cleanup["group_empty"] is True
    with pytest.raises(ProcessLookupError):
        os.kill(grandchild, 0)


def test_cell_bootstrap_writes_dedicated_result_file(tmp_path, monkeypatch):
    cell = diag.diagnostic_cells()[0]
    result_path = tmp_path / "result.tmp"
    monkeypatch.setattr(diag.runner, "WORKROOT", tmp_path)
    monkeypatch.setattr(diag, "install_producer_wrapper", lambda: None)
    monkeypatch.setattr(diag.runner, "run_cell", lambda received, keep: {"cell_id": received.id, "keep": keep})
    monkeypatch.setattr(sys, "argv", ["bootstrap", str(tmp_path), str(result_path), cell.id])
    diag.cell_bootstrap()
    assert json.loads(result_path.read_text()) == {"cell_id": cell.id, "keep": True}
