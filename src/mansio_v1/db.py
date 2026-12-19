"""Shared SQLite connection helpers for Mansio v1.

Coordinates the v1 database lifecycle with the SQLite WAL mailbox in PR #587
(``mansio_v1.mailbox``):

* Connections use the same durability and concurrency settings: WAL mode with
  a retry around concurrent first opens, ``synchronous=FULL``,
  ``foreign_keys=ON``, and a busy timeout.
* File-backed databases and their ``-wal`` / ``-shm`` sidecars are created and
  kept owner-only (mode ``0600``).
* The module never reads or writes ``PRAGMA user_version``. Each component
  owns namespaced tables and stores its own schema version in a component meta
  table (the artifact catalog uses ``artifact_meta``; PR #587 uses
  ``mailbox_meta``). This lets both components share one database file
  without clobbering schema state.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

DB_FILE_MODE = 0o600


def secure_database_files(path: str | Path) -> None:
    """Set owner-only permissions on a file-backed database and sidecars."""
    path_text = str(path)
    if path_text == ":memory:":
        return
    _secure_db_files(path_text, create=False)


def _secure_db_files(path_text: str, *, create: bool) -> None:
    if create:
        try:
            fd = os.open(path_text, os.O_RDWR | os.O_CREAT | os.O_EXCL, DB_FILE_MODE)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(path_text + suffix, DB_FILE_MODE)
        except FileNotFoundError:
            pass


def connect(path: str | Path, *, busy_timeout_ms: int = 10_000) -> sqlite3.Connection:
    """Open a durable, owner-only SQLite connection to *path*.

    Concurrent first opens can race on the WAL mode switch. Read the mode
    first and retry the switch with a short wait; later opens are no-ops.
    """
    if busy_timeout_ms < 0:
        raise ValueError("busy_timeout_ms must be non-negative")
    path_text = str(path)
    if path_text != ":memory:":
        Path(path_text).parent.mkdir(parents=True, exist_ok=True)
        _secure_db_files(path_text, create=True)
    deadline = time.monotonic() + max(busy_timeout_ms, 1_000) / 1_000
    while True:
        conn = sqlite3.connect(
            path_text, timeout=busy_timeout_ms / 1000, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            mode = conn.execute("PRAGMA journal_mode").fetchone()
            if mode is not None and str(mode[0]).lower() != "wal":
                conn.execute("PRAGMA busy_timeout = 50")
                conn.execute("PRAGMA journal_mode = WAL").fetchone()
                conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            if path_text != ":memory:":
                _secure_db_files(path_text, create=False)
            return conn
        except sqlite3.OperationalError as exc:
            conn.close()
            message = str(exc).lower()
            if "locked" not in message and "busy" not in message:
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
