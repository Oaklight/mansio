"""Run one Stage C0b arm. Live mode needs owner approval (env MANSIO_C0B_OWNER_APPROVAL=1) and host lambda10;
--dry uses the offline transport and spends nothing. Children are always reaped in `finally`."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.stage_c import workload as W
from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_c.run_c0 import ROUTES, check

REPO = Path(__file__).resolve().parents[3]
LUNA, HAIKU, FL = ROUTES["luna"], ROUTES["haiku"], ROUTES["flashlite"]
ARMS = {"S": [LUNA], "P4": [LUNA] * 4, "H4": [LUNA, LUNA, HAIKU, FL], "H4x": [LUNA, LUNA, HAIKU, FL]}


def reap(procs: dict) -> int:
    """Terminate then kill every child; returns how many needed SIGKILL."""
    for p in procs.values():
        if p.poll() is None:
            p.terminate()
    killed = 0
    t_end = time.time() + 5
    for p in procs.values():
        try:
            p.wait(timeout=max(0.1, t_end - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            killed += 1
    return killed


def read_logs(d: Path) -> list[dict]:
    ev = []
    for f in d.glob("agent*.jsonl"):
        for line in f.read_text().splitlines():
            try:
                ev.append(json.loads(line))
            except ValueError:
                pass  # torn last line of a killed agent
    return sorted(ev, key=lambda e: e["t"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True, choices=ARMS)
    ap.add_argument("--out", required=True)
    ap.add_argument("--price-file", required=True)
    ap.add_argument("--estimated-rates", action="store_true")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--cap", type=float, default=1.0)
    ap.add_argument("--max-in-tokens", type=int, default=25000)
    ap.add_argument("--max-out-tokens", type=int, default=56000)
    ap.add_argument("--ledger", default="", help="ledger shared by ALL arms of the experiment (cumulative caps)")
    ap.add_argument("--preload-usd", type=float, default=0.0, help="USD already spent (e.g. C0), counted in the cap")
    ap.add_argument("--lease-ms", type=int, default=25000)
    ap.add_argument("--wall-cap", type=float, default=600.0)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--dry-latency", type=float, default=0.2)
    ap.add_argument("--dry-empty200", type=int, default=0, help="dry only: first N calls return 200 without usage")
    ap.add_argument("--dry-fail", default="", help="task:ncalls,... first calls that fail with HTTP 500 (dry only)")
    a = ap.parse_args()
    host = socket.gethostname()
    if not a.dry:
        if host != "lambda10":
            raise SystemExit(f"live Stage C runs only on lambda10 (host={host})")
        if os.environ.get("MANSIO_C0B_OWNER_APPROVAL") != "1":
            raise SystemExit("live C0b needs explicit owner approval (MANSIO_C0B_OWNER_APPROVAL=1)")
    models = ARMS[a.arm]
    n = len(models)
    out = Path(a.out)
    wd = out / a.arm
    out.mkdir(parents=True, exist_ok=True)
    if (out / f"{a.arm}.json").exists():
        sys.exit("result exists; not rerunning")
    import shutil

    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, mode=0o700)
    prices = load_prices(a.price_file, sorted(set(models)), require_verified=not a.estimated_rates)
    ledger = a.ledger or str(out / "ledger-c0b.jsonl")
    gov = Governor(ledger, a.cap, prices, max_in_tokens=a.max_in_tokens, max_out_tokens=a.max_out_tokens)
    if a.preload_usd and not any(r["k"] == "preload" for r in gov._rows()):  # once per shared ledger
        gov.preload(models[0], 0, 0, a.preload_usd, "spend already counted from earlier stage")
    ledger_before = gov.summary()
    tasks = W.build(20261222, a.jobs)
    db = wd / "q.db"
    q = MailboxQueue(db, lease_ms=a.lease_ms)
    for t in tasks:
        q.add(Task(t["id"], f"p{t['job'] % 3}", t["id"], payload={"stage": t["stage"]}, requires=t["deps"]))
    fail = {k: int(v) for k, v in (x.split(":") for x in a.dry_fail.split(",") if x)}
    t0 = time.time()
    env = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}:{REPO}", PYTHONDONTWRITEBYTECODE="1")
    procs: dict[str, subprocess.Popen] = {}
    faults: list[dict] = []
    reason = "wall_cap"
    sigkilled = 0
    ro = None
    try:
        for i in range(n):
            cfg = {"seed": 20261222, "jobs": a.jobs, "db": str(db), "lease_ms": a.lease_ms, "agent": f"a{i}",
                   "model": models[i], "poll_s": 0.3, "backoff_s": 1.0 if a.dry else 5.0, "log": str(wd / f"agent{i}.jsonl"),
                   "deadline": t0 + a.wall_cap, "price_file": a.price_file, "estimated_rates": a.estimated_rates,
                   "ledger": ledger, "cap_usd": a.cap, "max_in_tokens": a.max_in_tokens,
                   "max_out_tokens": a.max_out_tokens, "wd": str(wd)}
            if a.dry:
                cfg["dry"] = {"latency": a.dry_latency, "fail_first_calls": fail, "empty200_calls": a.dry_empty200}
            (wd / f"agent{i}.cfg.json").write_text(json.dumps(cfg))
            procs[f"a{i}"] = subprocess.Popen(
                [sys.executable, "-m", "research.v1_scale.stage_c.agent_c", str(wd / f"agent{i}.cfg.json")],
                cwd=REPO, env=env, stdout=open(wd / f"agent{i}.out", "w"), stderr=subprocess.STDOUT)
        ro = sqlite3.connect(db, isolation_level=None, timeout=5)
        killed = False
        series = []
        while time.time() - t0 < a.wall_cap:
            try:
                c = dict(ro.execute("SELECT status, count(*) FROM mailbox_messages GROUP BY status").fetchall())
            except sqlite3.OperationalError:
                time.sleep(0.5)
                continue
            series.append([round(time.time() - t0, 1), c.get("pending", 0), c.get("claimed", 0),
                           c.get("acked", 0), c.get("dead", 0)])
            if c.get("acked", 0) + c.get("dead", 0) >= len(tasks):
                reason = "all_done"
                break
            if all(p.poll() is not None for p in procs.values()):
                reason = "agents_exited"  # budget cap, 429, or crash
                break
            if a.arm == "H4x" and not killed:
                try:
                    held = {r[0]: r[1] for r in ro.execute(
                        "SELECT claim_owner, id FROM mailbox_messages WHERE status='claimed'")}
                except sqlite3.OperationalError:
                    held = {}
                if "a2" in held:  # the haiku agent holds a task: kill it mid-task
                    procs["a2"].send_signal(signal.SIGKILL)
                    faults.append({"t": time.time() - t0, "killed": "a2", "model": models[2], "task": held["a2"]})
                    killed = True
            time.sleep(0.5)
    finally:
        sigkilled = reap(procs)
    left = sum(1 for p in procs.values() if p.poll() is None)
    wall = time.time() - t0
    ev = read_logs(wd)
    rows = {r[0]: r for r in ro.execute("SELECT id, status, result, attempt FROM mailbox_messages")} if ro else {}
    tmap = {t["id"]: t for t in tasks}
    ver, empty_acks = {}, 0
    for tid, r in rows.items():
        if r[1] == "acked" and not r[2]:
            empty_acks += 1
        ver[tid] = bool(r[1] == "acked" and r[2] and check(tmap[tid], r[2], W.hidden_inputs(tmap[tid]))[0])
    calls = [e for e in ev if e["ev"] == "call"]
    claims: dict[str, list] = {}
    for e in ev:
        if e["ev"] == "claim":
            claims.setdefault(e["task"], []).append(e)
    handoffs = [{"task": k, "first": v[0]["agent"], "first_model": v[0]["model"], "resumer": v[-1]["agent"],
                 "resumer_model": v[-1]["model"], "delay_s": round(v[-1]["t"] - v[0]["t"], 2)}
                for k, v in claims.items() if len(v) > 1]
    pts = sorted([(e["t0"], 1) for e in calls] + [(e["t1"], -1) for e in calls])
    cur = best = 0
    area = 0.0
    last = pts[0][0] if pts else 0.0
    for tt, d in pts:
        area += cur * (tt - last)
        last = tt
        cur += d
        best = max(best, cur)
    span = (pts[-1][0] - pts[0][0]) if pts else 1.0
    res = {
        "arm": a.arm, "dry": a.dry, "host": host, "end_reason": reason, "wall_s": round(wall, 2),
        "agents_launched": n, "models": models, "lease_ms": a.lease_ms, "tasks": len(tasks),
        "acked": sum(1 for r in rows.values() if r[1] == "acked"), "dead": sum(1 for r in rows.values() if r[1] == "dead"),
        "verified": sum(ver.values()), "empty_acks": empty_acks,
        "calls": len(calls), "non200": sum(1 for e in calls if e["status"] != 200),
        "releases": sum(1 for e in ev if e["ev"] == "release"), "repair_calls": sum(1 for e in calls if e["kind"] == "repair"),
        "inflight_max": best, "inflight_time_weighted_mean": round(area / max(span, 1e-9), 2),
        "faults": faults, "handoffs": handoffs, "stale_acks": sum(1 for e in ev if e["ev"] == "ack" and not e["ok"]),
        "children_left_running": left, "children_needing_sigkill": sigkilled,
        "ledger_before_arm": {k: ledger_before[k] for k in ("total_usd", "tokens_in_committed",
                                                           "tokens_out_reasoning_committed")},
        "ledger": gov.summary(), "series": series,
        "usd_basis": "estimate" if a.estimated_rates else "verified rates",
        "price_file_sha256": hashlib.sha256(Path(a.price_file).read_bytes()).hexdigest(),
        "provenance": {"git_head": subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True,
                                                  text=True).stdout.strip(),
                       "src_tree": subprocess.run(["git", "rev-parse", "HEAD:src/mansio_v1"], cwd=REPO,
                                                  capture_output=True, text=True).stdout.strip(),
                       "dirty": bool(subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True,
                                                    text=True).stdout.strip())},
        "per_task": {k: {"status": r[1], "verified": ver[k], "attempt": r[3]} for k, r in rows.items()},
    }
    (out / f"{a.arm}.json").write_text(json.dumps(res, indent=1))
    print(json.dumps({k: res[k] for k in ("arm", "end_reason", "wall_s", "acked", "verified", "empty_acks", "calls",
                                         "releases", "inflight_max", "children_left_running")}))


if __name__ == "__main__":
    main()
