"""Retained-evidence validation for the shard dump follow-up; lambda10 only."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from research.a7_perf import scale_k_diag as diag
from research.v1_scale import runner

PROTOCOL_NAME = "EVIDENCE_FIX_INTEGRATED_VALIDATION_PROTOCOL.md"
CELLS = (
    ("", 20270147),
    ("crash", 20270148),
    ("pause", 20270149),
)


def validation_cells() -> list[runner.Cell]:
    return [
        runner.Cell(
            system="mansio", n=64, seed=seed, hist_per_agent=0, arrival="uniform",
            shards=2, fault=fault, cap_s=120.0, lease_ms=8000, poll_s=0.02,
        )
        for fault, seed in CELLS
    ]


def artifact_error(cell: runner.Cell, result: dict, workdir: Path) -> str | None:
    names = [f"shard{i}" for i in range(cell.k)] + ["producer"]
    if cell.fault == "crash":
        names.insert(1, "shard0b")
    for name in names:
        path = workdir / f"{name}.out.json"
        try:
            value = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            return f"invalid {path}: {exc}"
        if value.get("role") != ("producer" if name == "producer" else "shard"):
            return f"wrong role in {path}"
    temporary = list(workdir.glob("*.tmp"))
    if temporary:
        return f"leftover temporary outputs: {temporary}"
    events = workdir / "events.json.gz"
    try:
        diag.load_events(events, result["events_sha256"])
    except (KeyError, diag.EvidenceError) as exc:
        return f"invalid event evidence: {exc}"
    return None


def cell_pass(cell: runner.Cell, result: dict, error: str | None) -> bool:
    checks = result.get("checks", {})
    counts = result.get("counts", {})
    expected_fault_events = {
        "": (),
        "crash": ("SIGKILL shard0", "respawn shard0"),
        "pause": ("SIGSTOP shard0", "SIGCONT shard0"),
    }[cell.fault]
    fault_events = {entry.get("event") for entry in result.get("fault_log", [])}
    return (
        error is None
        and result.get("status") == "ok"
        and result.get("end_reason") == "drained"
        and not result.get("aborted")
        and not result.get("forced_kill")
        and counts.get("verified") == 12 * cell.n
        and counts.get("wrong_result") == 0
        and counts.get("missing_rows") == 0
        and checks.get("dep_order_violations") == 0
        and checks.get("double_accepted_ack") == 0
        and (cell.fault != "" or not result.get("errors"))
        and all(event in fault_events for event in expected_fault_events)
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--reference-tree", type=Path, required=True)
    args = parser.parse_args()
    context = diag.verify_execution_context()
    if os.path.lexists(args.run_root):
        raise diag.EvidenceError(f"refusing existing run root: {args.run_root}")
    tree = Path(__file__).resolve().parents[2]
    head = diag.read_tree_head(tree)
    snapshot = diag.tree_snapshot(tree)
    reference = diag.tree_snapshot(args.reference_tree)
    src = lambda files: diag.snapshot_digest({k: v for k, v in files.items() if k.startswith("src/")})
    if src(snapshot) != src(reference):
        raise diag.EvidenceError("production source differs from the frozen reference")
    cells_root, work_root = diag.prepare_run_root(args.run_root)
    runner.WORKROOT = work_root
    diag.atomic_json(args.run_root / "provenance.json", {
        "context": context, "head": head,
        "tree_sha256": diag.snapshot_digest({k: v for k, v in snapshot.items() if k != "TREE_HEAD"}),
        "src_sha256": src(snapshot), "reference_src_sha256": src(reference),
    })
    records = []
    summary = {"protocol": PROTOCOL_NAME, "head": head,
               "status": "running", "cells": records}
    failure = None
    try:
        for cell in validation_cells():
            result = runner.run_cell(cell, keep=True)
            error = artifact_error(cell, result, work_root / cell.id)
            passed = cell_pass(cell, result, error)
            record = {"cell_id": cell.id, "fault": cell.fault, "seed": cell.seed,
                      "passed": passed, "artifact_error": error,
                      "end_reason": result.get("end_reason"), "counts": result.get("counts"),
                      "checks": result.get("checks"), "errors": result.get("errors"),
                      "fault_log": result.get("fault_log")}
            records.append(record)
            diag.atomic_json(cells_root / f"{cell.id}.json", result)
            summary["status"] = "running" if passed else "stopped"
            diag.atomic_json(args.run_root / "summary.json", summary)
            if not passed:
                break
        else:
            summary["status"] = "complete"
    except BaseException as exc:
        failure = exc
        summary["status"] = "harness_error"
        summary["error"] = repr(exc)
    finally:
        diag.atomic_json(args.run_root / "summary.json", summary)
        diag.write_manifest(args.run_root)
    if failure is not None:
        raise failure
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
