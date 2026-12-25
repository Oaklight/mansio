import json
import os
import threading
import time

import pytest

from research.v1_scale.stage_d import analyze_d
from research.v1_scale.stage_d.fileslots import FileSlots
from research.v1_scale.stage_d.run_d import children_count, parser, read_logs_of, run

PRICE = {"mansio/gpt-6-luna": {"in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0, "source": "TEST-free", "verified": True}}


def go(tmp_path, *extra, label=None, dry_config=None, k="4"):
    pf = tmp_path / "prices.json"
    pf.write_text(json.dumps(PRICE))
    args = ["--dry", "--out", str(tmp_path / "out"), "--price-file", str(pf), "--scratch", str(tmp_path), "--k", k,
            "--wall-cap", "240", "--backoff-s", "0.01", "--poll-s", "0.05", "--oracle-limit-s", "1.0",
            "--dry-config", json.dumps({"latency": 0.01, **(dry_config or {})}), *extra]
    if label:
        args += ["--label", label]
    return run(parser().parse_args(args))


def events(tmp_path, label, agents):
    out = tmp_path / "out"
    ev = [json.loads(ln) for ln in (out / f"{label}.controller.jsonl").read_text().splitlines()]
    for i in range(agents):
        ev += read_logs_of(out, label, i)
    return sorted(ev, key=lambda e: e["t"])


def common_invariants(r):
    assert r["empty_acks"] == 0
    assert r["children_left_running"] == 0 and r["children_needing_sigkill"] == 0 and children_count() == 0
    assert r["metrics"]["duplicate_acks"] == 0
    assert r["scratch_cleaned"] is True


def go_unpriced(tmp_path, *extra, label=None, dry_config=None):
    args = ["--dry", "--out", str(tmp_path / "out"), "--scratch", str(tmp_path), "--k", "4",
            "--wall-cap", "240", "--backoff-s", "0.01", "--poll-s", "0.05", "--oracle-limit-s", "1.0",
            "--dry-config", json.dumps({"latency": 0.01, **(dry_config or {})}), *extra]
    if label:
        args += ["--label", label]
    return run(parser().parse_args(args))


def test_unpriced_scientific_mode_omits_price_file_and_metadata(tmp_path):
    r = go_unpriced(tmp_path, "--agents", "1", "--cap", "0", dry_config={"record": True})
    assert r["end_reason"] == "all_done" and r["units"] == {"verified": 6, "failed": 0, "blocked": 0, "open": 0}
    common_invariants(r)
    assert r["usd_basis"] == "unpriced_scientific"
    assert "price_file_sha256" not in r and "price_file" not in r
    assert r["ledger"]["unpriced"] is True
    assert r["ledger"]["usd_budget_enforced"] is False
    assert r["ledger"]["total_usd"] == 0.0
    assert r["ledger"]["tokens_in_committed"] > 0 and r["ledger"]["tokens_out_reasoning_committed"] > 0
    assert r["metrics"]["tokens"] > 0


def test_unpriced_scientific_mode_still_enforces_token_caps(tmp_path):
    r = go_unpriced(tmp_path, "--agents", "2", "--max-out-tokens", "50")
    assert r["end_reason"] == "budget" and r["units"]["verified"] == 0
    common_invariants(r)
    assert r["usd_basis"] == "unpriced_scientific"


def test_unpriced_scientific_mode_rejects_estimated_rates(tmp_path):
    with pytest.raises(SystemExit, match="--estimated-rates requires --price-file"):
        go_unpriced(tmp_path, "--agents", "1", "--estimated-rates")


def test_serial_arm_fresh_context_labels_and_cleanup(tmp_path):
    r = go(tmp_path, "--agents", "1", "--topology", "intra", dry_config={"record": True})
    assert r["end_reason"] == "all_done" and r["units"] == {"verified": 6, "failed": 0, "blocked": 0, "open": 0}
    common_invariants(r)
    assert r["acked"] == 6 and r["verified_results"] == 6 and r["metrics"]["lost_tasks"] == 0
    assert r["request_limited"] is False and r["cumulative"] is False
    assert r["queue_backend"] and r["durability_measured"] == (r["queue_backend"] != "tmpfs")
    assert len(r["host_load"]["start"]) == 3 and len(r["host_load"]["end"]) == 3
    assert set(r["provenance"]) == {"git_head", "src_tree", "dirty"}
    assert not list(tmp_path.glob("stage-d-*"))


def test_cumulative_serial_arm_is_optional_and_only_serial(tmp_path):
    with pytest.raises(SystemExit):
        go(tmp_path, "--agents", "2", "--cumulative")
    r = go(tmp_path, "--agents", "1", "--cumulative", label="cum", dry_config={"record": True})
    assert r["end_reason"] == "all_done" and r["cumulative"] is True


def test_fresh_context_prompts_carry_no_cross_task_memory(tmp_path, monkeypatch):
    import research.v1_scale.stage_d.run_d as rd

    kept = {}
    real_rmtree = rd.shutil.rmtree

    def keep(path, *a, **k):  # keep the dry prompt log of the finished run for inspection
        p = os.path.join(str(path), "dry", "prompts.jsonl")
        if os.path.exists(p):
            kept["rows"] = [json.loads(ln) for ln in open(p)]
        return real_rmtree(path, *a, **k)

    monkeypatch.setattr(rd.shutil, "rmtree", keep)
    go(tmp_path, "--agents", "1", dry_config={"record": True})
    assert kept["rows"] and not any(r["has_memory"] for r in kept["rows"])
    assert all(r["n_turn_lines"] <= 6 for r in kept["rows"])  # transcript is per task only
    kept.clear()
    go(tmp_path, "--agents", "1", "--cumulative", label="cum2", dry_config={"record": True})
    assert any(r["has_memory"] for r in kept["rows"])


def test_dynamic_repair_and_adapter_spawn_and_failure_accounting(tmp_path):
    inj = {"p0.k0": ["edge"], "p0.k1": ["wrong_hidden"]}  # k0: contract-only bug (R2), k1: hidden bug (R1)
    r = go(tmp_path, "--agents", "2", dry_config={"inject": inj})
    assert r["end_reason"] == "all_done" and r["units"]["verified"] == 6
    m = r["metrics"]
    assert m["repairs"] == 1 and m["adapters"] == 1 and m["attempts_total"] >= 6 + 3
    assert m["acked_tasks"] > m["verified_results"] - 1 and m["proxy_gap"] is not None and m["proxy_gap"] > 0
    common_invariants(r)
    # persistent failure: three bad attempts -> unit failed, dependants blocked without any model call
    r2 = go(tmp_path, "--agents", "2", label="fail", dry_config={"inject": {"p0.k1": ["wrong_hidden"] * 3}})
    assert r2["end_reason"] == "all_done"
    assert r2["units"]["failed"] == 1 and r2["units"]["blocked"] >= 3 and r2["units"]["open"] == 0
    assert r2["metrics"]["lost_tasks"] == 0
    ev = events(tmp_path, "fail", 2)
    blocked = {e["task"] for e in ev if e["ev"] == "verdict" and e["verdict"] == "blocked"}
    called = {e["task"] for e in ev if e["ev"] == "call"}
    assert blocked and not (blocked & called)
    common_invariants(r2)


def test_inter_topology_has_no_cross_project_requires_and_shared_pool(tmp_path):
    r = go(tmp_path, "--agents", "2", "--topology", "inter", "--m", "2", "--policy", "roam", "--limit", "2")
    assert r["end_reason"] == "all_done" and r["units"]["verified"] == 12
    ev = events(tmp_path, "inter-k2", 2)
    for a in (e for e in ev if e["ev"] == "add"):
        proj = a["proj"]
        assert all(rq.startswith("g." + proj + ".") or rq.startswith(proj + ".") for rq in a["requires"]), a
    assert r["metrics"]["edges_inter"] == 0 and r["metrics"]["isolation_violations"] == 0
    assert r["request_limited"] is False
    common_invariants(r)


def test_hybrid_disjoint_pools_release_edges_isolation(tmp_path):
    r = go(tmp_path, "--agents", "2", "--topology", "hybrid", "--m", "2", "--k", "3", "--release-edges",
           "--pool-mode", "disjoint", "--limit", "1")
    assert r["end_reason"] == "all_done" and r["request_limited"] is True  # limiter 1 < 2 agents
    assert r["units"]["failed"] == 0 and r["units"]["blocked"] == 0 and r["units"]["open"] == 0
    m = r["metrics"]
    assert m["isolation_violations"] == 0 and m["edges_inter"] > 0 and m["edge_share_inter"] > 0
    ev = events(tmp_path, "hybrid-k2", 2)
    seen = {}
    for e in ev:
        if e["ev"] == "claim":
            seen.setdefault(e["agent"], set()).add(e["proj"])
    assert seen["a0"] <= {"p0", "plat", "sys"} and seen["a1"] <= {"p1", "plat", "sys"}
    assert m["limiter_wait_s"] >= 0 and set(m["ready_wait_by_project"]) >= {"p0", "p1"}
    common_invariants(r)


def test_token_budget_stop(tmp_path):
    r = go(tmp_path, "--agents", "2", "--max-out-tokens", "50")
    assert r["end_reason"] == "budget" and r["units"]["verified"] == 0
    common_invariants(r)
    assert r["metrics"]["releases"] >= 1  # the claimed task is released, never acked empty


def test_error_burst_halts_run_and_failed_calls_are_released(tmp_path):
    fc = {"p0.impl.k0.a0": 5}  # the first calls fail with HTTP 500: three within 60 s trip the burst halt
    r = go(tmp_path, "--agents", "1", "--k", "4", dry_config={"fail_calls": fc})
    assert r["end_reason"] == "halt_error_burst" and r["acked"] == 0
    assert r["metrics"]["releases"] >= 3
    common_invariants(r)


def test_error_burst_counts_every_non_200_status(tmp_path):
    fc = {"p0.impl.k0.a0": 5}  # 404 is not 429/5xx but still a failed call: three within 60 s halt the run
    r = go(tmp_path, "--agents", "1", "--k", "4", dry_config={"fail_calls": fc, "fail_status": 404})
    assert r["end_reason"] == "halt_error_burst" and r["acked"] == 0
    common_invariants(r)


def test_consecutive_anomalous_200_halts(tmp_path):
    r = go(tmp_path, "--agents", "1", dry_config={"empty200": 5})
    assert r["end_reason"] == "halt_anomaly" and r["acked"] == 0
    common_invariants(r)


def test_kill_arm_resume_by_another_agent(tmp_path):
    # Two load-sensitive parameters, both found by running this test 30x under 10 CPU spinners (kept run dirs):
    # (1) --wall-cap 240 is a hang guard (starting two agent PROCESSES alone can exceed the default 60 s under that load);
    # (2) --lease-ms 10000: with 2500 the resuming agent's own claim of the killed agent's task could expire before its ack
    #     (stale claim -> attempt budget spent -> task dead-lettered -> the run can never finish). That is lease-too-short-for-load,
    #     not a limiter/engine bug; the resume-delay assertion below scales with the lease. The earlier true hang was a zombie
    #     limiter ticket (fixed in fileslots.pid_alive + run_d reaping; see test_zombie_holder_ticket_is_reaped).
    r = go(tmp_path, "--agents", "2", "--kill", "--kill-agent", "a1", "--kill-after", "0.0", "--lease-ms", "10000",
           "--wall-cap", "240", dry_config={"latency": 0.12})
    assert r["end_reason"] == "all_done" and len(r["faults"]) == 1 and r["units"]["verified"] == 6
    m = r["metrics"]
    assert m["duplicate_acks"] == 0 and r["empty_acks"] == 0
    res = m["resume"][0]
    assert res["resumer"] == "a0" and 0 < res["resume_delay_s"] < res["lease_plus_poll_s"] + 3.0
    assert r["children_left_running"] == 0 and children_count() == 0


def test_equal_budget_accounting_across_arms(tmp_path):
    s = go(tmp_path, "--agents", "1", label="serial")
    p = go(tmp_path, "--agents", "2", label="par2")
    es, ep = events(tmp_path, "serial", 1), events(tmp_path, "par2", 2)
    ts, tp = s["metrics"]["tokens"], p["metrics"]["tokens"]
    b = min(ts, tp)
    a_s, a_p = analyze_d.vy_at_budget(es, b), analyze_d.vy_at_budget(ep, b)
    assert a_s["verified_units"] <= s["units"]["verified"] and a_p["verified_units"] <= p["units"]["verified"]
    assert analyze_d.vy_at_budget(es, ts * 10)["reached"] is False
    assert analyze_d.vy_at_time(es, p["wall_s"])["verified_units"] <= s["units"]["verified"]
    c = analyze_d.compare(s, p)
    assert c["speedup"] > 0 and c["tokens_ratio_parallel_over_serial"] > 0


def test_live_mode_is_refused_off_lambda10_and_without_approval(tmp_path, monkeypatch):
    monkeypatch.delenv("MANSIO_ALLOW_LOCAL_SMOKE", raising=False)
    monkeypatch.delenv("MANSIO_STAGE_D_APPROVAL", raising=False)
    pf = tmp_path / "p.json"
    pf.write_text(json.dumps(PRICE))
    a = parser().parse_args(["--out", str(tmp_path / "o"), "--price-file", str(pf), "--scratch", str(tmp_path)])
    with pytest.raises(SystemExit):
        run(a)
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")  # review 03298f02: the smoke flag must NOT bypass the host guard
    with pytest.raises(SystemExit, match="only on lambda10"):
        run(a)
    import socket
    from research.v1_scale import hostguard
    monkeypatch.delenv("MANSIO_ALLOW_LOCAL_SMOKE", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: hostguard.HOST)  # pretend lambda10: the approval gate still refuses
    with pytest.raises(SystemExit, match="MANSIO_STAGE_D_APPROVAL"):
        run(a)


def test_cores_option_rejects_unavailable_cores(tmp_path):
    with pytest.raises(SystemExit):
        go(tmp_path, "--cores", "9990-9991")


def test_file_slots_bound_concurrency_and_reap_dead_tickets(tmp_path):
    slots = FileSlots(tmp_path, 2, "lim")
    cur, peak, lock = [0], [0], threading.Lock()

    def work():
        with slots.acquire():
            with lock:
                cur[0] += 1
                peak[0] = max(peak[0], cur[0])
            time.sleep(0.05)
            with lock:
                cur[0] -= 1

    th = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert peak[0] == 2
    (slots.tickets / "000000999999").write_text("999999999")  # a dead waiter's stale ticket must not block others
    with slots.acquire(timeout=5):
        pass
