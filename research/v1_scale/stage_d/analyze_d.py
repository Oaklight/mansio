"""Preregistered Stage D metrics, computed from the event logs only (separate from the runner).
Names (design review): verified_yield = oracle-accepted new results per agent-hour. Acknowledged (acked by the queue)
and verified (oracle-accepted) are always reported separately. W = total task time, C = realized critical path."""

from __future__ import annotations

import statistics


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def _stats(xs: list[float]) -> dict:
    return {"n": len(xs), "mean": statistics.fmean(xs) if xs else None, "p95": pct(xs, 0.95), "max": max(xs) if xs else None}


def critical_path(nodes: dict[str, dict], deps: dict[str, list[str]]) -> tuple[float, list[str]]:
    """Longest path by summed node duration. nodes: id -> {"dur": float}; deps: id -> [ids it waits for]."""
    memo: dict[str, tuple[float, list[str]]] = {}

    def best(n: str) -> tuple[float, list[str]]:
        if n in memo:
            return memo[n]
        d = nodes[n]["dur"]
        cands = [best(p) for p in deps.get(n, []) if p in nodes]
        if cands:
            c, path = max(cands, key=lambda x: x[0])
            memo[n] = (c + d, path + [n])
        else:
            memo[n] = (d, [n])
        return memo[n]

    if not nodes:
        return 0.0, []
    return max((best(n) for n in nodes), key=lambda x: x[0])


def static_cp(units: list[dict]) -> int:
    by = {u["id"]: u for u in units}
    memo: dict[str, int] = {}

    def depth(u):
        if u not in memo:
            memo[u] = 1 + max((depth(d) for d in by[u]["deps"]), default=0)
        return memo[u]

    return max((depth(u) for u in by), default=0)


