#!/usr/bin/env python3
"""Mailbox-level concurrency bench: throughput, latency, lock waits, invariants.

Run with ``PYTHONPATH=<tree>/src`` so ``mansio_v1`` comes from the tree under
test. Each agent is a separate process with its own ``Mailbox`` connection to
one SQLite WAL file (synchronous=FULL). No network or model calls.

Workload per agent: ``cycles`` x (enqueue -> claim -> ack). ``independent``:
agent i uses recipient ``r{i}``. ``hot``: every agent uses recipient ``hot``.
Optional: ``readers`` polling processes, ``slow`` agents that hold each claim
``slow_ms`` before ack, ``crash`` agents that claim once and exit without
acking (short lease; survivors must recover and finish).
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
import resource
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

import mansio_v1.mailbox as mb

LEASE_MS = 500
CRASH_LEASE_MS = 150


class CountingMailbox(mb.Mailbox):
    """Counts SQLITE_BUSY retries in the BEGIN IMMEDIATE loop (same on any tree)."""

    busy_retries = 0
    busy_wait_s = 0.0

    def _begin_immediate(self, conn):  # type: ignore[no-untyped-def]
        t_start = time.monotonic()
        try:
            return super()._begin_immediate(conn)
        finally:
            waited = time.monotonic() - t_start
            if waited > 0.0003:  # a retry happened (uncontended BEGIN is ~20us)
                self.busy_retries += 1
                self.busy_wait_s += waited
            pass


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def agent(idx, path, cfg, barrier, out_q, total_acked):
    role = cfg["roles"][idx]
    body = "x" * cfg["bytes"]
    box = CountingMailbox(path, max_attempts=cfg["max_attempts"])
    recipient = "hot" if cfg["shape"] == "hot" else f"r{idx}"
    lat = {"enqueue": [], "claim": [], "ack": [], "read": []}
    done_ids = []
    fences = []
    errors = []
    barrier.wait()
    t0 = time.monotonic()
    if role == "reader":
        while time.monotonic() - t0 < cfg["reader_s"]:
            s = time.perf_counter()
            box.peek_pending(recipient="hot" if cfg["shape"] == "hot" else "r0", limit=32) if hasattr(box, "peek_pending") else box.list_messages(recipient="r0", status="pending")
            lat["read"].append(time.perf_counter() - s)
            s = time.perf_counter()
            box.get("nonexistent")
            lat["read"].append(time.perf_counter() - s)
            time.sleep(0.002)
    elif role == "crash":
        mid = f"c{idx}"
        box.enqueue("hot" if cfg["shape"] == "hot" else recipient, body, sender=f"a{idx}", message_id=mid)
        box.claim("hot" if cfg["shape"] == "hot" else recipient, f"a{idx}", lease_ms=CRASH_LEASE_MS)
        os._exit(0)  # no close, no ack: lease must expire
    else:
        n_done = 0
        mine = []
        guard = time.monotonic() + cfg["timeout_s"]
        for c in range(cfg["cycles"]):
            mid = f"a{idx}-{c}"
            s = time.perf_counter()
            box.enqueue(recipient, body, sender=f"a{idx}", message_id=mid)
            lat["enqueue"].append(time.perf_counter() - s)
            mine.append(mid)
        # drain: claim+ack until my own messages (or, hot, anything) are done
        target = cfg["target"]
        while time.monotonic() < guard and (
            total_acked.value < target if cfg["shape"] == "hot" else n_done < cfg["cycles"]
        ):
            s = time.perf_counter()
            cl = box.claim(recipient, f"a{idx}", lease_ms=cfg.get("lease_ms", LEASE_MS))
            lat["claim"].append(time.perf_counter() - s)
            if cl is None:
                time.sleep(0.002)
                continue
            if role == "slow":
                time.sleep(cfg["slow_ms"] / 1000)
            s = time.perf_counter()
            try:
                box.ack(cl, result="ok")
            except mb.MailboxError as exc:  # stale after slow hold: someone re-claimed
                errors.append(type(exc).__name__)
                continue
            lat["ack"].append(time.perf_counter() - s)
            with total_acked.get_lock():
                total_acked.value += 1
            done_ids.append(cl.message_id)
            fences.append((cl.message_id, cl.fence))
            n_done += 1
    dur = time.monotonic() - t0
    out_q.put((idx, role, lat, done_ids, fences, errors, dur, box.busy_retries, box.busy_wait_s,
               resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    box.close()


def run(cfg):
    ctx = mp.get_context("fork")
    d = tempfile.mkdtemp(prefix="mbx-bench-", dir=cfg["workdir"])
    path = str(Path(d) / "mbx.db")
    mb.Mailbox(path).close()
    n = cfg["agents"]
    roles = ["worker"] * n
    for i in range(min(cfg["slow"], n)):
        roles[i] = "slow"
    for i in range(cfg["crash"]):
        roles[n - 1 - i] = "crash"
    roles += ["reader"] * cfg["readers"]
    target = sum(cfg["cycles"] for r in roles if r in ("worker", "slow")) + cfg["crash"]
    cfg = dict(cfg, roles=roles, target=target)
    total_acked = ctx.Value("i", 0)
    barrier = ctx.Barrier(len(roles) + 1)
    q = ctx.Queue()
    procs = [ctx.Process(target=agent, args=(i, path, cfg, barrier, q, total_acked)) for i in range(len(roles))]
    for p in procs:
        p.start()
    barrier.wait()
    t0 = time.monotonic()
    results = []
    for _ in range(len(roles) - cfg["crash"]):
        results.append(q.get(timeout=cfg["timeout_s"] + 60))
    wall = time.monotonic() - t0
    for p in procs:
        p.join(5)
    # invariants from the DB (source of truth)
    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT id,status,attempt,fence,revision,claim_owner FROM mailbox_messages").fetchall()
    expected = sum(cfg["cycles"] for r in roles if r in ("worker", "slow")) + cfg["crash"]
    by_status = {}
    for r in rows:
        by_status[r[1]] = by_status.get(r[1], 0) + 1
    claimed_ids = [i for r in results for i in r[3]]
    inv = {
        "messages": len(rows),
        "expected": expected,
        "all_acked": by_status.get("acked", 0) == expected,
        "status": by_status,
        "double_ack_observed": len(claimed_ids) != len(set(claimed_ids)),
        "attempt_gt_max": sum(1 for r in rows if r[2] > cfg["max_attempts"]),
        "fence_lt_attempt": sum(1 for r in rows if r[3] < r[2]),
        "acked_with_owner_cleared": sum(1 for r in rows if r[1] == "acked" and r[5] is None),
    }
    inv["ok"] = inv["all_acked"] and not inv["double_ack_observed"] and inv["attempt_gt_max"] == 0 \
        and inv["fence_lt_attempt"] == 0
    acked = by_status.get("acked", 0)
    lat = {k: [] for k in ("enqueue", "claim", "ack", "read")}
    per_agent_done = []
    for r in results:
        for k in lat:
            lat[k].extend(r[2][k])
        if r[1] in ("worker", "slow"):
            per_agent_done.append(len(r[3]))
    work_durs = [r[6] for r in results if r[1] in ("worker", "slow")]
    wall_work = max(work_durs) if work_durs else wall
    out = {
        "cfg": {k: v for k, v in cfg.items() if k != "roles"},
        "throughput_msgs_per_s": acked / wall_work if wall_work else 0,
        "acked": acked,
        "wall_s": wall_work,
        "ms": {k: {"n": len(v), "p50": (pct(v, .5) or 0) * 1e3, "p95": (pct(v, .95) or 0) * 1e3,
                   "p99": (pct(v, .99) or 0) * 1e3, "max": (max(v) if v else 0) * 1e3}
               for k, v in lat.items()},
        "busy_retries": sum(r[7] for r in results),
        "busy_wait_s": sum(r[8] for r in results),
        "cpu_s": (lambda u: u.ru_utime+u.ru_stime)(resource.getrusage(resource.RUSAGE_CHILDREN)),
        "rss_mb_sum": sum(r[9] for r in results) / 1024,
        "starvation_min_over_max": (min(per_agent_done) / max(per_agent_done)) if per_agent_done and max(per_agent_done) else None,
        "stale_acks": sum(len(r[5]) for r in results),
        "invariants": inv,
    }
    import shutil
    shutil.rmtree(d, ignore_errors=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--agents", type=int, nargs="+", default=[1, 4, 16, 32])
    ap.add_argument("--shapes", nargs="+", default=["independent", "hot"])
    ap.add_argument("--bytes", type=int, nargs="+", default=[256, 65536])
    ap.add_argument("--lease-ms", type=int, default=LEASE_MS)
    ap.add_argument("--cycles", type=int, default=40)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--extras", action="store_true", help="add read/write, slow, crash cells")
    ap.add_argument("--workdir", default="/var/tmp/pding-mbx-bench")
    a = ap.parse_args()
    os.makedirs(a.workdir, exist_ok=True)
    base = dict(lease_ms=a.lease_ms, cycles=a.cycles, max_attempts=3, timeout_s=120, workdir=a.workdir, slow_ms=0,
                slow=0, crash=0, readers=0, reader_s=3.0)
    cells = []
    for n in a.agents:
        for shape in a.shapes:
            for b in a.bytes:
                cells.append(dict(base, agents=n, shape=shape, bytes=b, kind="matrix"))
    if a.extras:
        for n in (4, 16):
            cells.append(dict(base, agents=n, shape="hot", bytes=256, readers=4, kind="read+write"))
            cells.append(dict(base, agents=n, shape="independent", bytes=256, readers=4, kind="read+write"))
            cells.append(dict(base, agents=n, shape="hot", bytes=256, slow=max(1, n // 4), slow_ms=300, kind="slow"))
            cells.append(dict(base, agents=n, shape="hot", bytes=256, crash=max(1, n // 4), kind="crash"))
    meta = {"label": a.label, "mansio_v1": mb.__file__, "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version, "cpus": os.cpu_count(), "host": platform.node(),
            "loadavg": os.getloadavg(), "ts": time.time()}
    res = []
    for cell in cells:
        for rep in range(a.reps):
            r = run(cell)
            r["rep"] = rep
            res.append(r)
            c = r["cfg"]
            print(f"{c['kind']:10s} n={c['agents']:2d} {c['shape']:11s} {c['bytes']:6d}B rep{rep} "
                  f"{r['throughput_msgs_per_s']:8.1f}/s claim p50/p99={r['ms']['claim']['p50']:.1f}/{r['ms']['claim']['p99']:.1f}ms "
                  f"ack p99={r['ms']['ack']['p99']:.1f} busy={r['busy_retries']} rss={r['rss_mb_sum']:.0f}MB "
                  f"inv={'OK' if r['invariants']['ok'] else 'FAIL'}", flush=True)
    Path(a.out).write_text(json.dumps({"meta": meta, "results": res}, indent=1))


if __name__ == "__main__":
    main()
