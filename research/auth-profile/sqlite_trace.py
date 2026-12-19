"""Benchmark-only sqlite3 timing trace (research instrumentation, not product code).

``install(path)`` replaces ``sqlite3.connect`` inside the *research server
process* with a factory that returns a Connection subclass whose ``execute``,
``executemany``, ``executescript``, ``commit`` and cursor ``execute`` calls are
timed.  One JSON line per call is appended to ``path``.  Times use
``time.monotonic()``, which is the same clock in every process on Linux, so
they can be joined with client-side request times.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

_real_connect = sqlite3.connect
_fh = None
_lock = threading.Lock()


def _emit(**ev) -> None:
    line = json.dumps(ev)
    with _lock:
        _fh.write(line + "\n")
        _fh.flush()


def _timed(op: str, conn_id: int, fn, sql: str = ""):
    t0 = time.monotonic()
    try:
        return fn()
    finally:
        t1 = time.monotonic()
        _emit(
            t=t0,
            dur_ms=round((t1 - t0) * 1000, 3),
            op=op,
            conn=conn_id,
            thr=threading.get_native_id(),
            sql=sql[:60],
        )


class TimedCursor(sqlite3.Cursor):
    def execute(self, sql, *a):
        return _timed(
            "cur.execute",
            id(self.connection),
            lambda: super(TimedCursor, self).execute(sql, *a),
            sql,
        )

    def executemany(self, sql, *a):
        return _timed(
            "cur.executemany",
            id(self.connection),
            lambda: super(TimedCursor, self).executemany(sql, *a),
            sql,
        )


class TimedConnection(sqlite3.Connection):
    def execute(self, sql, *a):
        return _timed(
            "execute", id(self), lambda: super(TimedConnection, self).execute(sql, *a), sql
        )

    def executemany(self, sql, *a):
        return _timed(
            "executemany", id(self), lambda: super(TimedConnection, self).executemany(sql, *a), sql
        )

    def executescript(self, sql):
        return _timed(
            "executescript", id(self), lambda: super(TimedConnection, self).executescript(sql), sql
        )

    def commit(self):
        return _timed("commit", id(self), lambda: super(TimedConnection, self).commit())

    def cursor(self, factory=TimedCursor):
        return super().cursor(factory)


def _traced_connect(*args, **kwargs):
    kwargs.setdefault("factory", TimedConnection)
    t0 = time.monotonic()
    conn = _real_connect(*args, **kwargs)
    t1 = time.monotonic()
    _emit(
        t=t0,
        dur_ms=round((t1 - t0) * 1000, 3),
        op="connect",
        conn=id(conn),
        thr=threading.get_native_id(),
        sql=str(args[0])[-40:] if args else "",
    )
    return conn


def install(path: str) -> None:
    global _fh
    _fh = open(path, "w", encoding="utf-8")  # noqa: SIM115
    sqlite3.connect = _traced_connect  # type: ignore[assignment]