def analyze(ev: list[dict], meta: dict) -> dict:
    ev = sorted(ev, key=lambda e: e["t"])
    rs = next((e for e in ev if e["ev"] == "run_start"), None)
    if rs is None:
        raise ValueError("no run_start event")
    t0 = rs["t"]
    wall = meta.get("wall_s") or (ev[-1]["t"] - t0)
    n_agents = rs["agents"]
    units = {u["id"]: u for u in rs["units"]}
    adds = {e["id"]: e for e in ev if e["ev"] == "add"}
    claims: dict[str, list[dict]] = {}
    for e in ev:
        if e["ev"] == "claim":
            claims.setdefault(e["task"], []).append(e)
    verdicts: dict[str, dict] = {}
    for e in ev:
        if e["ev"] == "verdict":
            verdicts[e["task"]] = e
    verdict_events = [e for e in ev if e["ev"] == "verdict"]
    acks_ok = [e for e in ev if e["ev"] == "ack" and e.get("ok")]
    acks_bad = [e for e in ev if e["ev"] == "ack" and not e.get("ok")]
    gates = {e["unit"]: e for e in ev if e["ev"] == "gate"}
    calls = [e for e in ev if e["ev"] == "call"]
    oracle = [e for e in ev if e["ev"] == "oracle" and e.get("queued")]
    ack_t = {}
    for e in acks_ok:
        ack_t.setdefault(e["task"], e["t"])

    # --- acknowledged vs verified -----------------------------------------------------------------------------------
    verified_new = [e for e in verdict_events if e["verdict"] == "verified" and not e.get("dup") and e["task"] in ack_t]
    verified_units = [u for u, g in gates.items() if g["verdict"] == "verified"]
    failed_units = [u for u, g in gates.items() if g["verdict"] == "failed"]
    blocked_units = [u for u, g in gates.items() if g["verdict"] == "blocked"]
    ag_start = {e["agent"]: e["t"] for e in ev if e["ev"] == "agent_start"}
    ag_exit = {e["agent"]: e["t"] for e in ev if e["ev"] == "agent_exit"}
    agent_s = sum(ag_exit.get(a, ev[-1]["t"]) - t for a, t in ag_start.items()) or wall * n_agents
    weight = sum(units[u]["weight"] for u in verified_units)

    # --- critical path from traces ------------------------------------------------------------------------------------
    final_task = {u: g["final_task"] for u, g in gates.items()}
    nodes, deps = {}, {}
    for tid, ad in adds.items():
        if tid in claims and tid in verdicts:
            nodes[tid] = {"dur": max(0.0, verdicts[tid]["t"] - claims[tid][-1]["t"]), "proj": ad["proj"], "kind": ad["kind"]}
    for tid, ad in adds.items():
        d = []
        for r in ad["requires"]:
            d.append(final_task.get(r[2:], r) if r.startswith("g.") else r)
        deps[tid] = d
    C, path = critical_path(nodes, deps)
    W = sum(n["dur"] for n in nodes.values())
    cp_intra = cp_inter = 0
    for a, b in zip(path, path[1:]):
        if nodes[a]["proj"] == nodes[b]["proj"]:
            cp_intra += 1
        else:
            cp_inter += 1
    cp_by_kind: dict[str, float] = {}
    for n in path:
        cp_by_kind[nodes[n]["kind"]] = cp_by_kind.get(nodes[n]["kind"], 0.0) + nodes[n]["dur"]
    cp_oracle_wait = sum(e["wait_s"] for e in oracle if e.get("task") in set(path))
    edges = rs.get("edges", [])
    n_inter = sum(1 for e in edges if e["type"] == "inter")

    # --- oracle, V/G ------------------------------------------------------------------------------------------------
    run_s = [e["run_s"] for e in oracle]
    wait_s = [e["wait_s"] for e in oracle]
    gen_by_task: dict[str, float] = {}
    for c in calls:
        gen_by_task[c["task"]] = gen_by_task.get(c["task"], 0.0) + (c["t1"] - c["t0"])
    gen_total = sum(gen_by_task.values())
    vg_tasks = [e["run_s"] / gen_by_task[e["task"]] for e in oracle if gen_by_task.get(e["task"], 0) > 0]
    slots = meta.get("slots") or rs.get("slots") or 1
    oracle_util = sum(run_s) / (slots * wall) if wall else None

    # --- idle split and utilization -----------------------------------------------------------------------------------
    idle_dep = sum(e["t1"] - e["t0"] for e in ev if e["ev"] == "idle" and e.get("waiting"))
    idle_drained = sum(e["t1"] - e["t0"] for e in ev if e["ev"] == "idle" and not e.get("waiting"))
    lim_wait = sum(c.get("lim_wait", 0.0) for c in calls)

    # --- duplication, audit, proxy gap ---------------------------------------------------------------------------------
    dup_hash = sum(1 for e in verdict_events if e.get("dup"))
    dup_total = dup_hash + len(acks_bad)
    ack_counts: dict[str, int] = {}
    for e in acks_ok:
        ack_counts[e["task"]] = ack_counts.get(e["task"], 0) + 1
    audits = [e for e in ev if e["ev"] == "audit"]
    flips = sum(1 for e in audits if e["rerun_ok"])
    pub_ok = [e for e in verdict_events if e.get("public_ok") is True]
    pub_gap = sum(1 for e in pub_ok if e["verdict"] != "verified")

    # --- isolation ----------------------------------------------------------------------------------------------------
    allowed = rs.get("allowed", {})
    violations = [e["task"] for e in ev if e["ev"] == "claim" and e["proj"] not in allowed.get(e["agent"], [e["proj"]])
                  and e["proj"] != "_gates"]
    ready_wait: dict[str, list[float]] = {}
    for tid, ad in adds.items():
        if tid not in claims:
            continue
        rts = [ad["t"]]
        for r in ad["requires"]:
            if r.startswith("g."):
                g = gates.get(r[2:])
                if g:
                    rts.append(g["t"])
            elif r in ack_t:
                rts.append(ack_t[r])
        ready_wait.setdefault(ad["proj"], []).append(max(0.0, claims[tid][0]["t"] - max(rts)))
    ready_stats = {p: _stats(v) for p, v in ready_wait.items()}
    delay_viol = []
    base = meta.get("baseline_ready_wait")
    if base:
        f = meta.get("delay_factor", 2.0)
        delay_viol = [p for p, s in ready_stats.items() if p in base and s["mean"] is not None and s["mean"] > f * base[p]]

    # --- fault / resume -----------------------------------------------------------------------------------------------
    faults = [e for e in ev if e["ev"] == "fault"]
    resume = []
    for f in faults:
        # Cross-process logs can be buffered and timestamp-reordered. Queue attempt/fence is the recovery identity.
        if f.get("attempt") is None or f.get("fence") is None:
            later = [c for c in claims.get(f["task"], []) if c["t"] > f["t"]]  # legacy records only
            later.sort(key=lambda c: c["t"])
        else:
            later = [c for c in claims.get(f["task"], [])
                     if (c.get("attempt"), c.get("fence")) > (f.get("attempt"), f.get("fence"))]
            later.sort(key=lambda c: (c.get("attempt"), c.get("fence")))
        delay = max(0.0, later[0]["t"] - f["t"]) if later else None
        resume.append({"task": f["task"], "agent": f["agent"], "resume_delay_s": delay,
                       "resumer": later[0]["agent"] if later else None,
                       "attempt": f.get("attempt"), "fence": f.get("fence"),
                       "lease_plus_poll_s": rs.get("lease_s", 0) + rs.get("poll_s", 0)})

    tokens = sum((c.get("n_in") or 0) + (c.get("n_out") or 0) for c in calls if c["status"] == 200)
    unacked = [t for t in adds if t not in ack_t]
    return {
        "acked_tasks": len(ack_t), "verified_results": len(verified_new),
        "verified_units": len(verified_units), "failed_units": len(failed_units), "blocked_units": len(blocked_units),
        "verified_unit_weight": weight,
        "agent_hours": agent_s / 3600, "verified_yield_per_agent_hour": len(verified_new) / (agent_s / 3600) if agent_s else None,
        "wall_s": wall, "calls": len(calls), "tokens": tokens,
        "tokens_per_verified_unit": tokens / len(verified_units) if verified_units else None,
        "vg_ratio_mean": statistics.fmean(vg_tasks) if vg_tasks else None,
        "vg_ratio_total": (sum(run_s) / gen_total) if gen_total else None,
        "oracle_slots": slots, "oracle_utilization": oracle_util, "oracle_wait": _stats(wait_s), "oracle_run": _stats(run_s),
        "agent_utilization": W / (n_agents * wall) if wall else None,
        "cp_static_nodes": static_cp(rs["units"]), "cp_realized_s": C, "work_s": W,
        "ideal_parallelism_W_over_C": W / C if C else None, "realized_parallelism_W_over_wall": W / wall if wall else None,
        "cp_efficiency_C_over_wall": C / wall if wall else None,
        "cp_path": path, "cp_edges_intra": cp_intra, "cp_edges_inter": cp_inter, "cp_time_by_kind": cp_by_kind,
        "cp_oracle_wait_s": cp_oracle_wait,
        "edges_total": len(edges), "edges_inter": n_inter, "edge_share_inter": n_inter / len(edges) if edges else 0.0,
        "idle_dependency_s": idle_dep, "idle_drained_s": idle_drained, "limiter_wait_s": lim_wait,
        "model_call_s": gen_total, "oracle_wait_total_s": sum(wait_s), "oracle_run_total_s": sum(run_s),
        "duplication_rate": dup_total / len(verdict_events) if verdict_events else 0.0, "duplicate_hash_accepts": dup_hash,
        "stale_acks": len(acks_bad),
        "duplicate_acks": sum(1 for n in ack_counts.values() if n > 1),
        "audits": len(audits), "audit_false_reject_rate": flips / len(audits) if audits else None,
        "proxy_gap": pub_gap / len(pub_ok) if pub_ok else None, "public_ok_n": len(pub_ok),
        "isolation_violations": len(violations), "ready_wait_by_project": ready_stats, "delay_violations": delay_viol,
        "lost_tasks": len(unacked) if meta.get("reason") == "all_done" else 0,
        "unfinished_tasks": len(unacked) if meta.get("reason") != "all_done" else 0,
        "releases": sum(1 for e in ev if e["ev"] == "release"), "resume": resume,
        "attempts_total": len(adds), "repairs": sum(1 for a in adds.values() if a["kind"] == "impl" and a["attempt"] > 0),
        "adapters": sum(1 for a in adds.values() if a["kind"] == "adapter"),
    }


