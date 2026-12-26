"""P1 report: per-cell analysis, equal-wall / equal-budget comparisons inside each (difficulty, agents) group, and the
pre-registered gate evaluation (p1_matrix.GATES). Reads run directories only. Primary readout is Pareto (hypervolume vs
baseline-ref) and verified yield; the 30/25/35/10 mapping is unconfirmed, so NO composite number is produced here."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy import run_p1
from research.v1_scale.snugpy.analyze_snugpy import analyze, compare, explore_oracle_s, load
from research.v1_scale.snugpy.secretscan import current_keys, scan_dir


leak_terms = M.leak_terms   # defined in the pinned p1_matrix.py

NORMAL_STOP = ("wall", "max_explore", "token_budget", "call_budget", "oracle_budget")


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def matrix_expected_labels(seed: int = 11) -> set[str]:
    """The mandatory P1 matrix (review 03298f02): every (difficulty, agents, arm) cell of the first seed. A report over fewer
    cells is incomplete and must not pass the gates."""
    return {f"p1-{c['difficulty']}-{c['arm']}-n{c['agents']}-s{seed}" for c in M.cells()}


def allowed_labels() -> set[str]:
    """Mandatory first-seed labels plus the optional second seed; any other cell label is an unexpected cell (review 80bbcee)."""
    return matrix_expected_labels(11) | matrix_expected_labels(12)


def integrity_status(runs_dir: Path, cells: list[Path]) -> dict:
    """Fail-closed completeness and authenticity of the runs directory. A cell is any subdirectory; one that lacks a manifest,
    summary, events or ledger is an incomplete attempt (for example a crashed launch) and fails the report. Dry cells are
    refused in a live report, and only a normal stop reason with nothing in flight may pass."""
    dirs = sorted(d for d in runs_dir.iterdir() if d.is_dir())
    incomplete = sorted(d.name for d in dirs if not ((d / "MANIFEST_P1.json").exists() and (d / "summary.json").exists()
                                                     and (d / "events.jsonl").exists() and (d / "ledger.jsonl").exists()))
    present = {d.name for d in cells}
    missing = sorted(matrix_expected_labels() - present)
    unexpected = sorted(present - allowed_labels())   # a stray label must not enter the G9/G10 pools or the readouts
    dry, bad_stop, incomplete_run = [], [], []
    for d in cells:
        man = json.loads((d / "MANIFEST_P1.json").read_text())
        if man.get("dry"):
            dry.append(d.name)
            continue
        try:
            s = json.loads((d / "summary.json").read_text())
            start = any(json.loads(ln).get("ev") == "start" for ln in (d / "events.jsonl").read_text().splitlines()
                        if ln.startswith("{"))
            settled = (d / "ledger.jsonl").read_text().strip() != ""
        except (OSError, ValueError):
            incomplete_run.append(d.name)
            continue
        if not start or not settled:
            incomplete_run.append(d.name)   # the controller's own events/ledger, not a hand-made cell_checks file
        if (s.get("stop_reason") not in NORMAL_STOP or s.get("in_flight_at_stop") or s.get("pending_oracle_at_stop")
                or s.get("oracle_threads_alive_at_end")):
            bad_stop.append({"cell": d.name, "stop_reason": s.get("stop_reason"),
                             "in_flight_at_stop": s.get("in_flight_at_stop"),
                             "oracle_threads_alive_at_end": s.get("oracle_threads_alive_at_end")})
    ok = not (incomplete or missing or dry or bad_stop or incomplete_run or unexpected)
    return {"ok": ok, "incomplete_dirs": incomplete, "missing_cells": missing, "unexpected_cells": unexpected,
            "dry_cells": dry, "abnormal_stop": bad_stop, "incomplete_run": incomplete_run}


def pins_status(cells: list[Path]) -> dict:
    """Every manifest must pin the T2 module list, the held-out kit, the committed P0 held-out record and the committed P0
    metrics/noise files, and must carry the baseline loaded from those committed files (review 03298f02/80bbcee); a silent
    edit between cells would otherwise change the audited gate, the held-out confirmation or the acceptance baseline."""
    from research.v1_scale.snugpy.oracle_backend import load_p0_baseline
    here = Path(M.__file__).parent
    live = {"regrtest_dev_sha256": sha(here / "protocol" / "regrtest_dev.txt"),
            "heldout_kit_sha256": {p.name: sha(p) for p in sorted((here / "heldout").glob("*.py"))},
            "heldout_record_sha256": sha(run_p1.P0_DIR / "heldout-record.txt"),
            "p0_files_sha256": {n: sha(run_p1.P0_DIR / n) for n in run_p1.P0_PIN_FILES}}
    base_live = load_p0_baseline(str(run_p1.P0_DIR))
    mans = [(d.name, json.loads((d / "MANIFEST_P1.json").read_text())) for d in cells]
    bad = sorted(n for n, m in mans if any(m.get(k) != v for k, v in live.items()) or m.get("baseline") != base_live)
    return {"ok": bool(cells) and not bad, "bad_cells": bad, "live": live}


# Pre-registered pin (also in docs/research/SNUGPY_P1_PROTOCOL_20261223.md): sha256 of p1_matrix.py, which holds the gate table,
# every threshold, noise_ok, isolation_ok, leak_terms and the route allow-list. Any edit after the first cell ran changes the hash;
# the report then FAILS CLOSED. A deliberate change needs a protocol amendment, a new pin and a new run label.
PINNED_MATRIX_SHA256 = "c1a9491b1aa8364cf3369e86a1e395de1a3cb5b064adcc14fd0a3799146d2c2b"
P1C_PINNED_MATRIX_SHA256 = "98056ac620fe34e48394773a0245a28231170779df411b769eeb1fe4e80fbcf2"
LEGACY_PINNED_MATRIX_SHA256 = "dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed"
PROTOCOL_LABEL = M.PROTOCOL_LABEL


def matrix_pin_status(cells: list[Path]) -> dict:
    """Validate each manifest against its declared protocol; never mix protocol families."""
    live = hashlib.sha256(Path(M.__file__).read_bytes()).hexdigest()
    manifests = [json.loads((d / "MANIFEST_P1.json").read_text()) for d in cells]
    labels = {m.get("protocol_label") for m in manifests}
    if len(labels) != 1:
        return {"ok": False, "live": live, "pinned": PINNED_MATRIX_SHA256, "manifests": [],
                "protocol_label": PROTOCOL_LABEL, "protocol_labels": sorted(map(str, labels)),
                "run_labels": [], "error": "mixed protocol families"}
    label = next(iter(labels))
    if label == M.LEGACY_PROTOCOL_LABEL:
        expected_pin = P1C_PINNED_MATRIX_SHA256
        unpriced_ok = True  # Historical p1c manifests are validated under their own original schema/pin.
    elif label == PROTOCOL_LABEL:
        expected_pin = PINNED_MATRIX_SHA256
        unpriced_ok = all(m.get("unpriced") is True and m.get("usd_basis") == "unpriced_scientific" and
                          "price_file" not in m and "price_file_sha256" not in m and
                          type(m.get("max_model_calls")) is int and m["max_model_calls"] > 0 for m in manifests)
    else:
        return {"ok": False, "live": live, "pinned": PINNED_MATRIX_SHA256, "manifests": [],
                "protocol_label": PROTOCOL_LABEL, "protocol_labels": sorted(map(str, labels)),
                "run_labels": [], "error": "unsupported protocol family"}
    pins = [m.get("p1_matrix_sha256") for m in manifests]
    run_labels = {m.get("run_label") for m in manifests}
    run_label = next(iter(run_labels)) if len(run_labels) == 1 else ""
    roots = {d.parent.name for d in cells}
    dry_only = bool(manifests) and all(m.get("dry") is True for m in manifests)
    label_ok = (bool(run_label) and run_label.startswith(label + "-") and (dry_only or roots == {run_label}) and
                all(m.get("audit_sampling") == M.AUDIT_SAMPLING for m in manifests))
    # A historical manifest is validated against its declared protocol pin, not re-hashed under a newer matrix.
    # The active report separately requires the current matrix hash and active protocol below.
    pins_consistent = all(pin == expected_pin for pin in pins)
    current_matrix_matches = live == expected_pin
    ok = bool(cells) and pins_consistent and label_ok and unpriced_ok
    return {"ok": ok, "live": live, "current_matrix_matches": current_matrix_matches,
            "pinned": expected_pin, "manifests": sorted(set(map(str, pins))),
            "protocol_label": label, "unpriced_required": label == PROTOCOL_LABEL,
            "protocol_labels": sorted(map(str, labels)), "run_labels": sorted(map(str, run_labels)),
            "legacy_pin_rejected": label != PROTOCOL_LABEL}


def leak_scan(cell_dirs: list[Path], terms: list[str]) -> int:
    """Number of (file, term) hits under each cell directory, matching G5's pre-registered scope: events, agent stdout,
    the ledger, the evidence store, oracle results and the agent config files (an agent can read its own cfg, so
    `agN.cfg.json` stays in scope). Two harness-written files are out of scope by design: raw oracle tier logs
    (`oracle-out/**/*.log`: the oracle runs the held-out harness and legitimately names it there; agents never receive
    those logs) and `MANIFEST_P1.json` (the auditor's own pin file: since the pin amendment it must name the held-out
    kit files and the P0 held-out record to pin them, which is exactly what G5 forbids in AGENT-facing artifacts).
    Amendment 7 (2026-12-24): `agN.cfg.json` no longer carries `leak_terms` at all (the agent recomputes them from the
    committed P0 record inside its own process), so a term hit in a cfg file is a real regression, not a pin."""
    hits = 0
    bterms = [t.encode() for t in terms]
    for d in cell_dirs:
        for p in sorted(d.rglob("*")):
            if (not p.is_file() or (p.suffix == ".log" and "oracle-out" in p.relative_to(d).parts)
                    or p.name == "MANIFEST_P1.json"):   # harness-written pin file; see docstring (amendment 7)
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
    cells = sorted(d for d in runs_dir.iterdir() if d.is_dir() and (d / "MANIFEST_P1.json").exists())
    dry_names = {d.name for d in cells if json.loads((d / "MANIFEST_P1.json").read_text()).get("dry")}
    # readouts and checks come only from live matrix cells; dry runs and unexpected labels never enter them (review 80bbcee)
    good = [d for d in cells if d.name not in dry_names and d.name in allowed_labels()
            and (d / "summary.json").exists() and (d / "events.jsonl").exists()]
    def _events(d):
        try:
            return load(d)
        except (OSError, ValueError, KeyError):
            return []   # an incomplete/crashed cell is already a fail-closed integrity failure; do not crash the report
    rows, checks, groups = {}, [], {}
    for d in cells:
        man = json.loads((d / "MANIFEST_P1.json").read_text())
        ck = None
        if man.get("protocol_label") != PROTOCOL_LABEL:
            raise SystemExit("Amendment-9 report refuses legacy/mixed protocol manifests; use the preserved historical report")
        if d in good:
            a = analyze(d)
            rows[d.name] = {"difficulty": man["difficulty"], "arm": man["arm"], "agents": man["agents"], "seed": man["seed"], **{
                k: a[k] for k in ("wall_s", "stop_reason", "verified", "acknowledged", "verified_per_agent_hour", "duplicate_rate",
                                  "claim_denied", "hv_final", "tokens", "infra_failures", "lost_tasks", "time_to_first_extension_s")}}
            # the per-cell gate facts are RECOMPUTED from events.jsonl/ledger.jsonl/summary.json, never trusted from the
            # mutable cell_checks.json that the cell wrote (review 03298f02)
            live = {"ledger": str(d / "ledger.jsonl"), "unpriced": True, "usd_basis": "unpriced_scientific",
                    "max_model_calls": man["max_model_calls"], "mansio_head": (man.get("mansio_runtime") or {}).get("head"),
                    "mansio_repo": (man.get("mansio_runtime") or {}).get("repo")}
            try:
                ck = run_p1.cell_checks(d, json.loads((d / "summary.json").read_text()), live)
            except (OSError, ValueError, KeyError):
                ck = None
        if ck is None:   # incomplete/crashed cell: fail-closed placeholder, never dropped from the checks
            ck = {"arm": man.get("arm"), "agents": man.get("agents"), "lost_tasks": ["cell_incomplete"], "n_t2_audits": 0,
                  "n_t2_audit_flips": 0, "n_audit_infra": 0, "prompt_events": 0, "prompt_leaks": 1, "runtime_reports": 0,
                  "runtime_mismatch": 1, "infra_failed_rate": 1.0, "empty_acks": 1, "accounting_ok": False, "max_inflight": 0,
                  "burst_halt": False, "t2_audit_rate": 0.0, "infra_leaked": 0, "active_agents": 0, "n_calls": 0, "n_t2_verify": 0,
                  "protocol_label": PROTOCOL_LABEL, "unpriced": True, "usd_basis": "unpriced_scientific",
                  "max_model_calls": man.get("max_model_calls"), "census_ok": False, "census_errors": ["cell_incomplete"]}
        ck["difficulty"] = man["difficulty"]
        ck["seed"] = man["seed"]
        if (d / "SECRET_LEAK.txt").exists():
            ck["key_leak_files"] = ["SECRET_LEAK.txt"]
        elif current_keys():
            ck["key_leak_files"] = scan_dir(d)
        else:
            ck["key_leak_files"] = []
        ck["cell"] = d.name
        checks.append(ck)
        if d in good:
            census = M.census_coverage(_events(d))
            ck["census_ok"] = census["ok"]
            ck["census_errors"] = census["errors"]
            ck["n_t2_rejections"] = census["rejections"]
            ck["n_census_completed"] = census["completed"]
            ck["n_census_infra"] = census["infra"]
        groups.setdefault((man["difficulty"], man["agents"], man["seed"]), []).append(d)
    cmp = {}
    for (diff, n, seed), ds in sorted(groups.items()):
        ds = [d for d in ds if d.name in rows]
        if not ds:
            continue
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

    pin_ok = pin_ok and not any(e.get("cls") == "infra_error:baseline_patch_mismatch" for d in cells for e in _events(d)
                                if e.get("ev") in ("evidence", "job", "infra_failure"))
    frozen = bool(cells) and all("base-manifest-ok" in f.read_text() for f in runs_dir.glob("freeze-check*.txt")) \
        and bool(list(runs_dir.glob("freeze-check-after-*.txt")))
    iso = M.isolation_ok(isolation_evidence)
    pin = matrix_pin_status(cells)
    if not pin.get("current_matrix_matches") or pin.get("protocol_label") != PROTOCOL_LABEL:
        pin["ok"] = False
    apin = adapter_pin_status(cells)
    integ = integrity_status(runs_dir, cells)
    hpin = pins_status(cells)
    if not (heldout_record and Path(heldout_record).is_file()):   # fail closed: without the held-out record G5 cannot scan its checksums
        raise SystemExit("report needs --heldout-record (the P0 held-out record file): refusing to evaluate G5 without it")
    if sha(heldout_record) != sha(run_p1.P0_DIR / "heldout-record.txt"):   # any other file would silently shrink the G5 scan
        raise SystemExit("--heldout-record is not the committed P0 held-out record (sha256 differs): refusing")
    g = M.evaluate_gates(checks, pin_ok, noise_ok(base) if base else False, frozen,
                         leak_scan(cells, leak_terms(Path(heldout_record))), iso)
    if not pin["ok"]:   # fail closed: the gate/threshold table is not the pre-registered one
        g = {**g, "pass": False, "failed": ["PIN_MISMATCH:p1_matrix.py", *g["failed"]]}
    if not apin["ok"]:   # the code that produced the cells (or this report) is not one single, unchanged adapter
        g = {**g, "pass": False, "failed": ["PIN_MISMATCH:adapter_sources", *g["failed"]]}
    if not integ["ok"]:  # dry/crashed/partial matrix, or an abnormal stop
        g = {**g, "pass": False, "failed": ["integrity", *g["failed"]]}
    if not hpin["ok"]:   # T2 module list / held-out kit / held-out record not pinned by the manifests
        g = {**g, "pass": False, "failed": ["PIN_MISMATCH:regrtest_heldout", *g["failed"]]}
    if not checks or any(not c.get("census_ok", False) for c in checks):
        g["pass"] = False
        g["gates"]["G9_oracle_sound"] = False
        g["failed"] = list(dict.fromkeys(["G9_CENSUS_INCOMPLETE", *g["failed"], "G9_oracle_sound"]))
    a1 = a1_vs_n([d for d in cells if d.name in rows], rows)
    return {"matrix_pin": pin, "adapter_pin": apin, "integrity": integ, "pins": hpin, "cells": rows, "cell_checks": checks,
            "equal_budget_and_wall": cmp, "a1_vs_n": a1, "gates": g, "gate_note": M.GATE_NOTE,
            "composite": "not produced: the 30/25/35/10 mapping is unconfirmed (Pareto is primary)",
            "protocol_label": PROTOCOL_LABEL, "amendment": 9, "usd_basis": "unpriced_scientific"}


if __name__ == "__main__":
    print(json.dumps(report(sys.argv[1], *(sys.argv[2:4])), indent=1, default=str))
