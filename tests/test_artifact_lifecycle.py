"""Access, lifecycle, GC, and crash-fsync durability tests for LocalCas."""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest
from mansio_v1 import artifacts
from mansio_v1.artifacts import (
    ArtifactContractError,
    ArtifactNotFoundError,
    ArtifactUnauthorizedError,
    LocalCas,
    publish_reference,
)
from mansio_v1.db import connect

CONTENT = b"lifecycle artifact content\n"
OWNER = "agent-1"
READER = "reader-1"
OUTSIDER = "outsider-1"


class Clock:
    def __init__(self, now_ms: int = 1_700_000_000_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


def _set_mtime_ms(path: Path, value_ms: int) -> None:
    ns = value_ms * 1_000_000
    os.utime(path, ns=(ns, ns))


def _publish(cas: LocalCas, content: bytes = CONTENT, **kwargs):
    return cas.publish(
        content,
        media_type="text/plain",
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
        **kwargs,
    )


def _rowsep_count(db_path: Path, table: str) -> int:
    conn = connect(db_path)
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


def test_access_control_and_forged_reference_rejection(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas", clock=Clock())
    ref = _publish(cas, readers=[READER])

    assert cas.resolve(ref, OWNER) == CONTENT
    assert cas.resolve(ref, READER) == CONTENT
    with pytest.raises(ArtifactUnauthorizedError):
        cas.resolve(ref, OUTSIDER)

    forged_producer = publish_reference(
        CONTENT,
        media_type="text/plain",
        uri=ref.uri,
        producer="forger",
        task="task-1",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(forged_producer, "forger")

    forged_task = artifacts.ArtifactRef(
        digest=ref.digest,
        size=ref.size,
        media_type=ref.media_type,
        uri=ref.uri,
        producer=OWNER,
        task="other-task",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(forged_task, OWNER)
    assert cas.resolve(ref, OWNER) == CONTENT


def test_publish_access_conflict_and_idempotent_republish(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas", clock=Clock())
    ref = _publish(cas, readers=["b", "a", "a"])
    assert cas.resolve(ref, "a") == CONTENT
    assert cas.resolve(ref, "b") == CONTENT
    assert _publish(cas, readers=["b", "a"]) == ref
    with pytest.raises(ArtifactContractError, match="already published"):
        _publish(cas, readers=["b"])
    with pytest.raises(ArtifactContractError, match="readers"):
        _publish(cas, readers="not-a-list")

    with pytest.raises(ArtifactContractError, match="caller"):
        cas.resolve(ref, "")
    with pytest.raises(ArtifactContractError, match="caller"):
        cas.unpublish(ref, " ")


def test_unpublish_requires_producer_and_removes_access(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas", clock=Clock())
    ref = _publish(cas, readers=[READER])

    with pytest.raises(ArtifactUnauthorizedError):
        cas.unpublish(ref, READER)
    with pytest.raises(ArtifactUnauthorizedError):
        cas.unpublish(ref, OUTSIDER)

    cas.unpublish(ref, OWNER)
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(ref, OWNER)
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(ref, READER)
    with pytest.raises(ArtifactNotFoundError):
        cas.unpublish(ref, OWNER)
    assert cas.object_path(ref.digest).is_file()

    assert _publish(cas) == ref
    assert cas.resolve(ref, OWNER) == CONTENT


def test_gc_keeps_reachable_objects_and_shared_digest(tmp_path: Path) -> None:
    clock = Clock()
    cas = LocalCas(tmp_path / "cas", clock=clock)
    ref_a = _publish(cas, b"object-a")
    ref_b = _publish(cas, b"object-b")
    shared_owner_1 = _publish(cas, b"shared-object")
    shared_owner_2 = cas.publish(
        b"shared-object",
        media_type="text/plain",
        producer="agent-2",
        task="task-1",
        base_revision="rev-1",
    )
    cas.unpublish(ref_a, OWNER)
    cas.unpublish(shared_owner_1, OWNER)
    for ref in (ref_a, ref_b, shared_owner_1, shared_owner_2):
        _set_mtime_ms(cas.object_path(ref.digest), clock.now_ms - 1_000)

    # Still inside grace: nothing is removed.
    report = cas.gc(grace_ms=5_000)
    assert report.removed_objects == 0
    assert cas.object_path(ref_a.digest).is_file()

    report = cas.gc(grace_ms=1_000)
    assert report.removed_objects == 1
    assert not cas.object_path(ref_a.digest).exists()
    assert cas.resolve(ref_b, OWNER) == b"object-b"
    assert cas.resolve(shared_owner_2, "agent-2") == b"shared-object"


def test_gc_respects_active_resolve_lease(tmp_path: Path, monkeypatch) -> None:
    clock = Clock()
    cas = LocalCas(tmp_path / "cas", clock=clock)
    ref = _publish(cas)
    _set_mtime_ms(cas.object_path(ref.digest), clock.now_ms)
    entered = threading.Event()
    release = threading.Event()
    real_verify = artifacts.verify_content

    def paused_verify(check_ref, content):
        entered.set()
        assert release.wait(timeout=10)
        real_verify(check_ref, content)

    monkeypatch.setattr(artifacts, "verify_content", paused_verify)
    result: list[bytes] = []
    error: list[BaseException] = []

    def reader() -> None:
        try:
            result.append(cas.resolve(ref, OWNER))
        except BaseException as exc:  # pragma: no cover - failure path
            error.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    assert entered.wait(timeout=10)
    cas.unpublish(ref, OWNER)
    report = cas.gc(grace_ms=0)
    assert report.skipped_leased == 1
    assert report.removed_objects == 0
    assert cas.object_path(ref.digest).is_file()
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not error
    assert result == [CONTENT]

    report = cas.gc(grace_ms=0)
    assert report.removed_objects == 1
    assert not cas.object_path(ref.digest).exists()


def test_gc_reclaims_expired_stale_lease(tmp_path: Path) -> None:
    clock = Clock()
    cas = LocalCas(tmp_path / "cas", clock=clock)
    ref = _publish(cas)
    _set_mtime_ms(cas.object_path(ref.digest), clock.now_ms)
    cas.unpublish(ref, OWNER)
    conn = sqlite3.connect(cas.db_path)
    try:
        conn.execute(
            "INSERT INTO artifact_leases "
            "(lease_id, ref_key, digest, holder, expires_at_ms) VALUES (?, ?, ?, ?, ?)",
            ("stale-lease", ref.key(), ref.digest, "crashed-reader", clock.now_ms + 50),
        )
        conn.commit()
    finally:
        conn.close()

    report = cas.gc(grace_ms=0)
    assert report.skipped_leased == 1
    assert report.removed_objects == 0
    clock.advance(51)
    report = cas.gc(grace_ms=0)
    assert report.skipped_leased == 0
    assert report.removed_objects == 1
    assert _rowsep_count(cas.db_path, "artifact_leases") == 0


def test_gc_removes_only_stale_staging_files(tmp_path: Path) -> None:
    clock = Clock()
    cas = LocalCas(tmp_path / "cas", clock=clock)
    stale = cas.tmp_dir / "stage-stale"
    fresh = cas.tmp_dir / "stage-fresh"
    stale.write_bytes(b"partial")
    fresh.write_bytes(b"in-flight")
    _set_mtime_ms(stale, clock.now_ms - 10_000)
    _set_mtime_ms(fresh, clock.now_ms)

    report = cas.gc(grace_ms=1_000)
    assert report.removed_temp_files == 1
    assert not stale.exists()
    assert fresh.is_file()


def test_publish_fsync_failure_after_link_leaves_no_catalog_entry(
    tmp_path: Path, monkeypatch
) -> None:
    clock = Clock()
    cas = LocalCas(tmp_path / "cas", clock=clock)
    digest = artifacts.compute_digest(CONTENT)
    object_path = cas.object_path(digest)
    object_path.parent.mkdir(parents=True, exist_ok=True)
    real_fsync = artifacts._fsync_directory
    failed = False

    def fail_object_dir_fsync(path: Path) -> None:
        nonlocal failed
        if not failed and path == object_path.parent and object_path.exists():
            failed = True
            raise OSError("simulated directory fsync failure")
        real_fsync(path)

    monkeypatch.setattr(artifacts, "_fsync_directory", fail_object_dir_fsync)
    with pytest.raises(OSError, match="simulated directory fsync failure"):
        _publish(cas)
    assert failed
    assert _rowsep_count(cas.db_path, "artifact_refs") == 0
    assert not list(cas.tmp_dir.glob("stage-*"))
    ref = publish_reference(
        CONTENT,
        media_type="text/plain",
        uri=LocalCas.uri_for(digest),
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(ref, OWNER)

    monkeypatch.setattr(artifacts, "_fsync_directory", real_fsync)
    _set_mtime_ms(object_path, clock.now_ms)
    assert cas.gc(grace_ms=0).removed_objects == 1
    assert not object_path.exists()


def test_publish_fsync_failure_before_link_leaves_no_object(
    tmp_path: Path, monkeypatch
) -> None:
    cas = LocalCas(tmp_path / "cas", clock=Clock())
    digest = artifacts.compute_digest(CONTENT)
    object_path = cas.object_path(digest)
    object_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("fsync failed")))
    with pytest.raises(OSError, match="fsync failed"):
        _publish(cas)
    assert not object_path.exists()
    assert not list(cas.tmp_dir.glob("stage-*"))
    assert _rowsep_count(cas.db_path, "artifact_refs") == 0


def test_catalog_and_object_survive_reopen(tmp_path: Path) -> None:
    root = tmp_path / "cas"
    first = LocalCas(root, clock=Clock())
    ref = _publish(first, readers=[READER])

    reopened = LocalCas(root, clock=Clock())
    assert reopened.resolve(ref, READER) == CONTENT
    assert _rowsep_count(reopened.db_path, "artifact_refs") == 1
    assert _rowsep_count(reopened.db_path, "artifact_leases") == 0


def test_cas_directories_and_objects_are_owner_only(tmp_path: Path, monkeypatch) -> None:
    old_umask = os.umask(0)
    link_modes: list[int] = []
    real_link = os.link

    def capture_link(src, dst):
        link_modes.append(stat.S_IMODE(Path(src).stat().st_mode))
        return real_link(src, dst)

    monkeypatch.setattr(artifacts.os, "link", capture_link)
    try:
        cas = LocalCas(tmp_path / "cas", clock=Clock())
        ref = _publish(cas)
    finally:
        os.umask(old_umask)

    object_path = cas.object_path(ref.digest)
    directories = (
        cas.root,
        cas.root / "objects",
        cas.objects_dir,
        object_path.parent,
        cas.tmp_dir,
    )
    for directory in directories:
        mode = stat.S_IMODE(directory.stat().st_mode)
        assert mode == 0o700, (directory, oct(mode))
        assert mode & 0o077 == 0
    object_mode = stat.S_IMODE(object_path.stat().st_mode)
    assert object_mode == 0o400
    assert object_mode & 0o077 == 0
    for db_file in (
        cas.db_path,
        Path(str(cas.db_path) + "-wal"),
        Path(str(cas.db_path) + "-shm"),
    ):
        if db_file.exists():
            db_mode = stat.S_IMODE(db_file.stat().st_mode)
            assert db_mode & 0o077 == 0, (db_file, oct(db_mode))
    assert link_modes
    assert all(mode in (0o400, 0o600) for mode in link_modes)
    assert all(mode & 0o077 == 0 for mode in link_modes)


def test_existing_permissive_cas_permissions_are_tightened(tmp_path: Path) -> None:
    root = tmp_path / "cas"
    cas = LocalCas(root, clock=Clock())
    ref = _publish(cas)
    object_path = cas.object_path(ref.digest)
    directories = (
        root,
        root / "objects",
        cas.objects_dir,
        object_path.parent,
        cas.tmp_dir,
    )
    for directory in directories:
        os.chmod(directory, 0o755)
    os.chmod(object_path, 0o444)

    reopened = LocalCas(root, clock=Clock())
    for directory in directories:
        mode = stat.S_IMODE(directory.stat().st_mode)
        assert mode == 0o700, (directory, oct(mode))
    assert reopened.resolve(ref, OWNER) == CONTENT
    assert stat.S_IMODE(object_path.stat().st_mode) == 0o400
