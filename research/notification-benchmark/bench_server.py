#!/usr/bin/env python3
"""Benchmark server: real Mansio components plus thin instrumentation.

Composition mirrors ``mansio.cli serve --db <db> --http <host:port>``:
SQLiteBackend -> Bus -> TokenStore -> HttpAdapter. Added surface:
  * request counters and per-user subscription-advance timestamps exposed at
    GET /bench/stats (no auth; local benchmark only);
  * the isolated bounded long-poll prototype (longpoll.py) when
    --enable-longpoll is passed.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import signal
import sqlite3
import threading
import time

import _bootstrap  # noqa: F401  (path setup for worktree packages)
import longpoll  # noqa: E402
from mansio._vendor.httpserver import App  # noqa: E402
from mansio.adapters.http import HttpAdapter  # noqa: E402
from mansio.backends import SQLiteBackend  # noqa: E402
from mansio.bus import Bus  # noqa: E402
from mansio.token_store import TokenStore, TokenValidation  # noqa: E402

_ADVANCE_RE = re.compile(r"^/v1/subscriptions/[^/]+/advance$")
_POLL_RE = re.compile(r"^/v1/subscriptions/[^/]+/poll$")


def _route_key(method: str, path: str) -> str:
    """Collapse dynamic ids so counters group by route."""
    if _ADVANCE_RE.match(path):
        return f"{method} /v1/subscriptions/<id>/advance"
    if _POLL_RE.match(path):
        return f"{method} /v1/subscriptions/<id>/poll"
    if path.startswith("/v1/subscriptions/") and path.endswith("/unread"):
        return f"{method} /v1/subscriptions/<id>/unread"
    if path.startswith("/v1/channels/") and "/acl" in path:
        return f"{method} /v1/channels/<name>/acl"
    if path.startswith("/v1/channels/") and path.endswith("/meta"):
        return f"{method} /v1/channels/<name>/meta"
    if path.startswith("/v1/subscribe") or path.endswith("/subscribe"):
        return f"{method} /v1/subscribe"
    return f"{method} {path}"


def _install_auth_fastpath(store: TokenStore, db_path: str) -> None:
    """Cache token validation to isolate notification transport cost.

    The real ``TokenStore.validate_detailed`` scans every token row, runs a
    constant-time comparison per row and commits ``last_used_at`` on every
    request; ``has_tokens`` runs COUNT(*) too. With N synthetic agents that
    O(N) auth cost dominates every poll. This benchmark-only fast path keeps
    the same Principal/TokenValidation semantics for an immutable token table
    but serves validation from memory without per-request writes. It is NOT
    product code and is only enabled by ``--auth-fastpath``.
    """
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


def build_server(
    *,
    db_path: str,
    host: str,
    port: int,
    enable_longpoll: bool,
    auth_fastpath: bool = False,
    max_query_limit: int = 10_000,
) -> tuple[HttpAdapter, dict]:
    backend = SQLiteBackend(db_path)
    bus = Bus(backend=backend)
    store = TokenStore(db_path)
    if auth_fastpath:
        _install_auth_fastpath(store, db_path)
    adapter = HttpAdapter(
        host=host,
        port=port,
        token_store=store,
        allow_unauthenticated=False,
        max_query_limit=max_query_limit,
    )
    adapter.attach(bus)

    state: dict = {
        "started_at": time.time(),
        "requests": {},
        "status_errors": 0,
        "sse_connects": 0,
        "advance_events": [],
        "longpoll_timeouts": 0,
        "longpoll_wakes": 0,
        "longpoll_active_waiters": 0,
        "longpoll_wait_entered": 0,
    }
    lock = threading.Lock()
    app: App = adapter._app  # noqa: SLF001 - research instrumentation
    # Faster teardown for long-lived SSE connections in benchmark runs.
    app.shutdown_grace_timeout = 0.5

    @app.before_request
    async def _bench_before(request):
        request.state._bench_t0 = time.perf_counter()
        if request.method == "GET" and (
            request.path == "/v1/subscribe" or request.path.endswith("/subscribe")
        ):
            with lock:
                state["sse_connects"] += 1
        return None

    @app.after_request
    async def _bench_after(request, response):
        key = _route_key(request.method, request.path)
        status = int(getattr(response, "status_code", 200) or 200)
        with lock:
            entry = state["requests"].setdefault(key, {"count": 0, "errors": 0})
            entry["count"] += 1
            if status >= 400:
                entry["errors"] += 1
                state["status_errors"] += 1
            if key.endswith("/advance") and status < 400:
                principal = getattr(request.state, "principal", None)
                user = getattr(principal, "user_id", None)
                if len(state["advance_events"]) < 200_000:
                    state["advance_events"].append(
                        {"ts": time.time(), "user": user, "path": request.path}
                    )
        return response

    @app.get("/bench/stats")
    async def bench_stats(request):
        now = time.time()
        with lock:
            return {
                "uptime_s": now - state["started_at"],
                "now": now,
                "requests": {k: dict(v) for k, v in state["requests"].items()},
                "status_errors": state["status_errors"],
                "sse_connects": state["sse_connects"],
                "longpoll_timeouts": state["longpoll_timeouts"],
                "longpoll_wakes": state["longpoll_wakes"],
                "longpoll_active_waiters": state["longpoll_active_waiters"],
                "longpoll_wait_entered": state["longpoll_wait_entered"],
                "advance_events": list(state["advance_events"]),
            }

    if enable_longpoll:

        def _timeout() -> None:
            with lock:
                state["longpoll_timeouts"] += 1

        def _wake() -> None:
            with lock:
                state["longpoll_wakes"] += 1

        def _enter() -> None:
            with lock:
                state["longpoll_active_waiters"] += 1
                state["longpoll_wait_entered"] += 1

        def _leave() -> None:
            with lock:
                state["longpoll_active_waiters"] = max(0, state["longpoll_active_waiters"] - 1)

        longpoll.register_longpoll(
            app,
            bus=bus,
            token_store=store,
            allow_unauthenticated=False,
            max_query_limit=max_query_limit,
            on_wait_timeout=_timeout,
            on_wait_wake=_wake,
            on_wait_enter=_enter,
            on_wait_leave=_leave,
        )

    return adapter, state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--enable-longpoll", action="store_true")
    parser.add_argument("--auth-fastpath", action="store_true")
    args = parser.parse_args(argv)

    adapter, state = build_server(
        db_path=args.db,
        host=args.host,
        port=args.port,
        enable_longpoll=args.enable_longpoll,
        auth_fastpath=args.auth_fastpath,
    )

    def _stop(_signum=None, _frame=None):
        threading.Thread(target=adapter.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    # Serve in a thread so the main thread can print readiness and then wait
    # for signals. Same adapter code as `mansio serve`.
    thread = threading.Thread(target=adapter.serve_forever, name="bench-http", daemon=True)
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
