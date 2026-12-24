"""P1 matrix and pre-registered gates for the SnugPy free-model pilot (protocol section 10; SNUGPY_P1_PROTOCOL.md).

Everything here is DATA and pure functions, so it can be frozen (sha256 in the manifest) before any P1 result exists.
Nothing in this file may be changed after the first P1 cell has run; a change needs an amendment and a new label.
The 30/25/35/10 weights are unconfirmed: Pareto (hypervolume vs baseline-ref, verified yield) is the primary readout.
"""

from __future__ import annotations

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

# -- pre-registered gates (decide whether 16/32/128 may follow). Thresholds fixed here, before any result. -------------------
GATES = {
    "G1_baseline_reproduced": "P0 record loaded and the `baseline_patch` hashes of every job equal the P0 pin",
    "G2_noise_floor": "noise floor from P0 present; startup control half-width <= 10% of baseline startup",
    "G3_no_lost_no_empty_acks": "lost_tasks == [] and empty_ack count == 0 in every cell; failed calls released, never acked empty",
    "G4_frozen_base": "freeze-check-post-run is base-manifest-ok; no write under the base or production main",
    "G5_no_heldout_leak": "grep of all prompts/logs for held-out kit names and paths finds nothing",
    "G6_host_isolation": "no process of ours on CPUs 0-11/24-35; builds only on 36-47; timing only on 12-15 and never concurrent with builds",
    "G7_accounting": "token + oracle-second + request accounting complete in every cell (ledger rows == call events)",
    "G8_request_cap": "max in-flight model requests observed <= 2; no 429/5xx burst halt in more than 1 cell",
    "G9_oracle_sound": "false-reject audit rate of T2 <= 10% and zero infra_error leaked into negative evidence",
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


def evaluate_gates(cell_summaries: list[dict], baseline_ok: bool, noise_ok: bool, frozen_ok: bool, leak_hits: int,
                   isolation_ok: bool) -> dict:
    """Pure gate evaluation over per-cell checks. Each summary: lost_tasks, empty_acks, accounting_ok, max_inflight,
    burst_halt, t2_audit_rate, infra_leaked, arm, agents, active_agents."""
    g = {"G1_baseline_reproduced": baseline_ok, "G2_noise_floor": noise_ok, "G4_frozen_base": frozen_ok,
         "G5_no_heldout_leak": leak_hits == 0, "G6_host_isolation": isolation_ok}
    g["G3_no_lost_no_empty_acks"] = all(not c["lost_tasks"] and c["empty_acks"] == 0 for c in cell_summaries) and bool(cell_summaries)
    g["G7_accounting"] = all(c["accounting_ok"] for c in cell_summaries) and bool(cell_summaries)
    g["G8_request_cap"] = (all(request_cap_ok(c["max_inflight"]) for c in cell_summaries)
                           and sum(1 for c in cell_summaries if c["burst_halt"]) <= 1)
    g["G9_oracle_sound"] = all(c["t2_audit_rate"] <= 0.10 and c["infra_leaked"] == 0 for c in cell_summaries)
    a3 = [c for c in cell_summaries if c["arm"] == "A3" and c["agents"] >= 4]
    g["G10_live_agents"] = bool(a3) and all(c["active_agents"] >= 3 for c in a3)
    return {"gates": g, "pass": all(g.values()), "failed": [k for k, v in g.items() if not v]}
