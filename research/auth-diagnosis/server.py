#!/usr/bin/env python3
"""Minimal v0 server process for the bounded auth diagnosis.

Composition mirrors ``mansio serve`` (SQLiteBackend -> Bus -> TokenStore ->
HttpAdapter) and adds no product changes. Auth profiles:

* ``real``: unmodified v0 TokenStore path;
* ``fast``: benchmark-only in-memory validation cache (isolates auth cost);
* ``fixed``: reference indexed lookup + throttled last_used_at + EXISTS
  has_tokens (benchmark-only demonstration of the documented fixes);
* ``none``: ``allow_unauthenticated=True`` with no TokenStore (isolates
  transport + route + empty-query DB cost).
"""

from __future__ import annotations

import argparse
import hashlib
import secrets
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from bootstrap import add_v0_paths  # noqa: E402


def _install_fastpath(store, db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT t.id, t.token_hash, t.user_id, "
            "COALESCE(t.account_id, t.user_id) AS account_id, "
            "COALESCE(a.state, 'active') AS state "
            "FROM tokens t LEFT JOIN accounts a "
            "ON a.account_id = COALESCE(t.account_id, t.user_id)"
        ).fetchall()
    finally:
        conn.close()
    from mansio.token_store import TokenValidation

    by_hash: dict[str, TokenValidation] = {}
    by_id: dict[str, TokenValidation] = {}
    for row in rows:
        if row["user_id"] is not None and row["state"] == "disabled":
            validation = TokenValidation(
                "disabled",
                token_id=row["id"],
                user_id=row["user_id"],
                account_id=row["account_id"],
                token_hash=row["token_hash"],
            )
        elif row["user_id"] is None:
            validation = TokenValidation(
                "supertoken", token_id=row["id"], token_hash=row["token_hash"]
            )
        else:
            validation = TokenValidation(
                "user",
                token_id=row["id"],
                user_id=row["user_id"],
                account_id=row["account_id"],
                token_hash=row["token_hash"],
            )
        by_hash[row["token_hash"]] = validation
        by_id[row["id"]] = validation

    def validate_detailed(token_str: str) -> TokenValidation:
        if not token_str or not (token_str.startswith("mst-") or token_str.startswith("pzt-")):
            return TokenValidation("invalid")
        digest = hashlib.sha256(token_str.encode()).hexdigest()
        return by_hash.get(digest, TokenValidation("invalid"))

    def validate_token_id(token_id: str, token_hash: str | None) -> TokenValidation:
        if not token_id:
            return TokenValidation("invalid")
        validation = by_id.get(token_id)
        if validation is None:
            return TokenValidation("invalid")
        if token_hash is not None and not secrets.compare_digest(
            token_hash, validation.token_hash or ""
        ):
            return TokenValidation("invalid")
        return validation

    store.validate_detailed = validate_detailed  # type: ignore[method-assign]
    store.validate_token_id = validate_token_id  # type: ignore[method-assign]
    store.has_tokens = lambda: True  # type: ignore[method-assign]


def _install_reference_fix(store, db_path: str) -> None:
    """Demonstrate the documented fixes on the real TokenStore connection."""
    from datetime import datetime, timezone

    import reference_fix as rf
    from mansio.token_store import TokenValidation

    throttle = rf.LastUsedThrottle()

    def validate_detailed(token_str: str) -> TokenValidation:
        if not token_str or not (token_str.startswith("mst-") or token_str.startswith("pzt-")):
            return TokenValidation("invalid")
        digest = hashlib.sha256(token_str.encode()).hexdigest()
        conn = store._conn()  # noqa: SLF001 - v0 store connection
        row = conn.execute(rf.LOOKUP_BY_HASH_SQL, (digest,)).fetchone()
        if row is None or not secrets.compare_digest(digest, row["token_hash"]):
            return TokenValidation("invalid")
        if row["user_id"] is not None and row["state"] == "disabled":
            return TokenValidation(
                "disabled",
                token_id=row["id"],
                user_id=row["user_id"],
                account_id=row["account_id"],
                token_hash=row["token_hash"],
            )
        if throttle.should_write(row["id"]):
            try:
                conn.execute(
                    rf.UPDATE_LAST_USED_SQL,
                    (datetime.now(timezone.utc).isoformat(), row["id"]),
                )
                conn.commit()
            except sqlite3.Error:
                pass
        if row["user_id"] is None:
            return TokenValidation(
                "supertoken", token_id=row["id"], token_hash=row["token_hash"]
            )
        return TokenValidation(
            "user",
            token_id=row["id"],
            user_id=row["user_id"],
            account_id=row["account_id"],
            token_hash=row["token_hash"],
        )

    def has_tokens() -> bool:
        return bool(store._conn().execute(rf.HAS_TOKENS_EXISTS_SQL).fetchone()[0])  # noqa: SLF001

    store.validate_detailed = validate_detailed  # type: ignore[method-assign]
    store.has_tokens = has_tokens  # type: ignore[method-assign]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v0-root", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument(
        "--auth-profile", choices=("real", "fast", "fixed", "none"), default="real"
    )
    args = parser.parse_args(argv)

    add_v0_paths(args.v0_root)
    from mansio.adapters.http import HttpAdapter
    from mansio.backends import SQLiteBackend
    from mansio.bus import Bus
    from mansio.token_store import TokenStore

    backend = SQLiteBackend(args.db)
    bus = Bus(backend=backend)
    if args.auth_profile == "none":
        adapter = HttpAdapter(
            host=args.host,
            port=args.port,
            token_store=None,
            allow_unauthenticated=True,
        )
    else:
        store = TokenStore(args.db)
        if args.auth_profile == "fast":
            _install_fastpath(store, args.db)
        elif args.auth_profile == "fixed":
            _install_reference_fix(store, args.db)
        adapter = HttpAdapter(
            host=args.host,
            port=args.port,
            token_store=store,
            allow_unauthenticated=False,
        )
    adapter.attach(bus)

    def _stop(_signum=None, _frame=None):
        threading.Thread(target=adapter.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    thread = threading.Thread(target=adapter.serve_forever, name="diagnosis-http", daemon=True)
    thread.start()
    for _ in range(200):
        _, actual_port = adapter.address
        if actual_port:
            break
        time.sleep(0.01)
    actual_host, actual_port = adapter.address
    print(f"LISTENING http://{actual_host}:{actual_port}", flush=True)
    while thread.is_alive():
        thread.join(timeout=0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
