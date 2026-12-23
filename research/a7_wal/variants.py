"""A7 WAL / footprint study: variant installer and instrumentation.

Variants are selected with ``A7_VARIANT`` (comma list of tokens) and only touch
the connection tuning of ``mansio_v1.mailbox.Mailbox`` through the harness; the
production tree under test is not edited. ``sync_normal`` is a labelled
diagnostic only and never a production candidate (production stays FULL).

Tokens:
  base                 production defaults, instrumentation only (commit timing, WAL size)
  stock                (run.py) no patching at all: overhead control for the instrumentation
  ac<N>                wal_autocheckpoint=N pages on every connection
  ckthread[<MB>]       wal_autocheckpoint=0 on workers + one PASSIVE checkpointer
                       thread per process, triggered when the WAL exceeds <MB> (default 16)
  cache<KiB>           per-connection cache_size=-<KiB>
  jsl<MB>              journal_size_limit=<MB> MiB
  partial              hot/cold active index layout (partial indexes, old index dropped)
  sync_normal          DIAGNOSTIC ONLY: synchronous=NORMAL
"""

from __future__ import annotations

import os
import re
import threading
import time

VARIANT = os.environ.get("A7_VARIANT", "base")
TOKENS = [t for t in VARIANT.split(",") if t]

_LOCK = threading.Lock()
_COMMIT_MS: list[float] = []  # commit durations above SAMPLE_FLOOR_MS (tail sample)
_COMMIT_N = [0]
_COMMIT_SUM = [0.0]
SAMPLE_FLOOR_MS = 2.0
CKPT = {"runs": 0, "busy": 0, "pages_log": 0, "pages_ckpt": 0, "total_s": 0.0, "max_s": 0.0}
WAL_MAX = [0]
_INSTALLED = [False]
THREADS_OK = [True]  # False in the runner parent: only shards run checkpointers/samplers
_THREAD_STARTED: set[str] = set()

PARTIAL_DDL = (
    "CREATE INDEX IF NOT EXISTS a7_pending ON mailbox_messages(recipient) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS a7_claimed ON mailbox_messages(recipient, lease_until_ms) "
    "WHERE status = 'claimed'",
    "CREATE INDEX IF NOT EXISTS a7_claimed_exp ON mailbox_messages(lease_until_ms) "
    "WHERE status = 'claimed'",
    "DROP INDEX IF EXISTS idx_mailbox_messages_inbox",
)


def has(prefix: str) -> str | None:
    for t in TOKENS:
        if re.fullmatch(prefix + r"\d*", t):
            return t[len(prefix) :]
    return None


def _apply_pragmas(conn, path: str) -> None:
    path = os.fspath(path)
    ac = has("ac")
    if ac not in (None, ""):
        conn.execute(f"PRAGMA wal_autocheckpoint = {int(ac)}")
    ck = has("ckthread")
    if ck is not None:
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        _start_checkpointer(path, int(ck or 16))
    cache = has("cache")
    if cache not in (None, ""):
        conn.execute(f"PRAGMA cache_size = -{int(cache)}")
    jsl = has("jsl")
    if jsl not in (None, ""):
        conn.execute(f"PRAGMA journal_size_limit = {int(jsl) * 1024 * 1024}")
    if "sync_normal" in TOKENS:
        conn.execute("PRAGMA synchronous = NORMAL")  # DIAGNOSTIC ONLY


