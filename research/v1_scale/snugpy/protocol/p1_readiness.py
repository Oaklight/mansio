"""Offline Amendment-8/9 census, G10 evidence, and scale-ladder readiness checks.

These functions never launch work, allocate A7, verify prices, or authorize a run.
They fail closed on missing evidence and leave the frozen gate implementations intact.
"""

from __future__ import annotations

from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M

PROTOCOL_LABEL = M.PROTOCOL_LABEL
LEGACY_PROTOCOL_LABEL = M.LEGACY_PROTOCOL_LABEL
census_coverage = M.census_coverage
LADDER = (16, 32, 128)


def g10_oracle_readiness(events: list[dict], arm: str, agents: int) -> dict:
    """Link each originating agent's proposal to its own non-reused T1 oracle job.

    Attribution is mandatory for new p1c/p1d evidence. Legacy events without it are
    insufficient rather than guessed from shared job/cache keys.
    """
    if arm != "A3" or agents < 4:
        return {"applicable": False, "ok": False, "active_agents": 0, "required_agents": 3,
                "errors": ["G10 readiness requires an A3 cell with at least four agents"]}
    proposals = {}
    errors: list[str] = []
    if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
        return {"applicable": True, "ok": False, "active_agents": 0, "required_agents": 3,
                "errors": ["malformed event log"]}
    for event in events:
        if event.get("ev") != "proposal":
            continue
        agent, ns, cand = event.get("agent"), event.get("ns"), event.get("hash")
        if not all(isinstance(v, str) and v for v in (agent, ns, cand)):
            errors.append("malformed proposal event")
            continue
        proposals[(agent, ns, cand)] = event
    jobs = [e for e in events if e.get("ev") == "job" and e.get("tier") == "T1"]
    reached: dict[str, set[str]] = {}
    for agent, ns, cand in proposals:
        matching = [j for j in jobs if j.get("ns") == ns and j.get("cand") == cand and
                    j.get("proposal_agent") == agent]
        if not matching:
            errors.append(f"proposal lacks agent-attributed T1 oracle job: agent={agent} hash={cand}")
            continue
        if not any(type(j.get("t_claim")) in (int, float) and j.get("reused") is False for j in matching):
            errors.append(f"proposal has no non-reused T1 oracle claim: agent={agent} hash={cand}")
            continue
        reached.setdefault(agent, set()).add(cand)
    active = len(reached)
    if active < 3:
        errors.append(f"only {active} distinct agents reached the T1 oracle; required 3")
    return {"applicable": True, "ok": not errors, "active_agents": active, "required_agents": 3,
            "agents": {a: sorted(h) for a, h in sorted(reached.items())}, "errors": sorted(set(errors))}


def g10_readiness_for_cell(cell_dir: str | Path, arm: str, agents: int) -> dict:
    import json
    path = Path(cell_dir) / "events.jsonl"
    try:
        events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        return {"applicable": arm == "A3" and agents >= 4, "ok": False, "active_agents": 0,
                "required_agents": 3, "errors": [f"cannot read events: {exc}"]}
    return g10_oracle_readiness(events, arm, agents)


def g10_cells_from_report(report: dict, events_by_cell: dict[str, list[dict]]) -> list[dict]:
    """Evaluate every eligible A3 cell in a report, never a caller-selected subset."""
    cells = report.get("cell_checks") or []
    eligible = [c for c in cells if c.get("arm") == "A3" and type(c.get("agents")) is int and c["agents"] >= 4]
    if not eligible:
        return [{"cell": "", "applicable": False, "ok": False, "active_agents": 0, "required_agents": 3,
                 "errors": ["no eligible A3 n>=4 cell in report"]}]
    results = []
    for cell in eligible:
        name = cell.get("cell")
        events = events_by_cell.get(name) if isinstance(name, str) else None
        if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
            results.append({"cell": name, "applicable": True, "ok": False, "active_agents": 0,
                            "required_agents": 3, "errors": ["eligible A3 cell events are missing or malformed"]})
            continue
        if not isinstance(name, str) or name not in events_by_cell:
            results.append({"cell": name, "applicable": True, "ok": False, "active_agents": 0,
                            "required_agents": 3, "errors": ["eligible A3 cell events are missing"]})
            continue
        results.append({"cell": name, **g10_oracle_readiness(events_by_cell[name], "A3", cell["agents"])})
    return results


def _g10_projection(result: dict) -> dict:
    return {key: result.get(key) for key in ("cell", "applicable", "ok", "active_agents", "required_agents", "agents", "errors")}


