#!/usr/bin/env python3
"""Bounded component profile of the v0 notification auth bottleneck.

Separates, with small fixed request counts:

1. Direct TokenStore components (hash, has_tokens, full-scan lookup, indexed
   lookup, last_used_at write commit, full validate_detailed) and SQLite VM
   step counts for lookups;
2. HTTP layers on one server process: /health (transport/server), empty
   GET /v1/query with ``none`` (server + route + query DB), ``fast``
   (benchmark-only in-memory auth cache), and ``real`` (production auth).

The v0 checkout is imported read-only. All databases are temporary and
deleted at exit. No production code is modified.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from bootstrap import add_v0_paths  # noqa: E402
import reference_fix as rf  # noqa: E402

CLK = os.sysconf("SC_CLK_TCK")
SERVER_SCRIPT = HERE / "server.py"


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((pct / 100.0) * len(ordered) + 0.999999))
    return ordered[min(rank, len(ordered)) - 1]


def summarize_ms(values_s: list[float]) -> dict:
    ms = [x * 1000.0 for x in values_s]
    if not ms:
        return {"count": 0}
    return {
        "count": len(ms),
        "min": round(min(ms), 4),
        "p50": round(percentile(ms, 50), 4),
        "p95": round(percentile(ms, 95), 4),
        "max": round(max(ms), 4),
    }


def _cpu(pid: int) -> float:
    raw = Path(f"/proc/{pid}/stat").read_text()
    tail = raw[raw.rfind(")") + 2 :].split()
    return (float(tail[11]) + float(tail[12])) / CLK


def _time_calls(fn, iterations: int) -> dict:
    for _ in range(2):
        fn()
    lat = []
    t0 = time.perf_counter()
    for _ in range(iterations):
        s = time.perf_counter()
        fn()
        lat.append(time.perf_counter() - s)
    wall = time.perf_counter() - t0
    out = summarize_ms(lat)
    out["calls_per_s"] = round(iterations / wall, 1) if wall > 0 else None
    return out


def _vm_steps(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    count = 0

    def handler() -> int:
        nonlocal count
        count += 1
        return 0

    conn.set_progress_handler(handler, 1)
    try:
        conn.execute(sql, params).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return count


def _seed_v0(db_path: str, agents: int, v0_root: Path) -> dict:
    add_v0_paths(v0_root)
    from mansio.backends import SQLiteBackend
    from mansio.bus import Bus
    from mansio.token_store import TokenStore

    backend = SQLiteBackend(db_path)
    bus = Bus(backend=backend)
    store = TokenStore(db_path)
    store.register_prefix("mbx", label="auth diagnosis mailbox prefix")
    host = store.create_token(None, label="diagnosis-host")
    tokens = []
    for i in range(agents):
        user = f"agent-{i:04d}"
        channel = f"mbx:{i:04d}"
        token = store.create_token(user, label="diagnosis-agent")
        bus.create_channel(channel, owner="diagnosis-host", visibility="public", stream_type="queue")
        tokens.append(
            {
                "index": i,
                "user": user,
                "token_id": token["id"],
                "token": token["token"],
                "token_hash": hashlib.sha256(token["token"].encode()).hexdigest(),
                "channel": channel,
            }
        )
    backend.close()
    return {"host_token": host["token"], "agents": tokens}


def direct_profile(agents: int, v0_root: Path, probe_db: str) -> dict:
    """Component timings and VM steps against a fresh v0-seeded database."""
    add_v0_paths(v0_root)
    from mansio.token_store import TokenStore

    seed = _seed_v0(probe_db, agents, v0_root)
    agent = seed["agents"][0]
    token = agent["token"]
    token_hash = agent["token_hash"]
    store = TokenStore(probe_db)
    probe = sqlite3.connect(probe_db, timeout=10)
    probe.execute("PRAGMA busy_timeout=5000")
    readonly = sqlite3.connect(f"file:{probe_db}?mode=ro", uri=True, timeout=10)
    readonly.execute("PRAGMA busy_timeout=5000")

    def full_scan_equal():
        rows = probe.execute(rf.FULL_SCAN_SQL).fetchall()
        for row in rows:
            if rf.secrets.compare_digest(token_hash, row[1]):
                return row
        return None

    def v0_validate_read_only():
        # Production SELECT scan + per-row compare, without the UPDATE commit.
        return full_scan_equal()

    writes = min(10, 10)

    metrics = {
        "hash_sha256": _time_calls(lambda: hashlib.sha256(token.encode()).hexdigest(), 50),
        "has_tokens_v0_count": _time_calls(store.has_tokens, 30),
        "has_tokens_exists": _time_calls(lambda: rf.has_tokens(readonly), 30),
        "lookup_full_scan_compare": _time_calls(v0_validate_read_only, 20),
        "lookup_indexed_by_hash": _time_calls(
            lambda: rf.lookup_token(readonly, token), 30
        ),
        "update_last_used_commit": _time_calls(
            lambda: (probe.execute(rf.UPDATE_LAST_USED_SQL, ("2026-01-01T00:00:00+00:00", agent["token_id"])), probe.commit()),
            writes,
        ),
        "validate_detailed_v0_total": _time_calls(lambda: store.validate_detailed(token), writes),
    }
    steps = {
        "full_scan_select": _vm_steps(probe, rf.FULL_SCAN_SQL),
        "indexed_lookup_select": _vm_steps(probe, rf.LOOKUP_BY_HASH_SQL, (token_hash,)),
        "has_tokens_count": _vm_steps(probe, rf.HAS_TOKENS_COUNT_SQL),
        "has_tokens_exists": _vm_steps(probe, rf.HAS_TOKENS_EXISTS_SQL),
    }
    plan = [
        list(row)
        for row in readonly.execute(
            "EXPLAIN QUERY PLAN " + rf.LOOKUP_BY_HASH_SQL, (token_hash,)
        ).fetchall()
    ]
    probe.close()
    readonly.close()
    return {
        "tokens": agents,
        "token": {"user": agent["user"], "channel": agent["channel"]},
        "metrics": metrics,
        "vm_steps": steps,
        "indexed_lookup_query_plan": plan,
    }


def _start_server(
    v0_root: Path, db_path: str, auth_profile: str, log_path: str
) -> tuple[subprocess.Popen, str, threading.Thread, object]:
    log_fh = open(log_path, "w", encoding="utf-8")  # noqa: SIM115
    argv = [
        sys.executable,
        str(SERVER_SCRIPT),
        "--v0-root",
        str(v0_root),
        "--db",
        str(db_path),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--auth-profile",
        auth_profile,
    ]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    base_url = ""
    deadline = time.time() + 30.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(f"server exited early (log: {log_path})")
            continue
        if line.startswith("LISTENING "):
            base_url = line.split(" ", 1)[1].strip()
            break
    if not base_url:
        _stop_server(proc, log_fh)
        raise RuntimeError("server did not print LISTENING")

    def _drain() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                log_fh.write(line)
                log_fh.flush()
        except Exception:
            pass

    drainer = threading.Thread(target=_drain, daemon=True)
    drainer.start()
    return proc, base_url, drainer, log_fh


def _stop_server(proc: subprocess.Popen, log_fh: object | None = None) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(timeout=4)
    if log_fh is not None:
        with contextlib.suppress(Exception):
            log_fh.close()  # type: ignore[attr-defined]


async def _measure_http(
    base_url: str,
    *,
    path: str,
    token: str | None,
    seq: int,
    concurrency: int,
    total: int,
    timeout: float,
    v0_root: Path,
) -> dict:
    add_v0_paths(v0_root)
    from mansio_client._vendor.httpclient import AsyncClient

    http = AsyncClient(
        headers={"Content-Type": "application/json"},
        timeout=timeout,
        pool_size=max(32, concurrency + 8),
        max_total_connections=max(32, concurrency + 8),
    )
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    url = base_url + path

    async def once() -> float:
        t0 = time.perf_counter()
        resp = await http.get(url, headers=headers)
        resp.json()
        return time.perf_counter() - t0

    try:
        for _ in range(2):
            await once()
        seq_lat = []
        t0 = time.perf_counter()
        for _ in range(seq):
            seq_lat.append(await once())
        seq_wall = time.perf_counter() - t0
        sem = asyncio.Semaphore(concurrency)
        conc_lat: list[float] = []

        async def one() -> None:
            async with sem:
                conc_lat.append(await once())

        t0 = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(total)))
        conc_wall = time.perf_counter() - t0
    finally:
        await http.aclose()
    return {
        "sequential": {
            "count": len(seq_lat),
            "rps": round(len(seq_lat) / seq_wall, 1),
            "latency_ms": summarize_ms(seq_lat),
        },
        "concurrent": {
            "concurrency": concurrency,
            "count": len(conc_lat),
            "rps": round(len(conc_lat) / conc_wall, 1),
            "wall_s": round(conc_wall, 4),
            "latency_ms": summarize_ms(conc_lat),
        },
    }


def http_profile(
    agents: int,
    profile: str,
    v0_root: Path,
    work: Path,
    *,
    seq: int,
    concurrency: int,
    total: int,
    timeout: float,
) -> list[dict]:
    db_path = str(work / f"http-{agents}-{profile}.db")
    seed = _seed_v0(db_path, agents, v0_root)
    agent = seed["agents"][0]
    proc, base_url, _drainer, log_fh = _start_server(
        v0_root, db_path, profile, str(work / f"server-{agents}-{profile}.log")
    )
    results = []
    try:
        token = agent["token"] if profile in ("real", "fast", "fixed") else None
        channel = urllib.parse.quote(agent["channel"])
        endpoints = [("GET /v1/query", f"/v1/query?channel={channel}&limit=10")]
        if profile == "none":
            endpoints.append(("GET /health", "/health"))
        for label, path in endpoints:
            cpu0 = _cpu(proc.pid)
            t0 = time.time()
            metrics = asyncio.run(
                _measure_http(
                    base_url,
                    path=path,
                    token=token,
                    seq=seq,
                    concurrency=concurrency,
                    total=total,
                    timeout=timeout,
                    v0_root=v0_root,
                )
            )
            wall = time.time() - t0
            results.append(
                {
                    "tokens": agents,
                    "auth_profile": profile,
                    "endpoint": label,
                    "server_cpu_percent": round(
                        100.0 * (_cpu(proc.pid) - cpu0) / max(0.001, wall), 2
                    ),
                    "wall_s": round(wall, 3),
                    **metrics,
                }
            )
    finally:
        _stop_server(proc, log_fh)
    return results


def _v0_head(v0_root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(v0_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return out.stdout.strip()
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v0-root", default=os.environ.get("MANSIO_V0_ROOT", str(HERE.parents[0])))
    parser.add_argument("--results-dir", default=str(HERE / "results"))
    parser.add_argument("--tokens", default="1,100,1000")
    parser.add_argument("--seq", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--total", type=int, default=32)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--skip-http", action="store_true")
    parser.add_argument("--skip-direct", action="store_true")
    args = parser.parse_args(argv)

    # Default root fallback: bootstrap default rather than repository parent.
    if args.v0_root == str(HERE.parents[0]):
        from bootstrap import DEFAULT_V0_ROOT

        args.v0_root = os.environ.get("MANSIO_V0_ROOT", str(DEFAULT_V0_ROOT))
    v0_root = add_v0_paths(args.v0_root)
    counts = [int(x) for x in args.tokens.split(",")]
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mansio-auth-diagnosis-"))
    out: dict = {
        "status": "measured",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": os.uname().nodename,
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "v0_root": str(v0_root),
        "v0_head": _v0_head(v0_root),
        "config": {
            "tokens": counts,
            "sequential_requests": args.seq,
            "concurrency": args.concurrency,
            "concurrent_total": args.total,
            "client_timeout_s": args.timeout,
            "write_iterations": 10,
        },
        "direct": [],
        "http": [],
    }
    try:
        if not args.skip_direct:
            for n in counts:
                case = direct_profile(n, v0_root, str(work / f"direct-{n}.db"))
                out["direct"].append(case)
                print(
                    f"direct tokens={n} scan_steps={case['vm_steps']['full_scan_select']} "
                    f"indexed_steps={case['vm_steps']['indexed_lookup_select']} "
                    f"validate_p50_ms={case['metrics']['validate_detailed_v0_total']['p50']}",
                    flush=True,
                )
        if not args.skip_http:
            for n in counts:
                for profile in ("none", "fast", "fixed", "real"):
                    cases = http_profile(
                        n,
                        profile,
                        v0_root,
                        work,
                        seq=args.seq,
                        concurrency=args.concurrency,
                        total=args.total,
                        timeout=args.timeout,
                    )
                    out["http"].extend(cases)
                    for case in cases:
                        print(
                            f"http tokens={n} profile={profile} {case['endpoint']} "
                            f"seq_p50={case['sequential']['latency_ms']['p50']} "
                            f"conc_rps={case['concurrent']['rps']} "
                            f"conc_p50={case['concurrent']['latency_ms']['p50']} "
                            f"cpu={case['server_cpu_percent']}%",
                            flush=True,
                        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    path = results_dir / "auth_profile.json"
    path.write_text(json.dumps(out, indent=2))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
