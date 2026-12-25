from research.v1_scale.stage_d import analyze_d as A


def trace():
    """A(2s) -> B(3s), A -> C(1s), {B,C} -> D(2s); two agents; D in another project (one inter edge). t0 = 100.
    Hand-checked: C = 2+3+2 = 7 s via A,B,D; W = 8 s; W/C = 8/7."""
    units = [{"id": "p0.A", "kind": "impl", "proj": "p0", "deps": [], "weight": 1.0},
             {"id": "p0.B", "kind": "impl", "proj": "p0", "deps": ["p0.A"], "weight": 1.0},
             {"id": "p0.C", "kind": "impl", "proj": "p0", "deps": ["p0.A"], "weight": 1.0},
             {"id": "p1.D", "kind": "release", "proj": "p1", "deps": ["p0.B", "p0.C"], "weight": 2.0}]
    ev = [{"ev": "run_start", "t": 100.0, "agents": 2, "units": units, "slots": 1, "allowed": {"a0": ["p0", "p1"], "a1": ["p0"]},
           "edges": [{"from": "p0.A", "to": "p0.B", "type": "intra"}, {"from": "p0.A", "to": "p0.C", "type": "intra"},
                     {"from": "p0.B", "to": "p1.D", "type": "inter"}, {"from": "p0.C", "to": "p1.D", "type": "inter"}],
           "lease_s": 1.0, "poll_s": 0.2},
          {"ev": "agent_start", "agent": "a0", "t": 100.0}, {"ev": "agent_start", "agent": "a1", "t": 100.0}]
    spec = [("p0.A.a0", "p0.A", "p0", "impl", [], "a0", 100, 102, "verified"),
            ("p0.B.a0", "p0.B", "p0", "impl", ["g.p0.A"], "a0", 102, 105, "verified"),
            ("p0.C.a0", "p0.C", "p0", "impl", ["g.p0.A"], "a1", 102, 103, "verified"),
            ("p1.D.a0", "p1.D", "p1", "release", ["g.p0.B", "g.p0.C"], "a0", 105, 107, "verified")]
    for tid, unit, proj, kind, req, ag, c, v, verdict in spec:
        ev += [{"ev": "add", "id": tid, "unit": unit, "kind": kind, "attempt": 0, "proj": proj, "requires": req, "t": 100.0},
               {"ev": "claim", "task": tid, "agent": ag, "proj": proj, "t": float(c)},
               {"ev": "verdict", "task": tid, "unit": unit, "kind": kind, "verdict": verdict, "public_ok": None, "t": float(v)},
               {"ev": "ack", "task": tid, "ok": True, "t": v + 0.01},
               {"ev": "gate", "unit": unit, "verdict": verdict, "final_task": tid, "t": v + 0.02}]
    ev += [{"ev": "agent_exit", "agent": "a0", "t": 107.5}, {"ev": "agent_exit", "agent": "a1", "t": 107.5}]
    return ev


def test_critical_path_hand_checked_dag():
    m = A.analyze(trace(), {"wall_s": 7.5, "slots": 1, "reason": "all_done"})
    assert abs(m["cp_realized_s"] - 7.0) < 1e-6 and abs(m["work_s"] - 8.0) < 1e-6
    assert m["cp_path"] == ["p0.A.a0", "p0.B.a0", "p1.D.a0"]
    assert abs(m["ideal_parallelism_W_over_C"] - 8 / 7) < 1e-6
    assert abs(m["cp_efficiency_C_over_wall"] - 7 / 7.5) < 1e-6
    assert m["cp_static_nodes"] == 3 and m["cp_edges_intra"] == 1 and m["cp_edges_inter"] == 1
    assert m["edge_share_inter"] == 0.5
    assert m["acked_tasks"] == 4 and m["verified_results"] == 4 and m["verified_units"] == 4
    assert m["verified_unit_weight"] == 5.0
    assert m["duplicate_acks"] == 0 and m["lost_tasks"] == 0 and m["isolation_violations"] == 0
    assert abs(m["verified_yield_per_agent_hour"] - 4 / (15.0 / 3600)) < 1e-6


