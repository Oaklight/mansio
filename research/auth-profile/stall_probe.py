#!/usr/bin/env python3
"""Investigate the ~830 ms single-request stall on the write path (diagnostic only).

Per repeat: fresh copy of a seeded temp DB (non-tmpfs dir), fresh instrumented
server (``auth_server.py --trace``), then SEQUENTIAL authenticated GET /v1/query
requests, each timed with ``time.monotonic()`` (index, start, duration).  Every
sqlite3 call in the server is traced (see sqlite_trace.py).  For each request
slower than --slow-ms the script reports the server sqlite events that overlap
its time window.  Warm-up vs steady state is read from the request index and
from time since server start.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "notification-benchmark"))
import _bootstrap  # noqa: E402,F401
from common import seed_database, stop_process  # noqa: E402
from mansio_client._vendor.httpclient import AsyncClient  # noqa: E402


def start(db: str, mode: str, trace: str, env: dict):
    proc = subprocess.Popen(
        [
            sys.executable,
            str(HERE / "auth_server.py"),
            "--db",
            db,
            "--mode",
            mode,
            "--trace",
            trace,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    t_spawn = time.monotonic()
    deadline = time.time() + 30
    while time.time() < deadline:
        line = proc.stdout.readline()
        if line.startswith("LISTENING "):
            return proc, line.split(" ", 1)[1].strip(), t_spawn, time.monotonic()
        if not line and proc.poll() is not None:
            break
    stop_process(proc)
    raise RuntimeError("server did not start")


async def drive(base, token, channel, n, gap_s):
    http = AsyncClient(headers={"Content-Type": "application/json"}, timeout=15.0)
    url = f"{base}/v1/query?channel={urllib.parse.quote(channel)}&limit=10"
    hdr = {"Authorization": f"Bearer {token}"}
    out = []
    for i in range(n):
        t0 = time.monotonic()
        try:
            r = await http.get(url, headers=hdr)
            status = int(r.status_code)
        except Exception as exc:  # noqa: BLE001
            status = type(exc).__name__
        out.append(
            {"i": i, "t": t0, "dur_ms": round((time.monotonic() - t0) * 1000, 3), "status": status}
        )
        if gap_s:
            await asyncio.sleep(gap_s)
    await http.aclose()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="indexed")
    ap.add_argument("--tokens", type=int, default=1000)
    ap.add_argument("--repeats", type=int, default=10)
    ap.add_argument("--requests", type=int, default=150)
    ap.add_argument("--gap-ms", type=float, default=0.0)
    ap.add_argument("--slow-ms", type=float, default=100.0)
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE for the server process")
    ap.add_argument("--label", default="baseline")
    ap.add_argument(
        "--prep",
        choices=["none", "fsync", "warmwrite"],
        default="none",
        help="after copying the DB: none; fsync the copy; or do one write+commit+close in a separate connection",
    )
    ap.add_argument("--workdir", default=str(Path.home() / ".cache"))
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.sched_setaffinity(0, {18, 19})
    os.nice(5)
    env = dict(os.environ)
    env.update(dict(kv.split("=", 1) for kv in args.env))
    root = Path(tempfile.mkdtemp(prefix="stall-", dir=args.workdir))
    reps = []
    try:
        seed = seed_database(str(root / "seed.sqlite"), args.tokens, str(root / "seed.json"))
        agent = seed["agents"][args.tokens // 2]
        for rep in range(1, args.repeats + 1):
            cdir = Path(tempfile.mkdtemp(prefix="cell-", dir=root))
            shutil.copy(root / "seed.sqlite", cdir / "db.sqlite")
            prep_ms = None
            if args.prep != "none":
                t_p = time.monotonic()
                if args.prep == "fsync":
                    fd = os.open(cdir / "db.sqlite", os.O_RDONLY)
                    os.fsync(fd)
                    os.close(fd)
                else:
                    import sqlite3

                    pc = sqlite3.connect(cdir / "db.sqlite")
                    pc.execute("PRAGMA journal_mode=WAL")
                    pc.execute("UPDATE tokens SET last_used_at = 'prep' WHERE rowid = 1")
                    pc.commit()
                    pc.close()
                prep_ms = round((time.monotonic() - t_p) * 1000, 2)
            trace = str(cdir / "trace.jsonl")
            load0 = Path("/proc/loadavg").read_text().split()[:3]
            proc, base, t_spawn, t_ready = start(str(cdir / "db.sqlite"), args.mode, trace, env)
            try:
                reqs = asyncio.run(
                    drive(base, agent["token"], agent["channel"], args.requests, args.gap_ms / 1000)
                )
            finally:
                pid = proc.pid
                stop_process(proc)
            ev = [json.loads(x) for x in Path(trace).read_text().splitlines() if x.strip()]
            wal = [(p.name, p.stat().st_size) for p in cdir.iterdir() if "sqlite" in p.name]
            slow = [r for r in reqs if r["dur_ms"] >= args.slow_ms]
            slow_detail = []
            for r in slow:
                t0, t1 = r["t"], r["t"] + r["dur_ms"] / 1000
                over = [e for e in ev if e["t"] < t1 and e["t"] + e["dur_ms"] / 1000 > t0]
                top = sorted(over, key=lambda e: -e["dur_ms"])[:6]
                slow_detail.append(
                    {
                        "i": r["i"],
                        "dur_ms": r["dur_ms"],
                        "since_ready_s": round(r["t"] - t_ready, 3),
                        "since_spawn_s": round(r["t"] - t_spawn, 3),
                        "top_overlapping_events": [
                            {k: e[k] for k in ("op", "dur_ms", "sql", "conn", "thr")}
                            | {"offset_ms": round((e["t"] - t0) * 1000, 1)}
                            for e in top
                        ],
                    }
                )
            steady = [r["dur_ms"] for r in reqs[20:] if r["dur_ms"] < args.slow_ms]
            conns = sorted({e["conn"] for e in ev if e["op"] == "connect"})
            rep_out = {
                "repeat": rep,
                "prep": args.prep,
                "prep_ms": prep_ms,
                "server_pid": pid,
                "loadavg_before": load0,
                "requests": len(reqs),
                "ok": sum(r["status"] == 200 for r in reqs),
                "slow_count": len(slow),
                "first_request_ms": reqs[0]["dur_ms"],
                "p50_ms": round(statistics.median(r["dur_ms"] for r in reqs), 2),
                "steady_p50_ms_after_20": round(statistics.median(steady), 2) if steady else None,
                "connects": [
                    {
                        "dur_ms": e["dur_ms"],
                        "thr": e["thr"],
                        "since_ready_s": round(e["t"] - t_ready, 3),
                    }
                    for e in ev
                    if e["op"] == "connect"
                ],
                "n_connections": len(conns),
                "slowest_sqlite_events": sorted(ev, key=lambda e: -e["dur_ms"])[:5],
                "commit_ms": sorted(e["dur_ms"] for e in ev if e["op"] == "commit"),
                "db_files_bytes_after": wal,
                "slow_requests": slow_detail,
                "per_request_ms": [r["dur_ms"] for r in reqs],
            }
            reps.append(rep_out)
            print(
                json.dumps(
                    {
                        k: rep_out[k]
                        for k in (
                            "repeat",
                            "ok",
                            "slow_count",
                            "first_request_ms",
                            "p50_ms",
                            "n_connections",
                        )
                    }
                    | {"slow_idx": [s["i"] for s in slow_detail]}
                ),
                flush=True,
            )
            shutil.rmtree(cdir, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    Path(args.out).write_text(
        json.dumps(
            {
                "label": args.label,
                "mode": args.mode,
                "tokens": args.tokens,
                "env": args.env,
                "prep": args.prep,
                "workdir": args.workdir,
                "repeats": reps,
            },
            indent=1,
        )
    )
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
