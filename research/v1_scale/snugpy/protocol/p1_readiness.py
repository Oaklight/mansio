"""Offline Amendment-8 census, G10 evidence, and scale-ladder readiness checks.

These functions never launch work, allocate A7, verify prices, or authorize a run.
They fail closed on missing evidence and leave the frozen gate implementations intact.
"""

from __future__ import annotations

import re
from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M

PROTOCOL_LABEL = M.PROTOCOL_LABEL
census_coverage = M.census_coverage
LADDER = (16, 32, 128)
HEX256 = re.compile(r"[0-9a-f]{64}")


def g10_oracle_readiness(events: list[dict], arm: str, agents: int) -> dict:
    """Link each originating agent's proposal to its own non-reused T1 oracle job.

    Attribution is mandatory for new p1c evidence. Legacy events without it are
    insufficient rather than guessed from shared job/cache keys.
    """
    if arm != "A3" or agents < 4:
        return {"applicable": False, "ok": False, "active_agents": 0, "required_agents": 3,
                "errors": ["G10 readiness requires an A3 cell with at least four agents"]}
    proposals = {}
    errors: list[str] = []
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
        if not isinstance(name, str) or name not in events_by_cell:
            results.append({"cell": name, "applicable": True, "ok": False, "active_agents": 0,
                            "required_agents": 3, "errors": ["eligible A3 cell events are missing"]})
            continue
        results.append({"cell": name, **g10_oracle_readiness(events_by_cell[name], "A3", cell["agents"])})
    return results


def scale_ladder_readiness(report: dict, capacity: dict | None, a7_window: dict | None,
                           g10_cells: list[dict] | None) -> dict:
    """Evaluate evidence readiness for 16/32/128; never returns launch authorization."""
    reasons: list[str] = []
    gates = (report.get("gates") or {})
    if gates.get("pass") is not True:
        reasons.append("P1 gates have not passed")
    matrix = report.get("matrix_pin") or {}
    if matrix.get("ok") is not True or matrix.get("protocol_label") != PROTOCOL_LABEL:
        reasons.append("report is not a valid p1c Amendment-8 report")
    checks = report.get("cell_checks") or []
    if not checks or any(c.get("protocol_label") != PROTOCOL_LABEL or c.get("census_ok") is not True for c in checks):
        reasons.append("G9 census coverage is incomplete")
    eligible_g10 = [c for c in checks if c.get("arm") == "A3" and type(c.get("agents")) is int and c["agents"] >= 4]
    g10_by_cell = {c.get("cell"): c for c in (g10_cells or []) if isinstance(c, dict)}
    if (not eligible_g10 or not g10_cells or
            any(c.get("cell") not in g10_by_cell or g10_by_cell[c.get("cell")].get("applicable") is not True
                or g10_by_cell[c.get("cell")].get("ok") is not True for c in eligible_g10)):
        reasons.append("independent multi-agent G10 oracle evidence is incomplete for every eligible A3 cell")
    capacity = capacity if isinstance(capacity, dict) else {}
    if capacity.get("owner_approved") is not True or not capacity.get("source"):
        reasons.append("owner-approved gateway capacity agreement is absent")
    if capacity.get("price_file_owner_verified") is not True or not HEX256.fullmatch(str(capacity.get("price_file_sha256", ""))):
        reasons.append("owner-verified zero-rate price file evidence is absent")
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
            "note": "Offline evidence readiness only; explicit owner/A7 approval and a future window are still required."}
