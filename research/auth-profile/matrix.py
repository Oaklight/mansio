#!/usr/bin/env python3
"""Phase B: HTTP auth matrix with ablation modes (diagnostic only).

Per cell (mode, tokens, concurrency, repeat): fresh server on a copy of a
seeded temp DB (on a non-tmpfs directory), N requests to an authenticated
``GET /v1/query``.  Every request is classified ok / http_error / timeout /
other_error / incomplete (cell wall cap).  A cell with zero ok requests is
FAILED and gets no latency percentiles.  A cell with some failures is PARTIAL.
Stops the whole run if available memory or server RSS crosses a limit.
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

CLK = os.sysconf("SC_CLK_TCK")
MIN_AVAIL_MIB = 4096
MAX_SERVER_RSS_MIB = 2048


def mem_avail_mib() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def proc_cpu(pid: int) -> float:
    raw = Path(f"/proc/{pid}/stat").read_text()
    tail = raw[raw.rfind(")") + 2 :].split()
    return (float(tail[11]) + float(tail[12])) / CLK


def proc_rss_mib(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(p / 100 * len(xs) + 0.5)) - 1))]


def start_server(db: str, mode: str, log: str):
    fh = open(log, "w")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "auth_server.py"), "--db", db, "--mode", mode],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        line = proc.stdout.readline()
        if line.startswith("LISTENING "):
            return proc, line.split(" ", 1)[1].strip(), fh
        if not line and proc.poll() is not None:
            break
    stop_process(proc, fh)
    raise RuntimeError("server did not start")


async def run_cell(
    base: str, token: str, channel: str, conc: int, total: int, req_timeout: float, wall_cap: float
) -> dict:
    http = AsyncClient(
        headers={"Content-Type": "application/json"},
        timeout=req_timeout,
        pool_size=conc + 10,
        max_total_connections=conc + 10,
    )
    url = f"{base}/v1/query?channel={urllib.parse.quote(channel)}&limit=10"
    headers = {"Authorization": f"Bearer {token}"}
    counts = {"ok": 0, "http_error": 0, "timeout": 0, "other_error": 0}
    codes: dict[str, int] = {}
    lat: list[float] = []
    sem = asyncio.Semaphore(conc)

    async def one() -> None:
        async with sem:
            t0 = time.perf_counter()
            try:
                r = await http.get(url, headers=headers)
                code = int(getattr(r, "status_code", 0))
                if 200 <= code < 300:
                    counts["ok"] += 1
                    lat.append((time.perf_counter() - t0) * 1000)
                else:
                    counts["http_error"] += 1
                    codes[str(code)] = codes.get(str(code), 0) + 1
            except Exception as exc:  # noqa: BLE001
                key = "timeout" if "Timeout" in type(exc).__name__ else "other_error"
                counts[key] += 1
                if key == "other_error":
                    codes[type(exc).__name__] = codes.get(type(exc).__name__, 0) + 1

    t0 = time.perf_counter()
    tasks = [asyncio.ensure_future(one()) for _ in range(total)]
    done, pending = await asyncio.wait(tasks, timeout=wall_cap)
    for p in pending:
        p.cancel()
    wall = time.perf_counter() - t0
    await http.aclose()
    return {
        "counts": counts,
        "incomplete": len(pending),
        "other": codes,
        "lat_ms": lat,
        "wall_s": wall,
    }


def classify(res: dict, total: int) -> str:
    ok = res["counts"]["ok"]
    if ok == 0:
        return "FAILED"
    return "OK" if ok == total else "PARTIAL"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modes", default="real")
    ap.add_argument("--tokens", default="1,100,1000,5000")
    ap.add_argument("--concurrency", default="1,32,100")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--req-timeout", type=float, default=15.0)
    ap.add_argument("--wall-cap", type=float, default=90.0)
    ap.add_argument("--workdir", default=str(Path.home() / ".cache" / "mansio-auth-profile"))
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.sched_setaffinity(0, {18, 19})
    os.nice(5)
    root = Path(args.workdir)
    root.mkdir(parents=True, exist_ok=True)
    cells: list[dict] = []
    aborted = None
    try:
        for n in [int(x) for x in args.tokens.split(",")]:
            seed_dir = Path(tempfile.mkdtemp(prefix=f"seed{n}-", dir=root))
            seed = seed_database(str(seed_dir / "db.sqlite"), n, str(seed_dir / "seed.json"))
            agent = seed["agents"][n // 2]
            for mode in args.modes.split(","):
                for conc in [int(x) for x in args.concurrency.split(",")]:
                    total = 60 if conc == 1 else 200
                    for rep in range(1, args.repeats + 1):
                        if mem_avail_mib() < MIN_AVAIL_MIB:
                            aborted = f"MemAvailable<{MIN_AVAIL_MIB}MiB before cell"
                            raise StopIteration
                        cdir = Path(tempfile.mkdtemp(prefix="cell-", dir=root))
                        shutil.copy(seed_dir / "db.sqlite", cdir / "db.sqlite")
                        proc, base, fh = start_server(
                            str(cdir / "db.sqlite"), mode, str(cdir / "s.log")
                        )
                        try:
                            load_before = Path("/proc/loadavg").read_text().split()[:3]
                            cpu0, t0 = proc_cpu(proc.pid), time.time()
                            res = asyncio.run(
                                run_cell(
                                    base,
                                    agent["token"],
                                    agent["channel"],
                                    conc,
                                    total,
                                    args.req_timeout,
                                    args.wall_cap,
                                )
                            )
                            wall = time.time() - t0
                            cpu = round(100 * (proc_cpu(proc.pid) - cpu0) / max(wall, 0.001), 1)
                            rss = round(proc_rss_mib(proc.pid), 1)
                            load_after = Path("/proc/loadavg").read_text().split()[:3]
                        finally:
                            stop_process(proc, fh)
                            shutil.rmtree(cdir, ignore_errors=True)
                        status = classify(res, total)
                        cell = {
                            "mode": mode,
                            "tokens": n,
                            "concurrency": conc,
                            "repeat": rep,
                            "requested": total,
                            **res["counts"],
                            "incomplete": res["incomplete"],
                            "other": res["other"],
                            "status": status,
                            "wall_s": round(res["wall_s"], 2),
                            "server_cpu_pct": cpu,
                            "server_rss_mib": rss,
                            "loadavg_before": load_before,
                            "loadavg_after": load_after,
                            "server_pid": proc.pid,
                        }
                        if status != "FAILED":
                            lat = res["lat_ms"]
                            cell["rps_ok"] = round(res["counts"]["ok"] / res["wall_s"], 1)
                            cell["lat_ms"] = {
                                "p50": round(statistics.median(lat), 2),
                                "p95": round(pct(lat, 95), 2),
                                "max": round(max(lat), 2),
                            }
                        cell.pop("lat_ms_raw", None)
                        cells.append(cell)
                        print(json.dumps(cell), flush=True)
                        if rss > MAX_SERVER_RSS_MIB:
                            aborted = f"server RSS {rss} MiB > {MAX_SERVER_RSS_MIB}"
                            raise StopIteration
            shutil.rmtree(seed_dir, ignore_errors=True)
    except StopIteration:
        print("ABORTED:", aborted, flush=True)
    finally:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps({"phase": "B", "aborted": aborted, "cells": cells}, indent=2)
        )
        shutil.rmtree(root, ignore_errors=True)
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
