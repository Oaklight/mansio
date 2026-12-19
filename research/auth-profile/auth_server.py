#!/usr/bin/env python3
"""Phase B server: bench server with an auth *ablation mode* (diagnostic only).

Modes (all monkeypatch the TokenStore *instance*; product code is untouched):
  real          unmodified TokenStore
  no_write      validate_detailed without the last_used_at UPDATE+commit
  indexed       validate_detailed finds the row by token_hash index, still writes
  no_has_tokens has_tokens() returns True without a query
  fast          the benchmark's cached fast path (all of the above removed)
"""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "notification-benchmark"))
import _bootstrap  # noqa: E402,F401
import bench_server  # noqa: E402
from mansio.token_store import TokenValidation, _hash_token, _now_iso  # noqa: E402

ROW_SQL = (
    "SELECT t.id, t.token_hash, t.user_id, "
    "COALESCE(t.account_id, t.user_id) AS account_id, "
    "COALESCE(a.state, 'active') AS state "
    "FROM tokens t LEFT JOIN accounts a "
    "ON a.account_id = COALESCE(t.account_id, t.user_id)"
)


def _validation(row) -> TokenValidation:
    if row["user_id"] is not None and row["state"] == "disabled":
        return TokenValidation(
            "disabled",
            token_id=row["id"],
            user_id=row["user_id"],
            account_id=row["account_id"],
            token_hash=row["token_hash"],
        )
    if row["user_id"] is None:
        return TokenValidation("supertoken", token_id=row["id"], token_hash=row["token_hash"])
    return TokenValidation(
        "user",
        token_id=row["id"],
        user_id=row["user_id"],
        account_id=row["account_id"],
        token_hash=row["token_hash"],
    )


def patch(cls, mode: str) -> None:
    """Patch the TokenStore *class* inside this research server process only."""

    def variant(store, token_str: str, *, write: bool, indexed: bool) -> TokenValidation:
        if not token_str or not token_str.startswith("mst-"):
            return TokenValidation("invalid")
        digest = _hash_token(token_str)
        conn = store._conn()  # noqa: SLF001 - research instrumentation
        if indexed:
            row = conn.execute(ROW_SQL + " WHERE t.token_hash = ?", (digest,)).fetchone()
        else:
            row = None
            for r in conn.execute(ROW_SQL).fetchall():
                if secrets.compare_digest(digest, r["token_hash"]):
                    row = r
                    break
        if row is None:
            return TokenValidation("invalid")
        result = _validation(row)
        if write and result.kind in ("user", "supertoken"):
            try:
                conn.execute(
                    "UPDATE tokens SET last_used_at = ? WHERE id = ?", (_now_iso(), row["id"])
                )
                conn.commit()
            except sqlite3.Error:
                pass
        return result

    if mode == "real":
        return
    if mode == "no_write":
        cls.validate_detailed = lambda self, t: variant(self, t, write=False, indexed=False)
    elif mode == "indexed":
        cls.validate_detailed = lambda self, t: variant(self, t, write=True, indexed=True)
    elif mode == "no_has_tokens":
        cls.has_tokens = lambda self: True
    else:
        raise SystemExit(f"unknown mode {mode}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--mode", required=True)
    ap.add_argument("--pin", default="20,21")
    ap.add_argument("--trace", default="")
    args = ap.parse_args()
    if args.pin:
        os.sched_setaffinity(0, {int(x) for x in args.pin.split(",")})
    os.nice(5)
    if args.trace:
        import sqlite_trace

        sqlite_trace.install(args.trace)
    fast = args.mode == "fast"
    if not fast:
        from mansio.token_store import TokenStore

        patch(TokenStore, args.mode)
    adapter, _state = bench_server.build_server(
        db_path=args.db, host="127.0.0.1", port=0, enable_longpoll=False, auth_fastpath=fast
    )
    signal.signal(
        signal.SIGTERM, lambda *_: threading.Thread(target=adapter.shutdown, daemon=True).start()
    )
    th = threading.Thread(target=adapter.serve_forever, daemon=True)
    th.start()
    for _ in range(300):
        if adapter.address[1]:
            break
        time.sleep(0.01)
    print(f"LISTENING http://{adapter.address[0]}:{adapter.address[1]}", flush=True)
    while th.is_alive():
        th.join(0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
