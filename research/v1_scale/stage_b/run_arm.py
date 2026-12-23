"""Run one Stage B arm (see STAGE_B_PREREGISTRATION.md). Launch on lambda10 only."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.stage_b import pipeline as pl

REPO = Path(__file__).resolve().parents[3]
ROOT = Path("/var/tmp/pding/mansio-v1-scale/stage_b")
ARMS = {
    "serial_nano": ["nemochonk-nano"],
    "par8_nano": ["nemochonk-nano"] * 8,
    "par8_mixed": ["inkling-2-small"] * 2 + ["nemochonk-nano"] * 4 + ["nemochonk-flash"] * 2,
    "crash8_mixed": ["inkling-2-small"] * 2 + ["nemochonk-nano"] * 4 + ["nemochonk-flash"] * 2,
}
MAX_CALLS, MAX_TOKENS, WALL_CAP = 120, 400_000, 25 * 60
PROJECTS = ["p0", "p1", "p2"]


def read_logs(d: Path) -> list[dict]:
    ev = []
    for f in d.glob("agent*.jsonl"):
        for line in f.read_text().splitlines():
            try:
                ev.append(json.loads(line))
            except ValueError:
                pass
    return sorted(ev, key=lambda e: e["t"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True, choices=ARMS)
    ap.add_argument("--rep", type=int, default=1)
    ap.add_argument("--out", default=str(ROOT / "results"))
    a = ap.parse_args()
    from research.v1_scale.hostguard import require_lambda10

    require_lambda10("stage_b/run_arm.py")
    models = ARMS[a.arm]
    n = len(models)
    run = f"{a.arm}-r{a.rep}"
    wd = ROOT / run
    if (Path(a.out) / f"{run}.json").exists():
        sys.exit("result exists; not rerunning")
    import shutil

    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, mode=0o700)
    tasks, consts = pl.build(20261222, 12)
    db = wd / "q.db"
    q = MailboxQueue(db, lease_ms=90_000)
    for t in tasks:
        q.add(
            Task(t["id"], t["project"], t["id"], payload={"stage": t["stage"]}, requires=t["deps"])
        )
    memb = [[PROJECTS[i % 3], PROJECTS[(i + 1) % 3]] for i in range(n)]
    t0 = time.time()
    env = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}:{REPO}", PYTHONDONTWRITEBYTECODE="1")
    procs = {}
    for i in range(n):
        cfg = {
            "seed": 20261222,
            "jobs": 12,
            "db": str(db),
            "lease_ms": 90_000,
            "agent": f"a{i}",
            "model": models[i],
            "projects": memb[i] if n > 1 else PROJECTS,
            "poll_s": 0.5,
            "log": str(wd / f"agent{i}.jsonl"),
            "deadline": t0 + WALL_CAP,
        }
        (wd / f"agent{i}.cfg.json").write_text(json.dumps(cfg))
        procs[f"a{i}"] = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "research.v1_scale.stage_b.agent",
                str(wd / f"agent{i}.cfg.json"),
            ],
            cwd=REPO,
            env=env,
            stdout=open(wd / f"agent{i}.out", "w"),
            stderr=subprocess.STDOUT,
        )
    import sqlite3

    ro = sqlite3.connect(db, isolation_level=None)
    series, faults, killed = [], [], False
    reason = "wall_cap"
    while time.time() - t0 < WALL_CAP:
        c = dict(
            ro.execute("SELECT status, count(*) FROM mailbox_messages GROUP BY status").fetchall()
        )
        series.append(
            [
                round(time.time() - t0, 1),
                c.get("pending", 0),
                c.get("claimed", 0),
                c.get("acked", 0),
                c.get("dead", 0),
            ]
        )
        if c.get("acked", 0) + c.get("dead", 0) >= len(tasks):
            reason = "all_acked"
            break
        ev = read_logs(wd)
        calls = [e for e in ev if e["ev"] == "call"]
        tok = sum(sum(e["tokens"]) for e in calls)
        if any(e["status"] == 429 for e in calls):
            reason = "http_429"
            break
        if len(calls) > MAX_CALLS or tok > MAX_TOKENS:
            reason = "cap"
            break
        if a.arm == "crash8_mixed" and not killed and c.get("acked", 0) >= len(tasks) * 0.25:
            held = {
                r[0]: r[1]
                for r in ro.execute(
                    "SELECT claim_owner, id FROM mailbox_messages WHERE status='claimed'"
                )
            }
            nano = [f"a{i}" for i in range(n) if models[i] == "nemochonk-nano" and f"a{i}" in held]
            flash = [
                f"a{i}" for i in range(n) if models[i] == "nemochonk-flash" and f"a{i}" in held
            ]
            if nano and flash:
                for v in (nano[0], flash[0]):
                    procs[v].send_signal(signal.SIGKILL)
                    faults.append(
                        {
                            "t": time.time() - t0,
                            "killed": v,
                            "model": models[int(v[1:])],
                            "task": held[v],
                        }
                    )
                killed = True
        time.sleep(2)
    for p in procs.values():
        if p.poll() is None:
            p.terminate()
    for p in procs.values():
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
    wall = time.time() - t0
    ev = read_logs(wd)
    rows = {
        r[0]: r
        for r in ro.execute("SELECT id, status, result, attempt, acked_at_ms FROM mailbox_messages")
    }
    tmap = {t["id"]: t for t in tasks}
    ver, per_task = {}, {}
    for tid, r in rows.items():
        t = tmap[tid]
        ok, why = (
            pl.check(t, consts, r[2], pl.hidden_inputs(t))
            if r[1] == "acked" and r[2]
            else (False, "not acked/empty")
        )
        ver[tid] = ok
        per_task[tid] = {
            "status": r[1],
            "verified": ok,
            "attempt": r[3],
            "why": why[:100] if not ok else "",
        }
    cond = sum(1 for t in tasks if ver.get(t["id"]) and all(ver.get(d) for d in t["deps"]))
    calls = [e for e in ev if e["ev"] == "call"]
    pts = sorted([(e["t0"], 1) for e in calls] + [(e["t1"], -1) for e in calls])
    cur = best = 0
    area = 0.0
    last = pts[0][0] if pts else 0
    for tt, d in pts:
        area += cur * (tt - last)
        last = tt
        cur += d
        best = max(best, cur)
    span = (pts[-1][0] - pts[0][0]) if pts else 1
    claims = [e for e in ev if e["ev"] == "claim"]
    per_model = {}
    for e in calls:
        m = per_model.setdefault(
            e["model"], {"calls": 0, "prompt": 0, "completion": 0, "non200": 0}
        )
        m["calls"] += 1
        m["prompt"] += e["tokens"][0]
        m["completion"] += e["tokens"][1]
        m["non200"] += e["status"] != 200
    claim_t = {}
    for e in claims:
        claim_t.setdefault(e["task"], []).append(e)
    reclaims = []
    for tid, cs in claim_t.items():
        if len(cs) > 1:
            reclaims.append(
                {
                    "task": tid,
                    "first_agent": cs[0]["agent"],
                    "first_model": cs[0]["model"],
                    "resumer": cs[-1]["agent"],
                    "resumer_model": cs[-1]["model"],
                    "delay_s": cs[-1]["t"] - cs[0]["t"],
                }
            )
    dur = {}
    for tid in rows:
        a_ev = [e for e in ev if e["ev"] == "ack" and e["task"] == tid and e["ok"]]
        c_ev = claim_t.get(tid)
        if a_ev and c_ev:
            dur[tid] = a_ev[0]["t"] - c_ev[-1]["t"]
    cp = 0.0
    for j in range(12):
        cp = max(cp, sum(dur.get(f"j{j}-s{s}", 0) for s in range(4)))
    last_ack = max((e["t"] for e in ev if e["ev"] == "ack" and e["ok"]), default=t0)
    res = {
        "arm": a.arm,
        "rep": a.rep,
        "agents_launched": n,
        "models": models,
        "end_reason": reason,
        "wall_s": wall,
        "wall_to_last_ack_s": last_ack - t0,
        "tasks": len(tasks),
        "acked": sum(1 for r in rows.values() if r[1] == "acked"),
        "dead": sum(1 for r in rows.values() if r[1] == "dead"),
        "verified_e2e": sum(ver.values()),
        "verified_given_upstream": cond,
        "calls": len(calls),
        "repair_calls": sum(1 for e in calls if e["kind"] == "repair"),
        "retries": sum(1 for e in calls if e["attempt"] > 0),
        "non200": sum(1 for e in calls if e["status"] != 200),
        "http_429": sum(1 for e in calls if e["status"] == 429),
        "per_model": per_model,
        "tokens_total": sum(sum(e["tokens"]) for e in calls),
        "inflight_max": best,
        "inflight_time_weighted_mean": area / max(span, 1e-9),
        "claimed_max": max((s[2] for s in series), default=0),
        "extra_claim_events": len(claims) - len({e["task"] for e in claims}),
        "critical_path_s_observed": cp,
        "s3_duration_share": sum(v for k, v in dur.items() if k.endswith("s3"))
        / max(1e-9, sum(dur.values())),
        "faults": faults,
        "reclaims": reclaims,
        "stale_acks": sum(1 for e in ev if e["ev"] == "ack" and not e["ok"]),
        "per_task": per_task,
        "series": series,
        "provenance": {
            "git_head": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True
            ).stdout.strip(),
            "host": os.uname().nodename,
            "python": sys.version.split()[0],
        },
    }
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / f"{run}.json").write_text(json.dumps(res, indent=1))
    print(
        run,
        reason,
        "wall",
        round(wall),
        "acked",
        res["acked"],
        "ver",
        res["verified_e2e"],
        "calls",
        res["calls"],
        "inflight_max",
        best,
        "tokens",
        res["tokens_total"],
        "non200",
        res["non200"],
    )
    shutil.rmtree(wd, ignore_errors=True) if False else None


if __name__ == "__main__":
    main()
