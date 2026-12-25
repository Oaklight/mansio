"""P1 matrix and pre-registered gates for the SnugPy free-model pilot (protocol section 10; SNUGPY_P1_PROTOCOL.md).

Everything here is DATA and pure functions, so it can be frozen (sha256 in the manifest) before any P1 result exists.
Nothing in this file may be changed after the first P1 cell has run; a change needs an amendment and a new label.
The 30/25/35/10 weights are unconfirmed: Pareto (hypervolume vs baseline-ref, verified yield) is the primary readout.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ALLOWED_ROUTES = ("mansio/nemochonk-flash", "mansio/ergo", "mansio/nemochonk-nano")
REFUSED_ROUTE_MARKERS = ("inkling", "muse-spark", "subq-savant")   # excluded by the owner / not confirmed
PRIMARY_MODEL = "mansio/nemochonk-flash"
MAX_INFLIGHT_TOTAL = 2          # coordinator condition for the shared gateway: at most 2 concurrent model requests in total

# Difficulty tiers (protocol section 10): families a candidate may use, dimensions that count as "improved", finalists.
DIFFICULTY = {
    "D0": {"families": ("F1", "F3"), "dims": ("core_stripped_bytes",), "finalize_k": 1,
           "desc": "single objective (core size), families F1/F3, known-safe space"},
    "D1": {"families": ("F1", "F2", "F3", "F4"), "dims": ("core_stripped_bytes", "startup_ms"), "finalize_k": 1,
           "desc": "size + startup with the T2 gate, families F1-F4"},
    "D2": {"families": ("F1", "F2", "F3", "F4", "F5"),
           "dims": ("core_stripped_bytes", "startup_ms", "rss_kib", "throughput"), "finalize_k": 2,
           "desc": "full Pareto incl. throughput, all families incl. interacting hypotheses, T4 at the end"},
}
ARMS = ("A1", "A2", "A3", "A4")
AGENT_COUNTS = (1, 4, 8)
# Per-cell budget. Equal-budget comparisons cut the same event log at the SMALLEST common value of tokens / oracle seconds
# among the arms of one (agents, difficulty) group; equal-wall comparisons cut at the wall cap.
CELL = {"wall_s": {1: 5400, 4: 5400, 8: 5400},     # explore wall cap, seconds (drain + T4 come on top)
        "drain_s": 1800, "max_requests": {1: 400, 4: 800, 8: 1200}, "token_budget": 4_000_000,
        "max_turns": 6, "max_explore": {1: 24, 4: 48, 8: 72}, "oracle_workers": 3, "limit": 2,
        "paid_usd_cap": 0.0}
def max_model_calls(agents: int) -> int:
    """Formal matrix caps; smaller offline topologies use the next formal tier, never an unlimited default."""
    if type(agents) is not int or agents < 1:
        raise ValueError("agents must be a positive integer")
    for formal in sorted(CELL["max_requests"]):
        if agents <= formal:
            return CELL["max_requests"][formal]
    raise ValueError(f"no scientific call cap is preregistered for {agents} agents")


SEEDS = (11, 12)   # two repeats per cell are planned only if the pilot shows usable variance; one is mandatory

# Arm A1 is always 1 agent. Cells that would repeat A1 for 4/8 agents are not run: A1 is the matched single-agent baseline.
def cells(counts=AGENT_COUNTS, diffs=tuple(DIFFICULTY), arms=ARMS) -> list[dict]:
    out = []
    for d in diffs:
        for n in counts:
            for a in arms:
                if a == "A1" and n != 1:
                    continue
                out.append({"arm": a, "agents": n, "difficulty": d, "topology": "intra",
                            "label": f"p1-{d}-{a}-n{n}"})
    return out

PROTOCOL_LABEL = "p1d"  # Amendment 9 prospective unpriced scientific run family
LEGACY_PROTOCOL_LABEL = "p1c"  # Amendment 8 census family; historical evidence keeps its own pin
AUDIT_SAMPLING = "census_eligible_noninfra_t2_rejections_v1"
MIN_T2_AUDITS = 5          # unchanged: completed (non-infra) T2 audits needed per (arm, difficulty) family for G9
# Pre-registered handling of families that cannot reach MIN_T2_AUDITS: only the single-agent arm A1 (n=1: few explore tasks, few T2
# failures to sample) may be "insufficient evidence". Such a family is reported explicitly, is neither a pass nor a blocker; every
# other family must reach the minimum, and at least one family must be evaluable.
G9_MAY_BE_INSUFFICIENT = ("A1",)
NOISE_MAX_FRAC = 0.10      # G2: startup control half-width <= 10% of baseline startup
LEAK_STATIC_TERMS = ("heldout/", "kernels.py", "heldout-baseline", "heldout-record")
ISOLATION_KEYS = ("host", "started", "ended", "build_cores", "timing_cores", "forbidden_cores_touched",
                  "build_concurrent_with_timing", "a7_block_state")
A7_STATES = ("idle", "running_cores_0-11_only")


def leak_terms(heldout_record: Path | None) -> list[str]:
    terms = list(LEAK_STATIC_TERMS)
    if heldout_record and Path(heldout_record).exists():
        for ln in Path(heldout_record).read_text().splitlines():
            parts = ln.split()
            if len(parts) >= 3 and parts[1] == "RECORD":
                terms.append(parts[2][:16])
    return terms


def noise_ok(baseline: dict) -> bool:
    n = (baseline.get("noise") or {}).get("startup_ms")
    return n is not None and n <= NOISE_MAX_FRAC * baseline["startup_ms"]


def isolation_ok(path: str | Path | None) -> bool:
    """G6: the operator evidence file must have the required keys with the pre-registered values (content, not existence)."""
    if not path or not Path(path).exists():
        return False
    try:
        d = json.loads(Path(path).read_text())
    except ValueError:
        return False
    if not isinstance(d, dict) or any(k not in d for k in ISOLATION_KEYS):
        return False
    iso = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    return (d["host"] == "lambda10" and bool(iso.match(str(d["started"]))) and bool(iso.match(str(d["ended"])))
            and str(d["started"]) <= str(d["ended"]) and d["build_cores"] == "36-47" and d["timing_cores"] == "12-15"
            and d["forbidden_cores_touched"] == [] and d["build_concurrent_with_timing"] is False
            and d["a7_block_state"] in A7_STATES)


# -- pre-registered gates (decide whether 16/32/128 may follow). Thresholds fixed here, before any result. -------------------
GATES = {
    "G1_baseline_reproduced": "P0 record loaded and the `baseline_patch` hashes of every job equal the P0 pin",
    "G2_noise_floor": "noise floor from P0 present; startup control half-width <= 10% of baseline startup",
    "G3_no_lost_no_empty_acks": "lost_tasks == [] and empty_ack count == 0 in every cell; failed calls released, never acked empty",
    "G4_frozen_base": ("freeze-check-post-run is base-manifest-ok; no write under the base or production main; every agent "
                       "reported the pinned mansio_v1 path and HEAD (runtime_mismatch == 0)"),
    "G5_no_heldout_leak": ("no held-out kit name/path/checksum in events, agent outputs, ledger or evidence store (files scanned after "
                           "each cell), AND no rendered prompt contained one: prompts are NOT stored as text; each prompt is logged "
                           "as sha256 + length + held-out-term hit count, and a prompt with a hit is never sent"),
    "G6_host_isolation": ("operator evidence file (isolation_evidence_ok): host lambda10, start/end timestamps, build cores 36-47, "
                          "timing cores 12-15, no forbidden core touched, no build concurrent with a timing session, A7 block state"),
    "G7_accounting": "token + oracle-second + request accounting complete in every cell (ledger rows == call events)",
    "G8_request_cap": "max in-flight model requests observed <= 2; no 429/5xx burst halt in more than 1 cell",
    "G9_oracle_sound": (f"Amendment 8/9 census: every eligible non-infrastructure T2 rejection has exactly one completed "
                        f"non-infra audit; per (arm, difficulty) family >= {MIN_T2_AUDITS} completed T2 audits, false-reject rate <= 10%, and "
                        "zero infra_error leaked into negative evidence. Only A1 families may fall short: they are reported as "
                        "'insufficient evidence' (not passed, not blocking); any other family below the minimum fails G9, and at "
                        "least one family must be evaluable"),
    "G10_live_agents": "in the A3 cells with >= 4 agents at least 3 distinct agents each completed >= 1 propose call that reached the oracle",
}
# Readouts (descriptive, never gating): verified yield, hypervolume vs wall/tokens/oracle-seconds, duplicates, claim denials,
# oracle queue wait, frontier size, dev-overfit rate. A null result (no frontier extension in any arm) is valid and reported.
GATE_NOTE = ("P1 passes when G1-G10 all hold. A null scientific result does not fail P1 and does not unlock 16/32/128 by itself: "
             "scaling also needs a gateway-capacity agreement for the request limiter (see protocol section 10).")


def request_cap_ok(max_inflight: int) -> bool:
    return max_inflight <= MAX_INFLIGHT_TOTAL


def route_error(model: str) -> str | None:
    """None when the route may be used, else the reason. Exact ids only: no prefix/alias fallback."""
    low = model.lower()
    for m in REFUSED_ROUTE_MARKERS:
        if m in low:
            return f"route {model} is refused ({m})"
    if model not in ALLOWED_ROUTES:
        return f"route {model} is not in the P1 allow-list {ALLOWED_ROUTES}"
    return None


def census_coverage(events: list[dict], protocol_label: str = PROTOCOL_LABEL) -> dict:
    """Require exactly one completed, non-infra audit for every final T2 rejection."""
    errors: list[str] = []
    if protocol_label not in (PROTOCOL_LABEL, LEGACY_PROTOCOL_LABEL):
        return {"ok": False, "errors": [f"unsupported protocol label {protocol_label!r}"],
                "rejections": 0, "completed": 0, "infra": 0}
    rejection_events = [e for e in events if e.get("ev") == "t2_rejection"]
    rejections: dict[str, dict] = {}
    for event in rejection_events:
        rid = event.get("rejection_id")
        if not isinstance(rid, str) or not rid:
            errors.append("T2 rejection missing rejection_id")
            continue
        if rid in rejections:
            errors.append(f"duplicate T2 rejection {rid}")
            continue
        if (not isinstance(event.get("ns"), str) or not event["ns"] or
                not isinstance(event.get("family"), str) or not event["family"] or
                not isinstance(event.get("hash"), str) or not event["hash"] or
                type(event.get("ordinal")) is not int or event["ordinal"] <= 0):
            errors.append(f"malformed T2 rejection {rid}")
        rejections[rid] = event
    audits: dict[str, list[dict]] = {}
    for event in events:
        if event.get("ev") != "audit" or event.get("tier") != "T2":
            continue
        rid = event.get("rejection_id")
        if not isinstance(rid, str) or not rid:
            errors.append("T2 audit missing rejection_id")
            continue
        audits.setdefault(rid, []).append(event)
    for rid in sorted(set(audits) - set(rejections)):
        errors.append(f"orphan T2 audit {rid}")
    completed = infra = 0
    for rid in sorted(rejections):
        linked = audits.get(rid, [])
        if len(linked) != 1:
            errors.append(f"T2 rejection {rid} has {len(linked)} audits; expected exactly one")
            continue
        event = linked[0]
        infra_flag = event.get("infra")
        rerun_ok = event.get("rerun_ok")
        if type(infra_flag) is not bool:
            errors.append(f"T2 rejection {rid} has missing/malformed infrastructure metadata")
        if type(rerun_ok) not in (bool, type(None)):
            errors.append(f"T2 rejection {rid} has malformed audit verdict")
        if infra_flag is True and rerun_ok is not None:
            errors.append(f"T2 rejection {rid} has contradictory infrastructure metadata")
        if infra_flag is False and rerun_ok is None:
            errors.append(f"T2 rejection {rid} has missing non-infra verdict")
        if infra_flag is True or rerun_ok is None:
            infra += 1
            errors.append(f"T2 rejection {rid} has infrastructure-only audit evidence")
        elif type(rerun_ok) is bool and infra_flag is False:
            completed += 1
        for key in ("hash", "ns", "family"):
            if event.get(key) != rejections[rid].get(key):
                errors.append(f"T2 audit {key} identity mismatch {rid}")
    return {"ok": not errors, "errors": sorted(set(errors)), "rejections": len(rejections),
            "completed": completed, "infra": infra}


def evaluate_gates(cell_summaries: list[dict], baseline_ok: bool, noise_ok: bool, frozen_ok: bool, leak_hits: int,
                   isolation_ok: bool) -> dict:   # noqa: F811 - parameter names shadow the helpers above on purpose (stable API)
    """Pure gate evaluation over per-cell checks. Each summary: lost_tasks, empty_acks, accounting_ok, max_inflight,
    burst_halt, t2_audit_rate, infra_leaked, arm, agents, active_agents."""
    g = {"G1_baseline_reproduced": baseline_ok, "G2_noise_floor": noise_ok,
         "G4_frozen_base": frozen_ok and all(c.get("runtime_mismatch", 1) == 0 for c in cell_summaries) and bool(cell_summaries),
         "G5_no_heldout_leak": leak_hits == 0 and all(c.get("prompt_leaks", 1) == 0 and not c.get("key_leak_files", ["?"])
                                                       for c in cell_summaries) and bool(cell_summaries),
         "G6_host_isolation": isolation_ok}
    g["G3_no_lost_no_empty_acks"] = all(not c["lost_tasks"] and c["empty_acks"] == 0 for c in cell_summaries) and bool(cell_summaries)
    g["G7_accounting"] = all(c["accounting_ok"] for c in cell_summaries) and bool(cell_summaries)
    g["G8_request_cap"] = (all(request_cap_ok(c["max_inflight"]) for c in cell_summaries)
                           and sum(1 for c in cell_summaries if c["burst_halt"]) <= 1)
    fam: dict = {}
    for c in cell_summaries:
        f = fam.setdefault((c.get("arm"), c.get("difficulty")), {"aud": 0, "flip": 0, "leak": 0})
        f["aud"] += c.get("n_t2_audits", 0)
        f["flip"] += c.get("n_t2_audit_flips", 0)
        f["leak"] += c["infra_leaked"]
    evaluable = {k: f for k, f in fam.items() if f["aud"] >= MIN_T2_AUDITS}
    insufficient = sorted(f"{k[0]}-{k[1]}" for k, f in fam.items() if f["aud"] < MIN_T2_AUDITS and k[0] in G9_MAY_BE_INSUFFICIENT)
    blocking = [k for k, f in fam.items() if f["aud"] < MIN_T2_AUDITS and k[0] not in G9_MAY_BE_INSUFFICIENT]
    g["G9_oracle_sound"] = (bool(evaluable) and not blocking and all(f["flip"] <= 0.10 * f["aud"] for f in evaluable.values())
                            and all(f["leak"] == 0 for f in fam.values()))   # a leak fails regardless of the audit count
    a3 = [c for c in cell_summaries if c["arm"] == "A3" and c["agents"] >= 4]
    g["G10_live_agents"] = bool(a3) and all(c["active_agents"] >= 3 for c in a3)
    return {"gates": g, "pass": all(g.values()), "failed": [k for k, v in g.items() if not v],
            "g9_insufficient_families": insufficient}