def test_isolation_violation_and_duplicate_detection_and_acked_vs_verified():
    ev = trace()
    ev.append({"ev": "claim", "task": "x", "agent": "a1", "proj": "p1", "t": 106.0})  # a1 is not allowed in p1
    ev.append({"ev": "ack", "task": "p0.A.a0", "ok": True, "t": 108.0})  # second successful ack of one task
    ev.append({"ev": "ack", "task": "p0.C.a0", "ok": False, "t": 108.0})  # stale ack: duplicated work
    for e in ev:
        if e["ev"] == "verdict" and e["task"] == "p0.C.a0":
            e["dup"] = True  # duplicate artifact hash
    m = A.analyze(sorted(ev, key=lambda e: e["t"]), {"wall_s": 8.0, "slots": 1, "reason": "all_done"})
    assert m["isolation_violations"] == 1 and m["duplicate_acks"] == 1
    assert m["duplicate_hash_accepts"] == 1 and m["stale_acks"] == 1 and m["duplication_rate"] == 0.5
    assert m["acked_tasks"] == 4 and m["verified_results"] == 3  # acked and verified are reported separately


def test_vy_at_budget_and_time_and_equal_budget_accounting():
    ev = trace()
    # tokens: 1000 per call, one call finishing at 101, 104, 106 -> budget 2000 is reached at t=104
    for t in (101.0, 104.0, 106.0):
        ev.append({"ev": "call", "task": "p0.A.a0", "t0": t - 0.5, "t1": t, "status": 200, "n_in": 600, "n_out": 400, "lim_wait": 0.0, "t": t})
    ev = sorted(ev, key=lambda e: e["t"])
    b = A.vy_at_budget(ev, 2000)
    assert b["reached"] and abs(b["t_rel_s"] - 4.0) < 1e-6 and b["verified_units"] == 2  # A (t=102) and C (t=103)
    assert A.vy_at_budget(ev, 10**9)["reached"] is False and A.vy_at_budget(ev, 10**9)["verified_units"] == 4
    assert A.vy_at_time(ev, 5.5)["verified_units"] == 3 and A.vy_at_time(ev, 7.5)["weight"] == 5.0


def test_oracle_utilization_wait_and_vg():
    ev = trace()
    ev.append({"ev": "oracle", "task": "p0.B.a0", "kind": "unit", "t_req": 102.0, "t_start": 102.5, "t_end": 103.5, "wait_s": 0.5,
               "run_s": 1.0, "queued": True, "status": "ok", "t": 103.5})
    ev.append({"ev": "call", "task": "p0.B.a0", "t0": 102.0, "t1": 104.0, "status": 200, "n_in": 10, "n_out": 10, "lim_wait": 0.25,
               "t": 104.0})
    m = A.analyze(sorted(ev, key=lambda e: e["t"]), {"wall_s": 8.0, "slots": 2, "reason": "all_done"})
    assert abs(m["oracle_utilization"] - 1.0 / (2 * 8.0)) < 1e-9 and m["oracle_wait"]["max"] == 0.5
    assert abs(m["vg_ratio_total"] - 0.5) < 1e-9 and m["limiter_wait_s"] == 0.25 and m["cp_oracle_wait_s"] == 0.5


def test_critical_path_function_directly():
    nodes = {"a": {"dur": 1.0}, "b": {"dur": 5.0}, "c": {"dur": 1.0}, "d": {"dur": 1.0}}
    c, path = A.critical_path(nodes, {"c": ["a", "b"], "d": ["c"]})
    assert c == 7.0 and path == ["b", "c", "d"]


def test_fault_resume_uses_attempt_fence_not_buffered_timestamp_order():
    ev = [
        {"ev": "run_start", "t": 0, "agents": 2, "units": [], "lease_s": 10, "poll_s": 0.1},
        {"ev": "fault", "t": 5, "agent": "a0", "task": "x", "attempt": 1, "fence": 10},
        {"ev": "claim", "t": 4, "agent": "a1", "task": "x", "proj": "p0", "attempt": 2, "fence": 20},
        {"ev": "run_end", "t": 6},
    ]
    resume = A.analyze(ev, {"reason": "all_done", "wall_s": 6})["resume"]
    assert resume[0]["resumer"] == "a1" and resume[0]["resume_delay_s"] == 0


def test_legacy_fault_resume_keeps_timestamp_fallback():
    ev = [
        {"ev": "run_start", "t": 0, "agents": 2, "units": [], "lease_s": 10, "poll_s": 0.1},
        {"ev": "fault", "t": 5, "agent": "a0", "task": "x"},
        {"ev": "claim", "t": 7, "agent": "a1", "task": "x", "proj": "p0"},
        {"ev": "run_end", "t": 8},
    ]
    resume = A.analyze(ev, {"reason": "all_done", "wall_s": 8})["resume"]
    assert resume[0]["resumer"] == "a1" and resume[0]["resume_delay_s"] == 2
