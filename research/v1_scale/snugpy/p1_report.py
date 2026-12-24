"""P1 report: per-cell analysis, equal-wall / equal-budget comparisons inside each (difficulty, agents) group, and the
pre-registered gate evaluation (p1_matrix.GATES). Reads run directories only. Primary readout is Pareto (hypervolume vs
baseline-ref) and verified yield; the 30/25/35/10 mapping is unconfirmed, so NO composite number is produced here."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy.analyze_snugpy import analyze, compare, explore_oracle_s, load


leak_terms = M.leak_terms   # defined in the pinned p1_matrix.py


# Pre-registered pin (also in docs/research/SNUGPY_P1_PROTOCOL_20261223.md): sha256 of p1_matrix.py, which holds the gate table,
# every threshold, noise_ok, isolation_ok, leak_terms and the route allow-list. Any edit after the first cell ran changes the hash;
# the report then FAILS CLOSED. A deliberate change needs a protocol amendment, a new pin and a new run label.
PINNED_MATRIX_SHA256 = "dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed"


def matrix_pin_status(cells: list[Path]) -> dict:
    live = hashlib.sha256((Path(M.__file__)).read_bytes()).hexdigest()
    manifests = [json.loads((d / "MANIFEST_P1.json").read_text()).get("p1_matrix_sha256") for d in cells]
    ok = live == PINNED_MATRIX_SHA256 and bool(cells) and all(m == PINNED_MATRIX_SHA256 for m in manifests)
    return {"ok": ok, "live": live, "pinned": PINNED_MATRIX_SHA256, "manifests": sorted(set(map(str, manifests)))}


def leak_scan(cell_dirs: list[Path], terms: list[str]) -> int:
    """Number of (file, term) hits in EVERY file under each cell directory (events, agent stdout, ledger, evidence store, oracle
    results, manifests, ...). Only raw oracle tier logs (`oracle-out/**/*.log`) are skipped: the oracle itself runs the held-out
    harness and legitimately names it there, and agents never receive those logs (they get typed results)."""
    hits = 0
    bterms = [t.encode() for t in terms]
    for d in cell_dirs:
        for p in sorted(d.rglob("*")):
            if not p.is_file() or (p.suffix == ".log" and "oracle-out" in p.relative_to(d).parts):
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            hits += sum(1 for t in bterms if t in data)
    return hits


def adapter_pin_status(cells: list[Path]) -> dict:
    """Every manifest must carry the same adapter source hashes, equal to the files that produce this report."""
    here = Path(M.__file__).parent
    live = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(here.glob("*.py"))}
    mans = [json.loads((d / "MANIFEST_P1.json").read_text()).get("adapter_sources") for d in cells]
    same = bool(cells) and all(m == mans[0] for m in mans) and all(isinstance(m, dict) and m for m in mans)
    ok = same and mans[0] == live
    return {"ok": ok, "same_across_cells": same, "differs_from_live": sorted(k for k in live if same and mans[0].get(k) != live[k])}


noise_ok = M.noise_ok   # defined in the pinned p1_matrix.py


def a1_vs_n(cells: list[Path], rows: dict) -> dict:
    """Matched single-agent baseline: within one (difficulty, seed) ALL cells (A1 n=1 and the n=4/8 arms) are cut at the same
    wall time, the same token count and the same oracle-seconds (the smallest value among them), and each cell's hypervolume
    at the cut is reported next to A1's. Descriptive only; a cell without events stays None."""
    groups: dict = {}
    for d in cells:
        r = rows[d.name]
        groups.setdefault((r["difficulty"], r["seed"]), []).append(d)
    out = {}
    for (diff, seed), ds in sorted(groups.items()):
        evs = {d.name: load(d) for d in ds}
        orc = {d.name: explore_oracle_s(evs[d.name]) for d in ds}
        wall, tok, osec = (min(rows[d.name]["wall_s"] for d in ds), min(rows[d.name]["tokens"] for d in ds), min(orc.values()))
        cmpd = compare({d.name: d for d in ds}, wall_cut=wall, oracle_cut=osec, token_cut=tok)
        a1 = next((cmpd[d.name] for d in ds if rows[d.name]["arm"] == "A1"), None)
        out[f"{diff}-s{seed}"] = {"cut": {"wall_s": wall, "tokens": tok, "oracle_s": osec},
                                  "cells": {d.name: {"arm": rows[d.name]["arm"], "agents": rows[d.name]["agents"], **cmpd[d.name],
                                                     "a1": a1} for d in ds}}
    return out


def report(runs_dir: str | Path, heldout_record: str = "", isolation_evidence: str = "") -> dict:
    runs_dir = Path(runs_dir)
    cells = sorted(d for d in runs_dir.iterdir() if (d / "cell_checks.json").exists())
    rows, checks, groups = {}, [], {}
    for d in cells:
        man = json.loads((d / "MANIFEST_P1.json").read_text())
        a = analyze(d)
        rows[d.name] = {"difficulty": man["difficulty"], "arm": man["arm"], "agents": man["agents"], "seed": man["seed"], **{
            k: a[k] for k in ("wall_s", "stop_reason", "verified", "acknowledged", "verified_per_agent_hour", "duplicate_rate",
                              "claim_denied", "hv_final", "tokens", "infra_failures", "lost_tasks", "time_to_first_extension_s")}, "infra_failed_rate": json.loads((d / "cell_checks.json").read_text()).get("infra_failed_rate")}
        checks.append(json.loads((d / "cell_checks.json").read_text()))
        groups.setdefault((man["difficulty"], man["agents"], man["seed"]), []).append(d)
    cmp = {}
    for (diff, n, seed), ds in sorted(groups.items()):
        evs = {d.name: load(d) for d in ds}
        walls = [rows[d.name]["wall_s"] for d in ds]
        toks = [rows[d.name]["tokens"] for d in ds]
        orc = [explore_oracle_s(evs[d.name]) for d in ds]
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
    iso = M.isolation_ok(isolation_evidence)
    pin = matrix_pin_status(cells)
    apin = adapter_pin_status(cells)
    if not (heldout_record and Path(heldout_record).is_file()):   # fail closed: without the held-out record G5 cannot scan its checksums
        raise SystemExit("report needs --heldout-record (the P0 held-out record file): refusing to evaluate G5 without it")
    g = M.evaluate_gates(checks, pin_ok, noise_ok(base) if base else False, frozen,
                         leak_scan(cells, leak_terms(Path(heldout_record) if heldout_record else None)), iso)
    if not pin["ok"]:   # fail closed: the gate/threshold table is not the pre-registered one
        g = {**g, "pass": False, "failed": ["PIN_MISMATCH:p1_matrix.py", *g["failed"]]}
    if not apin["ok"]:   # the code that produced the cells (or this report) is not one single, unchanged adapter
        g = {**g, "pass": False, "failed": ["PIN_MISMATCH:adapter_sources", *g["failed"]]}
    a1 = a1_vs_n(cells, rows)
    return {"matrix_pin": pin, "adapter_pin": apin, "cells": rows, "equal_budget_and_wall": cmp, "a1_vs_n": a1, "gates": g, "gate_note": M.GATE_NOTE,
            "composite": "not produced: the 30/25/35/10 mapping is unconfirmed (Pareto is primary)"}


if __name__ == "__main__":
    print(json.dumps(report(sys.argv[1], *(sys.argv[2:4])), indent=1, default=str))