def vy_at_budget(ev: list[dict], budget_tokens: int) -> dict:
    """Verified units (count and weight) whose gate time is not later than the moment cumulative model tokens reach the
    budget. If the run never reaches it, the whole run counts and `reached` is False."""
    ev = sorted(ev, key=lambda e: e["t"])
    rs = next(e for e in ev if e["ev"] == "run_start")
    w = {u["id"]: u["weight"] for u in rs["units"]}
    cum, t_b = 0, None
    for c in sorted((e for e in ev if e["ev"] == "call" and e["status"] == 200), key=lambda e: e["t1"]):
        cum += (c.get("n_in") or 0) + (c.get("n_out") or 0)
        if cum >= budget_tokens:
            t_b = c["t1"]
            break
    ok = [g for g in ev if g["ev"] == "gate" and g["verdict"] == "verified" and (t_b is None or g["t"] <= t_b)]
    return {"budget": budget_tokens, "reached": t_b is not None, "t_rel_s": (t_b - rs["t"]) if t_b else None,
            "verified_units": len(ok), "weight": sum(w[g["unit"]] for g in ok)}


def vy_at_time(ev: list[dict], t_rel: float) -> dict:
    ev = sorted(ev, key=lambda e: e["t"])
    rs = next(e for e in ev if e["ev"] == "run_start")
    w = {u["id"]: u["weight"] for u in rs["units"]}
    ok = [g for g in ev if g["ev"] == "gate" and g["verdict"] == "verified" and g["t"] - rs["t"] <= t_rel]
    return {"t_rel_s": t_rel, "verified_units": len(ok), "weight": sum(w[g["unit"]] for g in ok)}


def compare(serial: dict, parallel: dict) -> dict:
    """Speedup and efficiency from two result JSONs of the same project set."""
    ts, tp = serial["wall_s"], parallel["wall_s"]
    k = parallel["agents"]
    m = parallel["metrics"]
    return {"speedup": ts / tp if tp else None, "parallel_efficiency": (ts / tp) / k if tp else None,
            "ideal_parallelism_W_over_C": m["ideal_parallelism_W_over_C"],
            "oracle_bound_speedup": None if not m["oracle_run_total_s"] else
            (serial["metrics"]["work_s"]) / max(m["cp_realized_s"], m["oracle_run_total_s"] / parallel["oracle_slots"]),
            "tokens_ratio_parallel_over_serial": (m["tokens"] / serial["metrics"]["tokens"]) if serial["metrics"]["tokens"] else None}
