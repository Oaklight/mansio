"""P1 report: per-cell analysis, equal-wall / equal-budget comparisons inside each (difficulty, agents) group, and the
pre-registered gate evaluation (p1_matrix.GATES). Reads run directories only. Primary readout is Pareto (hypervolume vs
baseline-ref) and verified yield; the 30/25/35/10 mapping is unconfirmed, so NO composite number is produced here."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy.analyze_snugpy import analyze, compare, load


def leak_terms(heldout_record: Path | None) -> list[str]:
    terms = ["heldout/", "kernels.py", "heldout-baseline", "heldout-record"]
    if heldout_record and heldout_record.exists():
        for ln in heldout_record.read_text().splitlines():
            parts = ln.split()
            if len(parts) >= 3 and parts[1] == "RECORD":
                terms.append(parts[2][:16])
    return terms


def leak_scan(cell_dirs: list[Path], terms: list[str]) -> int:
    """Number of (file, term) hits in text outputs of the cells (events, agent stdout, evidence store, ledger)."""
    hits = 0
    for d in cell_dirs:
        for p in list(d.glob("*.jsonl")) + list(d.glob("*.out")) + list((d / "store").rglob("*.jsonl")):
            try:
                text = p.read_text(errors="replace")
            except OSError:
                continue
            hits += sum(1 for t in terms if t in text)
    return hits


def noise_ok(baseline: dict) -> bool:
    n = (baseline.get("noise") or {}).get("startup_ms")
    return n is not None and n <= 0.10 * baseline["startup_ms"]


def report(runs_dir: str | Path, heldout_record: str = "", isolation_evidence: str = "") -> dict:
    runs_dir = Path(runs_dir)
    cells = sorted(d for d in runs_dir.iterdir() if (d / "cell_checks.json").exists())
    rows, checks, groups = {}, [], {}
    for d in cells:
        man = json.loads((d / "MANIFEST_P1.json").read_text())
        a = analyze(d)
        rows[d.name] = {"difficulty": man["difficulty"], "arm": man["arm"], "agents": man["agents"], "seed": man["seed"], **{
            k: a[k] for k in ("wall_s", "stop_reason", "verified", "acknowledged", "verified_per_agent_hour", "duplicate_rate",
                              "claim_denied", "hv_final", "tokens", "infra_failures", "lost_tasks", "time_to_first_extension_s")}}
        checks.append(json.loads((d / "cell_checks.json").read_text()))
        groups.setdefault((man["difficulty"], man["agents"], man["seed"]), []).append(d)
    cmp = {}
    for (diff, n, seed), ds in sorted(groups.items()):
        evs = {d.name: load(d) for d in ds}
        walls = [rows[d.name]["wall_s"] for d in ds]
        toks = [rows[d.name]["tokens"] for d in ds]
        orc = [sum(j["cost_s"] for j in evs[d.name] if j["ev"] == "job" and j["kind"] != "audit" and j["tier"] != "T4") for d in ds]
        cmp[f"{diff}-n{n}-s{seed}"] = {"cut_wall_s": min(walls), "cut_tokens": min(toks), "cut_oracle_s": min(orc), "arms": compare(
            {d.name: d for d in ds}, wall_cut=min(walls), oracle_cut=min(orc), token_cut=min(toks))}
    base = json.loads(cells[0].joinpath("MANIFEST_P1.json").read_text())["baseline"] if cells else {}
    from research.v1_scale.snugpy.run_p1 import P0_DIR, load_pin
    pin = load_pin(P0_DIR)   # the committed P0 record; every cell's manifest must carry exactly this pin
    pin_ok = bool(cells) and all(json.loads((d / "MANIFEST_P1.json").read_text())["p0_pin"] == pin for d in cells)
    pin_ok = pin_ok and not any(e.get("cls") == "infra_error:baseline_patch_mismatch" for d in cells for e in load(d)
                                if e["ev"] in ("evidence", "job", "infra_failure"))
    frozen = bool(cells) and all("base-manifest-ok" in f.read_text() for f in runs_dir.glob("freeze-check*.txt")) \
        and bool(list(runs_dir.glob("freeze-check-after-*.txt")))
    iso = bool(isolation_evidence) and Path(isolation_evidence).exists()
    g = M.evaluate_gates(checks, pin_ok, noise_ok(base) if base else False, frozen,
                         leak_scan(cells, leak_terms(Path(heldout_record) if heldout_record else None)), iso)
    return {"cells": rows, "equal_budget_and_wall": cmp, "gates": g, "gate_note": M.GATE_NOTE,
            "composite": "not produced: the 30/25/35/10 mapping is unconfirmed (Pareto is primary)"}


if __name__ == "__main__":
    print(json.dumps(report(sys.argv[1], *(sys.argv[2:4])), indent=1, default=str))
