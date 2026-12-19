#!/usr/bin/env python3
"""Measure empty-query throughput under production vs cached token validation.

This isolates the HTTP auth path from notification strategies: one agent's
token issues sequential and concurrent empty GET /v1/query requests against a
fresh database seeded with N tokens. It records request latency and server
CPU/RSS. Run with the same interpeter as the other harness scripts.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _bootstrap  # noqa: E402,F401
from common import seed_database, start_bench_server, stop_process  # noqa: E402
from mansio_client._vendor.httpclient import AsyncClient  # noqa: E402
from sim import summarize  # noqa: E402

CLK = os.sysconf("SC_CLK_TCK")


def _cpu(pid: int) -> float:
    raw = Path(f"/proc/{pid}/stat").read_text()
    tail = raw[raw.rfind(")") + 2 :].split()
    return (float(tail[11]) + float(tail[12])) / CLK


async def _measure(
    base_url: str, token: str, channel: str, *, seq: int, conc: int, total: int
) -> dict:
    http = AsyncClient(
        headers={"Content-Type": "application/json"},
        timeout=60.0,
        pool_size=max(64, conc + 10),
        max_total_connections=max(64, conc + 10),
    )
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{base_url}/v1/query?channel={urllib.parse.quote(channel)}&limit=10"

    async def once() -> float:
        t0 = time.perf_counter()
        resp = await http.get(url, headers=headers)
        resp.json()
        return time.perf_counter() - t0

    for _ in range(3):
        await once()
    seq_lat = []
    t0 = time.perf_counter()
    for _ in range(seq):
        seq_lat.append(await once())
    seq_wall = time.perf_counter() - t0
    sem = asyncio.Semaphore(conc)
    conc_lat: list[float] = []

    async def one() -> None:
        async with sem:
            conc_lat.append(await once())

    t0 = time.perf_counter()
    await asyncio.gather(*(one() for _ in range(total)))
    conc_wall = time.perf_counter() - t0
    await http.aclose()
    return {
        "sequential": {
            "count": len(seq_lat),
            "rps": round(len(seq_lat) / seq_wall, 1),
            "latency_ms": summarize([x * 1000 for x in seq_lat]),
        },
        "concurrent": {
            "concurrency": conc,
            "count": len(conc_lat),
            "rps": round(len(conc_lat) / conc_wall, 1),
            "latency_ms": summarize([x * 1000 for x in conc_lat]),
        },
    }


async def run_case(
    agents: int, profile: str, seq: int, conc: int, total: int, results_dir: Path
) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"mansio-nb-auth-{profile}-{agents}-"))
    try:
        seed = seed_database(str(work / "bench.db"), agents, str(work / "seed.json"))
        proc, base_url, _drainer, log_fh = start_bench_server(
            db_path=str(work / "bench.db"),
            auth_fastpath=(profile == "fast"),
            log_path=str(work / "server.log"),
        )
        try:
            agent = seed["agents"][0]
            server_cpu0 = _cpu(proc.pid)
            t0 = time.time()
            metrics = await _measure(
                base_url, agent["token"], agent["channel"], seq=seq, conc=conc, total=total
            )
            wall = time.time() - t0
            server_cpu = round(100.0 * (_cpu(proc.pid) - server_cpu0) / max(0.001, wall), 2)
        finally:
            stop_process(proc, log_fh)
        metrics.update(
            {
                "auth_profile": profile,
                "tokens": agents,
                "server_cpu_percent": server_cpu,
                "wall_s": round(wall, 3),
            }
        )
        return metrics
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", default="1,100,1000")
    parser.add_argument("--profiles", default="real,fast")
    parser.add_argument("--sequential", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--total", type=int, default=300)
    parser.add_argument("--results-dir", default=str(HERE / "results"))
    args = parser.parse_args()
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    cases = []
    for tokens in [int(x) for x in args.tokens.split(",")]:
        for profile in [x.strip() for x in args.profiles.split(",")]:
            case = asyncio.run(
                run_case(
                    tokens, profile, args.sequential, args.concurrency, args.total, results_dir
                )
            )
            cases.append(case)
            print(json.dumps(case), flush=True)
    out = {
        "status": "measured",
        "host": os.uname().nodename,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "config": {
            "sequential": args.sequential,
            "concurrency": args.concurrency,
            "total": args.total,
        },
        "cases": cases,
    }
    (results_dir / "auth_microbench.json").write_text(json.dumps(out, indent=2))
    print(f"wrote {results_dir / 'auth_microbench.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