def _start_checkpointer(path: str, trigger_mb: int) -> None:
    if not THREADS_OK[0]:
        return
    with _LOCK:
        if path in _THREAD_STARTED:
            return
        _THREAD_STARTED.add(path)
    import sqlite3

    def loop() -> None:
        conn = sqlite3.connect(path, timeout=5, isolation_level=None)
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        wal = path + "-wal"
        while True:
            time.sleep(0.1)
            try:
                size = os.stat(wal).st_size
            except FileNotFoundError:
                continue
            if size < trigger_mb * 1024 * 1024:
                continue
            t = time.perf_counter()
            try:
                busy, logp, ck = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            except sqlite3.OperationalError:
                continue
            dt = time.perf_counter() - t
            with _LOCK:
                CKPT["runs"] += 1
                CKPT["busy"] += int(busy)
                CKPT["pages_log"] = max(CKPT["pages_log"], logp)
                CKPT["pages_ckpt"] += max(ck, 0)
                CKPT["total_s"] += dt
                CKPT["max_s"] = max(CKPT["max_s"], dt)

    threading.Thread(target=loop, daemon=True, name="a7-ckpt").start()


def _wal_sampler(path: str) -> None:
    if not THREADS_OK[0]:
        return
    with _LOCK:
        if ("w", path) in _THREAD_STARTED:
            return
        _THREAD_STARTED.add(("w", path))  # type: ignore[arg-type]
    wal = path + "-wal"

    def loop() -> None:
        while True:
            time.sleep(0.25)
            try:
                WAL_MAX[0] = max(WAL_MAX[0], os.stat(wal).st_size)
            except FileNotFoundError:
                pass

    threading.Thread(target=loop, daemon=True, name="a7-walsize").start()


def install() -> None:
    """Patch Mailbox once per process. Safe to call repeatedly."""
    if _INSTALLED[0]:
        return
    _INSTALLED[0] = True
    from mansio_v1.mailbox import Mailbox

    orig_connect = Mailbox._connect
    orig_tx = Mailbox._tx
    orig_init = Mailbox._init_schema

    def connect(self, busy_timeout_ms):  # type: ignore[no-untyped-def]
        conn = orig_connect(self, busy_timeout_ms)
        _apply_pragmas(conn, self._path)
        _wal_sampler(self._path)
        return conn

    def init_schema(self):  # type: ignore[no-untyped-def]
        orig_init(self)
        if "partial" in TOKENS:
            conn = self._conn
            self._begin_immediate(conn)
            try:
                for stmt in PARTIAL_DDL:
                    conn.execute(stmt)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    from contextlib import contextmanager

    @contextmanager
    def tx(self):  # type: ignore[no-untyped-def]
        # Same semantics as production _tx; COMMIT is timed separately.
        conn = self._conn
        self._begin_immediate(conn)
        try:
            yield conn
            t = time.perf_counter()
            conn.execute("COMMIT")
            dt = (time.perf_counter() - t) * 1000.0
            with _LOCK:
                _COMMIT_N[0] += 1
                _COMMIT_SUM[0] += dt
                if dt >= SAMPLE_FLOOR_MS:
                    _COMMIT_MS.append(dt)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    Mailbox._connect = connect  # type: ignore[method-assign]
    Mailbox._tx = tx  # type: ignore[method-assign]
    Mailbox._init_schema = init_schema  # type: ignore[method-assign]


def snapshot() -> dict:
    with _LOCK:
        xs = sorted(_COMMIT_MS)
        n = _COMMIT_N[0]

        def q(p: float) -> float:
            # quantile over all commits; commits under the floor count as 0.
            if n == 0:
                return 0.0
            k = int(p * n)
            below = n - len(xs)
            return 0.0 if k < below else xs[min(len(xs) - 1, k - below)]

        return {
            "variant": VARIANT,
            "commit": {
                "n": n,
                "mean_ms": (_COMMIT_SUM[0] / n) if n else 0.0,
                "p50_ms": q(0.5),
                "p99_ms": q(0.99),
                "p999_ms": q(0.999),
                "max_ms": xs[-1] if xs else 0.0,
                "n_ge_floor": len(xs),
                "n_ge_50ms": sum(1 for x in xs if x >= 50),
                "n_ge_200ms": sum(1 for x in xs if x >= 200),
                "floor_ms": SAMPLE_FLOOR_MS,
            },
            "ckpt_thread": dict(CKPT),
            "wal_max_bytes": WAL_MAX[0],
        }
