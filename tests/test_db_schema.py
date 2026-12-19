"""Shared database connection/schema coordination tests (with PR #587)."""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mansio_v1.artifacts import (
    ARTIFACT_DB_SCHEMA_VERSION,
    ArtifactSchemaMismatchError,
    ArtifactSchemaVersionError,
    LocalCas,
)
from mansio_v1.db import connect, secure_database_files

CONTENT = b"db coordination content\n"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _publish(cas: LocalCas, content: bytes = CONTENT):
    return cas.publish(
        content,
        media_type="text/plain",
        producer="agent-1",
        task="task-1",
        base_revision="rev-1",
    )


def test_connection_pragmas_and_owner_only_permissions(tmp_path: Path) -> None:
    path = tmp_path / "shared.db"
    conn = connect(path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO probe VALUES (1)")
    finally:
        conn.close()
    assert _mode(path) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            assert _mode(sidecar) == 0o600

    loose = tmp_path / "loose.db"
    raw = sqlite3.connect(loose)
    try:
        raw.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        raw.commit()
    finally:
        raw.close()
    os.chmod(loose, 0o644)
    conn = connect(loose)
    try:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 1
    finally:
        conn.close()
    assert _mode(loose) == 0o600
    secure_database_files(loose)


def test_local_cas_schema_coexists_with_mailbox_database(tmp_path: Path) -> None:
    db_path = tmp_path / "shared.db"
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("PRAGMA journal_mode = WAL")
        raw.execute("PRAGMA user_version = 7")
        raw.execute("CREATE TABLE mailbox_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        raw.execute(
            "CREATE TABLE mailbox_messages (id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        raw.execute(
            "INSERT INTO mailbox_meta (key, value) VALUES ('schema_version', '1')"
        )
        raw.execute("INSERT INTO mailbox_messages VALUES ('m1', 'hello')")
        raw.execute("CREATE TABLE foreign_table (id INTEGER PRIMARY KEY)")
        raw.commit()
    finally:
        raw.close()
    os.chmod(db_path, 0o644)

    cas = LocalCas(tmp_path / "cas", db_path=db_path)
    ref = _publish(cas)
    assert cas.resolve(ref, "agent-1") == CONTENT
    assert _mode(db_path) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            assert _mode(sidecar) == 0o600

    conn = connect(db_path)
    try:
        # NEVER writes the database-global user_version owned by another component.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert conn.execute(
            "SELECT value FROM artifact_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == str(ARTIFACT_DB_SCHEMA_VERSION)
        assert conn.execute(
            "SELECT value FROM mailbox_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "1"
        assert conn.execute("SELECT body FROM mailbox_messages WHERE id = 'm1'").fetchone()[0] == "hello"
        assert conn.execute("SELECT COUNT(*) FROM artifact_refs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'foreign_table'").fetchone()[0] == 1
        # Simulate a later mailbox open: its schema is intact and writable.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE mailbox_messages SET body = 'updated' WHERE id = 'm1'")
        conn.execute("COMMIT")
    finally:
        conn.close()

    assert cas.resolve(ref, "agent-1") == CONTENT
    conn = connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert conn.execute("SELECT COUNT(*) FROM artifact_refs").fetchone()[0] == 1
        assert conn.execute("SELECT body FROM mailbox_messages WHERE id = 'm1'").fetchone()[0] == "updated"
    finally:
        conn.close()


def test_newer_artifact_schema_is_rejected_not_clobbered(tmp_path: Path) -> None:
    db_path = tmp_path / "cas.db"
    LocalCas(tmp_path / "cas", db_path=db_path)
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE artifact_meta SET value = '2' WHERE key = 'schema_version'")
        conn.execute("PRAGMA user_version = 9")
        conn.execute("COMMIT")
    finally:
        conn.close()

    with pytest.raises(ArtifactSchemaVersionError, match="expected 1, actual 2"):
        LocalCas(tmp_path / "cas-2", db_path=db_path)

    conn = connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
        assert conn.execute(
            "SELECT value FROM artifact_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "2"
        assert conn.execute("SELECT COUNT(*) FROM artifact_refs").fetchone()[0] == 0
    finally:
        conn.close()


def test_artifact_tables_without_meta_are_rejected_not_adopted(tmp_path: Path) -> None:
    db_path = tmp_path / "loose.db"
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("CREATE TABLE artifact_refs (id TEXT PRIMARY KEY)")
        raw.execute("INSERT INTO artifact_refs VALUES ('keep-me')")
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(ArtifactSchemaMismatchError, match="without artifact_meta"):
        LocalCas(tmp_path / "cas", db_path=db_path)

    raw = sqlite3.connect(db_path)
    try:
        assert raw.execute("SELECT id FROM artifact_refs").fetchall() == [("keep-me",)]
        assert (
            raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'artifact_meta'"
            ).fetchone()
            is None
        )
    finally:
        raw.close()


def test_malformed_artifact_meta_is_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "badmeta.db"
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("CREATE TABLE artifact_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        raw.execute("CREATE TABLE artifact_refs (ref_key TEXT PRIMARY KEY)")
        raw.execute("CREATE TABLE artifact_leases (lease_id TEXT PRIMARY KEY)")
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(ArtifactSchemaMismatchError, match="missing schema_version"):
        LocalCas(tmp_path / "cas", db_path=db_path)

    raw = sqlite3.connect(db_path)
    try:
        raw.execute(
            "INSERT INTO artifact_meta (key, value) VALUES ('schema_version', '1')"
        )
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(ArtifactSchemaMismatchError, match="missing columns"):
        LocalCas(tmp_path / "cas", db_path=db_path)


def test_concurrent_first_open_and_publish(tmp_path: Path) -> None:
    workers = 6
    barrier = threading.Barrier(workers)

    def worker(index: int):
        barrier.wait(timeout=10)
        cas = LocalCas(tmp_path / "cas", db_path=tmp_path / "shared.db")
        content = f"worker-{index}".encode()
        ref = _publish(cas, content)
        return content, ref, cas.resolve(ref, "agent-1")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(worker, range(workers)))

    for content, _, resolved in results:
        assert resolved == content
    conn = connect(tmp_path / "shared.db")
    try:
        # The shared header field is untouched; the component version lives in meta.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute(
            "SELECT value FROM artifact_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "1"
        assert conn.execute("SELECT COUNT(*) FROM artifact_refs").fetchone()[0] == workers
    finally:
        conn.close()