def scale_ladder_readiness(report: dict, capacity: dict | None, a7_window: dict | None,
                           g10_cells: list[dict] | None = None,
                           events_by_cell: dict[str, list[dict]] | None = None) -> dict:
    """Recompute evidence readiness from raw events; never authorize a launch.

    Caller-supplied G10 results are checked against raw events, never trusted as
    a substitute. Capacity/A7 fields are external attestations, not verified here.
    """
    reasons: list[str] = []
    gates = report.get("gates") or {}
    if gates.get("pass") is not True:
        reasons.append("P1 gates have not passed")
    matrix = report.get("matrix_pin") or {}
    report_protocol = matrix.get("protocol_label") or report.get("protocol_label")
    active_protocol = report_protocol in (PROTOCOL_LABEL, LEGACY_PROTOCOL_LABEL)
    unpriced_required = report_protocol == PROTOCOL_LABEL
    run_labels = matrix.get("run_labels")
    if (matrix.get("ok") is not True or not active_protocol or
            (report.get("adapter_pin") or {}).get("ok") is not True or
            (report.get("integrity") or {}).get("ok") is not True or (report.get("pins") or {}).get("ok") is not True or
            report.get("protocol_label") != report_protocol or not isinstance(run_labels, list) or len(run_labels) != 1 or
            not isinstance(run_labels[0], str) or not run_labels[0].startswith(str(report_protocol) + "-")):
        reasons.append("report is not a single-run valid Amendment-8/9 report")
    run_label = run_labels[0] if isinstance(run_labels, list) and len(run_labels) == 1 and isinstance(run_labels[0], str) else ""
    checks = report.get("cell_checks") or []
    if not checks:
        reasons.append("report has no cell checks")
    if any(c.get("protocol_label") != report_protocol for c in checks):
        reasons.append("report contains a cell from another protocol")
    names = [c.get("cell") for c in checks]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        reasons.append("report cell identities are missing or duplicated")
    if isinstance(events_by_cell, dict) and set(events_by_cell) != set(names):
        reasons.append("raw event cell set does not match the report")

    derived_g10: list[dict] = []
    if not isinstance(events_by_cell, dict):
        reasons.append("raw cell events are required for census and G10 revalidation")
        reasons.append("independent multi-agent G10 oracle evidence is incomplete for every eligible A3 cell")
    else:
        for cell in checks:
            name = cell.get("cell")
            events = events_by_cell.get(name) if isinstance(name, str) else None
            if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
                reasons.append(f"raw events are missing or malformed for cell {name}")
                continue
            starts = [e for e in events if e.get("ev") == "start"]
            if len(starts) != 1:
                reasons.append(f"cell {name} does not have exactly one start event")
            else:
                start = starts[0]
                expected_label = f"p1-{cell.get('difficulty')}-{cell.get('arm')}-n{cell.get('agents')}-s{cell.get('seed')}"
                cfg = start.get("cfg") or {}
                if (name != expected_label or start.get("arm") != cell.get("arm") or
                        start.get("agents") != cell.get("agents") or cfg.get("protocol_label") != report_protocol or
                        start.get("run_label") != run_label):
                    reasons.append(f"cell {name} start identity/protocol does not match the report")
            model_calls = [e for e in events if e.get("ev") == "model_call"]
            if unpriced_required:
                if any(e.get("usd_basis") != "unpriced_scientific" for e in model_calls):
                    reasons.append(f"cell {name} has missing/wrong unpriced model-call metadata")
                cap = cell.get("max_model_calls")
                if type(cap) is not int or cap < 1 or len(model_calls) > cap:
                    reasons.append(f"cell {name} exceeds or lacks its scientific model-call cap")
            census = M.census_coverage(events)
            expected = (census["ok"], census["rejections"], census["completed"], census["infra"])
            recorded = (cell.get("census_ok"), cell.get("n_t2_rejections"),
                        cell.get("n_census_completed"), cell.get("n_census_infra"))
            if not census["ok"] or recorded != expected:
                reasons.append(f"census coverage is incomplete or stale for cell {name}")
        derived_g10 = g10_cells_from_report(report, events_by_cell)
        if any(c.get("applicable") is not True or c.get("ok") is not True for c in derived_g10):
            reasons.append("independent multi-agent G10 oracle evidence is incomplete for every eligible A3 cell")
        if g10_cells is not None:
            supplied = [_g10_projection(c) for c in g10_cells if isinstance(c, dict)]
            derived = [_g10_projection(c) for c in derived_g10]
            if supplied != derived:
                reasons.append("caller-supplied G10 results disagree with raw events")

    capacity = capacity if isinstance(capacity, dict) else {}
    if capacity.get("owner_approved") is not True or not capacity.get("source"):
        reasons.append("owner-approved gateway capacity agreement is absent")
    if unpriced_required:
        if (report.get("usd_basis") != "unpriced_scientific" or
                any(c.get("unpriced") is not True or c.get("usd_basis") != "unpriced_scientific" or
                    type(c.get("max_model_calls")) is not int or c["max_model_calls"] < 1 for c in checks)):
            reasons.append("unpriced scientific manifest metadata or scientific call cap is absent")
        if any("price_file" in c or "price_file_sha256" in c for c in checks):
            reasons.append("forbidden price metadata is present")
    limit = capacity.get("max_inflight")
    if type(limit) is not int or not 1 <= limit <= 2:
        reasons.append("capacity agreement must pin max_inflight to 1 or 2")
    verified_agents = capacity.get("verified_active_agents")
    if type(verified_agents) is not int or verified_agents < 1:
        reasons.append("verified active-agent capacity is absent")
        verified_agents = 0
    a7_window = a7_window if isinstance(a7_window, dict) else {}
    if a7_window.get("assigned") is not True or not a7_window.get("coordinator"):
        reasons.append("explicit A7 window assignment is absent")
    a7_max = a7_window.get("max_agents")
    if type(a7_max) is not int or a7_max < 1:
        reasons.append("A7 window max_agents is absent")
        a7_max = 0
    steps = []
    for n in LADDER:
        step_reasons = list(reasons)
        if verified_agents < n:
            step_reasons.append(f"verified active-agent capacity {verified_agents} < {n}")
        if a7_max < n:
            step_reasons.append(f"A7 max_agents {a7_max} < {n}")
        steps.append({"agents": n, "ready": not step_reasons, "blocked_reasons": sorted(set(step_reasons))})
    return {"ready": bool(steps) and all(s["ready"] for s in steps), "steps": steps,
            "blocked_reasons": sorted(set(reasons)), "launch_authorized": False,
            "g10_recomputed": derived_g10,
            "note": "Offline evidence readiness only; raw events are revalidated, capacity/A7 attestations are not authenticated, no price verification is required, and explicit A7 approval is still required."}
