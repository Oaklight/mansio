#!/usr/bin/env python3
"""Phase A: profile TokenStore auth in-process (no HTTP). Diagnostic only.

Copies a freshly seeded temporary DB, then measures (1) a cProfile of
``validate_detailed`` and ``has_tokens``, (2) per-component timings of the same
steps done by hand, and (3) threaded contention.  Nothing under packages/ is
modified; all state lives in a temp directory that is deleted at the end.
"""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import io
import json
import pstats
import secrets
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "notification-benchmark"))
import _bootstrap  # noqa: E402,F401
from common import seed_database  # noqa: E402
from mansio.token_store import TokenStore  # noqa: E402

SELECT = (
    "SELECT t.id, t.token_hash, t.user_id, "
    "COALESCE(t.account_id, t.user_id) AS account_id, "
    "COALESCE(a.state, 'active') AS state "
    "FROM tokens t LEFT JOIN accounts a "
    "ON a.account_id = COALESCE(t.account_id, t.user_id)"
)


def med_ms(fn, reps: int) -> dict:
    xs = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t0) * 1000)
    xs.sort()
    return {"p50": round(statistics.median(xs), 4), "p95": round(xs[int(0.95 * (len(xs) - 1))], 4)}


def components(db: str, store: TokenStore, token: str, reps: int) -> dict:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    digest = hashlib.sha256(token.encode()).hexdigest()
    rows = conn.execute(SELECT).fetchall()

    def scan():
        for r in rows:
            if secrets.compare_digest(digest, r["token_hash"]):
                break

    def upd():
        conn.execute("UPDATE tokens SET last_used_at = ? WHERE token_hash = ?", ("x", digest))
        conn.commit()

    out = {
        "sha256": med_ms(lambda: hashlib.sha256(token.encode()).hexdigest(), reps),
        "select_fetchall": med_ms(lambda: conn.execute(SELECT).fetchall(), reps),
        "compare_loop_python": med_ms(scan, reps),
        "update_commit": med_ms(upd, reps),
        "index_lookup_by_hash": med_ms(
            lambda: conn.execute(
                "SELECT id FROM tokens WHERE token_hash = ?", (digest,)
            ).fetchone(),
            reps,
        ),
        "has_tokens": med_ms(store.has_tokens, reps),
        "validate_detailed_total": med_ms(lambda: store.validate_detailed(token), reps),
    }
    conn.close()
    return out


def threaded(
    store: TokenStore,
    token: str,
    threads: int,
    per_thread: int,
    *,
    read_only: bool = False,
    db: str = "",
) -> dict:
    errors: list[str] = []
    done = [0]
    lock = threading.Lock()

    digest = hashlib.sha256(token.encode()).hexdigest()
    local = threading.local()

    def read_only_check() -> bool:
        conn = getattr(local, "c", None)
        if conn is None:
            conn = local.c = sqlite3.connect(db, timeout=10)
            conn.row_factory = sqlite3.Row
        for r in conn.execute(SELECT).fetchall():
            if secrets.compare_digest(digest, r["token_hash"]):
                return True
        return False

    def work():
        for _ in range(per_thread):
            try:
                ok = (
                    read_only_check()
                    if read_only
                    else store.validate_detailed(token).kind == "user"
                )
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(type(exc).__name__)
                continue
            with lock:
                done[0] += 1 if ok else 0

    ts = [threading.Thread(target=work) for _ in range(threads)]
    t0 = time.perf_counter()
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    wall = time.perf_counter() - t0
    total = threads * per_thread
    status = "FAILED" if done[0] == 0 else ("OK" if done[0] == total else "PARTIAL")
    return {
        "mode": "select_only_no_write" if read_only else "validate_detailed",
        "threads": threads,
        "calls": total,
        "success": done[0],
        "exceptions": len(errors),
        "status": status,
        "calls_per_s": round(done[0] / wall, 1) if done[0] else None,
        "wall_s": round(wall, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tokens", default="1,100,1000,5000")
    ap.add_argument("--reps", type=int, default=200)
    ap.add_argument("--out", default=str(HERE / "results" / "phaseA_profile.json"))
    args = ap.parse_args()
    results = []
    for n in [int(x) for x in args.tokens.split(",")]:
        work = Path(tempfile.mkdtemp(prefix=f"mansio-ap-a-{n}-"))
        try:
            seed = seed_database(str(work / "db.sqlite"), n, str(work / "seed.json"))
            token = seed["agents"][n // 2]["token"]
            store = TokenStore(str(work / "db.sqlite"))
            comp = components(str(work / "db.sqlite"), store, token, args.reps)
            prof = cProfile.Profile()
            prof.enable()
            for _ in range(min(args.reps, 300)):
                store.has_tokens()
                store.validate_detailed(token)
            prof.disable()
            buf = io.StringIO()
            pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(8)
            cases = [threaded(store, token, t, max(5, 200 // t)) for t in (1, 32, 100)]
            cases += [
                threaded(
                    store, token, t, max(5, 200 // t), read_only=True, db=str(work / "db.sqlite")
                )
                for t in (1, 32, 100)
            ]
            results.append(
                {
                    "tokens": n,
                    "components_ms": comp,
                    "cprofile_top_by_tottime": buf.getvalue().strip().splitlines()[-14:],
                    "threaded_validate_detailed": cases,
                }
            )
            print(json.dumps({"tokens": n, "components_ms": comp, "threaded": cases}), flush=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({"phase": "A", "results": results}, indent=2))
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
