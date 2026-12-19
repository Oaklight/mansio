#!/usr/bin/env python3
"""R0: bounded functional correctness of the v1 core on the lambda10 layout.

Checks artifact lifecycle (PR #595) with object bytes on the NFSv4 shared root
and SQLite catalog on node-local ext4, mailbox state machine and fencing
(PR #594) on node-local ext4, their shared-database namespacing, and the
storage-layout invariants (no SQLite/WAL files under the shared root, 0700
roots, 0600 files). Every case is a tiny functional check, not a benchmark.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


class Clock:
    """Fixed integer-millisecond clock with manual advance."""

    def __init__(self, now_ms: int = 1_700_000_000_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


def _set_mtime_ms(path: Path, value_ms: int) -> None:
    ns = value_ms * 1_000_000
    os.utime(path, ns=(ns, ns))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--cas-src", required=True)
    parser.add_argument("--mailbox-src", required=True)
    parser.add_argument("--out", required=True)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    shared_root = Path(args.shared_root).resolve()
    active_root = Path(args.active_root).resolve()
    common.configure_sources(cas_src=args.cas_src, mailbox_src=args.mailbox_src)
    artifacts = common.import_artifacts()
    mailbox_mod = common.import_mailbox()

    artifacts_dir = shared_root / "artifacts"
    rec = common.Recorder("r0_local_correctness")
    context: dict[str, object] = {
        "shared_root": str(shared_root),
        "source_commits": common.source_commits(
            cas_src=args.cas_src, mailbox_src=args.mailbox_src, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [__file__, Path(__file__).parent / "common.py"]
        ),
        "active_root": str(active_root),
        "cas_src": str(Path(args.cas_src).resolve()),
        "mailbox_src": str(Path(args.mailbox_src).resolve()),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
    }

    work = Path(tempfile.mkdtemp(prefix="r0-work-", dir=active_root))
    cas_root = Path(tempfile.mkdtemp(prefix="r0-cas-", dir=artifacts_dir))
    try:
        # -- layout invariants -------------------------------------------------
        def case_layout():
            shared_fs = os.popen(f"findmnt -no FSTYPE -T {shared_root}").read().strip()
            active_fs = os.popen(f"findmnt -no FSTYPE -T {active_root}").read().strip()
            assert shared_fs in ("nfs", "nfs4"), shared_fs
            assert active_fs == "ext4", active_fs
            assert os.stat(shared_root).st_dev != os.stat(active_root).st_dev
            for path in (shared_root, artifacts_dir, active_root):
                mode = common.file_mode(path)
                assert mode & 0o077 == 0, f"{path} mode {oct(mode)} is not owner-only"
            return {
                "shared_fs": shared_fs,
                "active_fs": active_fs,
                "shared_mode": oct(common.file_mode(shared_root)),
                "active_mode": oct(common.file_mode(active_root)),
            }

        rec.run("layout_filesystems_and_permissions", case_layout)

        # -- artifact lifecycle on NFS objects + ext4 catalog -------------------
        content = b"mansio lambda10 r0 artifact payload\n"
        owner, reader, outsider = "producer-r0", "reader-r0", "outsider-r0"
        cas_db = work / "cas-shared.db"
        clock = Clock()

        def case_publish_resolve():
            cas = artifacts.LocalCas(cas_root, db_path=cas_db, clock=clock)
            ref = cas.publish(
                content,
                media_type="text/plain",
                producer=owner,
                task="r0-task",
                base_revision="r1",
                readers=(reader,),
            )
            obj = cas.object_path(ref.digest)
            assert cas_root in obj.resolve().parents, obj
            assert cas.resolve(ref, owner) == content
            assert cas.resolve(ref, reader) == content
            assert (
                ref.to_json()
                == artifacts.ArtifactRef.from_json(ref.to_json()).to_json()
            )
            common.assert_wal_sidecars_local(cas_db, active_root)
            obj_mode = common.file_mode(obj)
            # Object must be owner-only and read-only; PR #595 changed the
            # exact value from 0o444 to 0o400, so assert the semantics.
            assert obj_mode & 0o077 == 0, oct(obj_mode)
            assert obj_mode & 0o222 == 0, oct(obj_mode)
            context["publisher_ref_uri"] = ref.uri
            return {
                "object_under_shared_root": True,
                "catalog_under_active_root": True,
                "object_mode": oct(obj_mode),
            }

        rec.run("artifact_publish_resolve_and_modes", case_publish_resolve)

        def case_access_control():
            cas = artifacts.LocalCas(cas_root, db_path=cas_db, clock=clock)
            ref = artifacts.LocalCas(cas_root, db_path=cas_db, clock=clock).publish(
                content,
                media_type="text/plain",
                producer=owner,
                task="r0-task",
                base_revision="r1",
                readers=(reader,),
            )
            try:
                cas.resolve(ref, outsider)
                raise AssertionError("outsider resolved artifact")
            except artifacts.ArtifactUnauthorizedError:
                pass
            forged = artifacts.publish_reference(
                content,
                media_type="text/plain",
                uri=ref.uri,
                producer="forger",
                task="r0-task",
                base_revision="r1",
            )
            try:
                cas.resolve(forged, "forger")
                raise AssertionError("forged reference resolved")
            except artifacts.ArtifactNotFoundError:
                pass
            try:
                cas.unpublish(ref, reader)
                raise AssertionError("reader unpublished artifact")
            except artifacts.ArtifactUnauthorizedError:
                pass
            assert cas.resolve(ref, reader) == content
            return {
                "outsider": "unauthorized",
                "forged": "not_found",
                "reader_unpublish": "unauthorized",
            }

        rec.run("artifact_access_control", case_access_control)

        def case_integrity_and_reopen():
            cas = artifacts.LocalCas(cas_root, db_path=cas_db, clock=clock)
            ref = cas.publish(
                content,
                media_type="text/plain",
                producer=owner,
                task="r0-task",
                base_revision="r1",
                readers=(reader,),
            )
            reopened = artifacts.LocalCas(cas_root, db_path=cas_db, clock=clock)
            assert reopened.resolve(ref, reader) == content
            obj = reopened.object_path(ref.digest)
            original_mode = common.file_mode(obj)
            obj.chmod(0o644)
            try:
                tampered = content.replace(b"r0", b"r1")
                assert len(tampered) == len(content)
                obj.write_bytes(tampered)
                try:
                    reopened.resolve(ref, owner)
                    raise AssertionError("tampered object resolved")
                except artifacts.ArtifactIntegrityError:
                    pass
                try:
                    reopened.publish(
                        content,
                        media_type="text/plain",
                        producer=owner,
                        task="r0-task",
                        base_revision="r1",
                        readers=(reader,),
                    )
                    raise AssertionError("publish overwrote tampered object")
                except artifacts.ArtifactIntegrityError:
                    pass
                assert obj.read_bytes() == tampered
            finally:
                obj.chmod(0o600)
                obj.write_bytes(content)
                obj.chmod(original_mode)
            assert reopened.resolve(ref, owner) == content
            return {
                "tamper": "integrity_error",
                "republish_tampered": "integrity_error",
            }

        rec.run("artifact_integrity_and_reopen", case_integrity_and_reopen)

        def case_gc_lifecycle():
            gc_work = Path(tempfile.mkdtemp(prefix="r0-gc-", dir=active_root))
            gc_root = Path(tempfile.mkdtemp(prefix="r0-gc-cas-", dir=artifacts_dir))
            try:
                gc_clock = Clock()
                cas = artifacts.LocalCas(
                    gc_root, db_path=gc_work / "cas.db", clock=gc_clock
                )
                keep = cas.publish(
                    b"keep-object",
                    media_type="text/plain",
                    producer=owner,
                    task="t",
                    base_revision="r",
                )
                drop = cas.publish(
                    b"drop-object",
                    media_type="text/plain",
                    producer=owner,
                    task="t",
                    base_revision="r",
                )
                leased = cas.publish(
                    b"leased-object",
                    media_type="text/plain",
                    producer=owner,
                    task="t",
                    base_revision="r",
                )
                shared_a = cas.publish(
                    b"shared-object",
                    media_type="text/plain",
                    producer=owner,
                    task="t",
                    base_revision="r",
                )
                shared_b = cas.publish(
                    b"shared-object",
                    media_type="text/plain",
                    producer="other",
                    task="t",
                    base_revision="r",
                )
                cas.unpublish(drop, owner)
                cas.unpublish(leased, owner)
                cas.unpublish(shared_a, owner)
                for ref in (keep, drop, leased, shared_a, shared_b):
                    _set_mtime_ms(cas.object_path(ref.digest), gc_clock.now_ms - 1_000)
                conn = sqlite3.connect(gc_work / "cas.db")
                try:
                    conn.execute(
                        "INSERT INTO artifact_leases (lease_id, ref_key, digest, holder, "
                        "expires_at_ms) VALUES (?, ?, ?, ?, ?)",
                        (
                            "lease-r0",
                            leased.key(),
                            leased.digest,
                            reader,
                            gc_clock.now_ms + 50,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
                stale = cas.tmp_dir / "stage-stale"
                fresh = cas.tmp_dir / "stage-fresh"
                stale.write_bytes(b"partial")
                fresh.write_bytes(b"in-flight")
                _set_mtime_ms(stale, gc_clock.now_ms - 10_000)
                _set_mtime_ms(fresh, gc_clock.now_ms)
                first = cas.gc(grace_ms=1_000)
                assert first.removed_objects == 1, first
                assert first.skipped_leased == 1, first
                assert first.removed_temp_files == 1, first
                assert cas.object_path(keep.digest).is_file()
                assert not cas.object_path(drop.digest).exists()
                assert cas.object_path(leased.digest).is_file()
                assert cas.object_path(shared_b.digest).is_file()
                assert fresh.is_file() and not stale.exists()
                gc_clock.advance(51)
                second = cas.gc(grace_ms=0)
                assert second.removed_objects == 1, second
                assert not cas.object_path(leased.digest).exists()
                assert cas.resolve(keep, owner) == b"keep-object"
                assert cas.resolve(shared_b, "other") == b"shared-object"
                return {
                    "first": {
                        "removed_objects": first.removed_objects,
                        "removed_temp_files": first.removed_temp_files,
                        "skipped_leased": first.skipped_leased,
                    },
                    "second": {
                        "removed_objects": second.removed_objects,
                        "removed_temp_files": second.removed_temp_files,
                        "skipped_leased": second.skipped_leased,
                    },
                }
            finally:
                shutil.rmtree(gc_work, ignore_errors=True)
                shutil.rmtree(gc_root, ignore_errors=True)

        rec.run("artifact_gc_grace_lease_staging", case_gc_lifecycle)

        def case_artifact_fsync_failure():
            fsync_work = Path(tempfile.mkdtemp(prefix="r0-fsync-", dir=active_root))
            fsync_root = Path(
                tempfile.mkdtemp(prefix="r0-fsync-cas-", dir=artifacts_dir)
            )
            try:
                payload = b"fsync failure payload\n"
                digest = artifacts.compute_digest(payload)
                real_fsync_dir = artifacts._fsync_directory
                real_os_fsync = os.fsync
                before = artifacts.LocalCas(
                    fsync_root, db_path=fsync_work / "cas.db", clock=Clock()
                )
                obj = before.object_path(digest)
                obj.parent.mkdir(parents=True, exist_ok=True)
                failed = {"flag": False}

                def fail_after_link(path: Path) -> None:
                    if not failed["flag"] and path == obj.parent and obj.exists():
                        failed["flag"] = True
                        raise OSError("simulated directory fsync failure")
                    real_fsync_dir(path)

                artifacts._fsync_directory = fail_after_link
                try:
                    try:
                        before.publish(
                            payload,
                            media_type="text/plain",
                            producer=owner,
                            task="t",
                            base_revision="r",
                        )
                        raise AssertionError("publish did not raise")
                    except OSError as exc:
                        assert "simulated directory fsync failure" in str(exc)
                finally:
                    artifacts._fsync_directory = real_fsync_dir
                assert failed["flag"]
                assert (
                    common.sql_scalar(
                        fsync_work / "cas.db", "SELECT COUNT(*) FROM artifact_refs"
                    )
                    == 0
                )
                assert not list(before.tmp_dir.glob("stage-*"))

                artifacts._fsync_directory = lambda path: None
                os.fsync = lambda fd: (_ for _ in ()).throw(OSError("fsync failed"))
                try:
                    try:
                        before.publish(
                            b"before-link payload",
                            media_type="text/plain",
                            producer=owner,
                            task="t",
                            base_revision="r",
                        )
                        raise AssertionError("publish did not raise before link")
                    except OSError as exc:
                        assert "fsync failed" in str(exc)
                finally:
                    artifacts._fsync_directory = real_fsync_dir
                    os.fsync = real_os_fsync
                assert not list(before.tmp_dir.glob("stage-*"))
                assert (
                    common.sql_scalar(
                        fsync_work / "cas.db", "SELECT COUNT(*) FROM artifact_refs"
                    )
                    == 0
                )
                orphans = [p for p in before.objects_dir.rglob("*") if p.is_file()]
                _set_mtime_ms(obj, Clock().now_ms)
                report = before.gc(grace_ms=0)
                assert report.removed_objects == len(orphans), (report, orphans)
                return {
                    "after_link_orphans_reclaimed": len(orphans),
                    "before_link_left_object": False,
                }
            finally:
                shutil.rmtree(fsync_work, ignore_errors=True)
                shutil.rmtree(fsync_root, ignore_errors=True)

        rec.run("artifact_fsync_failure_modes", case_artifact_fsync_failure)

        # -- mailbox state machine on local ext4 -------------------------------
        def _fresh_box(name: str, **kwargs):
            db = work / name
            clk = Clock()
            return mailbox_mod.Mailbox(db, clock=clk, **kwargs), db, clk

        def case_mailbox_lifecycle():
            box, db, clk = _fresh_box("mb-lifecycle.db")
            try:
                msg1 = box.enqueue("alice", "hello", sender="bob", message_id="m1")
                assert msg1.revision == 1 and msg1.status == "pending"
                assert (
                    box.enqueue("alice", "hello", sender="bob", message_id="m1") == msg1
                )
                try:
                    box.enqueue("alice", "different", sender="bob", message_id="m1")
                    raise AssertionError("IdConflict not raised")
                except mailbox_mod.IdConflict:
                    pass
                box.enqueue("alice", "second", message_id="m2")
                box.enqueue("bob", "bob-only", message_id="mb")
                first = box.claim("alice", "w1", lease_ms=100)
                assert (
                    first.message_id == "m1" and first.attempt == 1 and first.fence == 1
                )
                clk.advance(40)
                renewed = box.renew(first, lease_ms=500)
                assert renewed.revision == first.revision + 1
                assert renewed.lease_until_ms == clk.now_ms + 500
                try:
                    box.ack(first)
                    raise AssertionError("pre-renew ack not rejected")
                except mailbox_mod.RevisionConflict:
                    pass
                try:
                    box.renew(first, lease_ms=100)
                    raise AssertionError("pre-renew renew not rejected")
                except mailbox_mod.RevisionConflict:
                    pass
                acked = box.ack(renewed, result="done")
                assert acked.status == "acked" and acked.result == "done"
                clk.advance(10_000)
                replay = box.ack(renewed, result="done")
                assert replay.status == "acked"
                assert box.claim("bob", "wb", lease_ms=100).message_id == "mb"
                common.assert_wal_sidecars_local(db, active_root)
                return {
                    "renew_revision": renewed.revision,
                    "idempotent_ack_past_lease": True,
                    "fifo_first": "m1",
                }
            finally:
                box.close()

        rec.run("mailbox_lifecycle_idempotency_fifo", case_mailbox_lifecycle)

        def case_mailbox_lease_boundary_and_fencing():
            box, db, clk = _fresh_box("mb-lease.db")
            try:
                box.enqueue("alice", "hello", message_id="m1")
                stale = box.claim("alice", "worker-a", lease_ms=100)
                clk.advance(99)
                busy = box.renew(stale, lease_ms=100)
                assert busy.revision == stale.revision + 1
                # A live worker can still ack just before the renewed deadline.
                clk.advance(99)
                box.enqueue("alice", "two", message_id="m2")
                live = box.claim("alice", "worker-live", lease_ms=100)
                assert live is not None and live.message_id == "m2"
                clk.advance(99)
                assert box.ack(live).status == "acked"

                # Exact boundary now == lease_until_ms expires the lease.
                stale2 = box.claim("alice", "worker-a2", lease_ms=100)
                assert stale2 is not None and stale2.message_id == "m1"
                before2 = box.get("m1")
                clk.advance(100)
                try:
                    box.ack(stale2)
                    raise AssertionError("ack at expiry boundary not fenced")
                except mailbox_mod.StaleFence as exc:
                    assert exc.reason == "lease_expired", exc.reason
                assert box.get("m1") == before2
                try:
                    box.renew(stale2, lease_ms=100)
                    raise AssertionError("renew at expiry boundary not fenced")
                except mailbox_mod.StaleFence as exc:
                    assert exc.reason == "lease_expired"
                current = box.claim("alice", "worker-b", lease_ms=100)
                assert current.message_id == "m1"
                assert (current.attempt, current.fence) == (
                    stale2.attempt + 1,
                    stale2.fence + 1,
                )
                assert current.revision == stale2.revision + 2
                try:
                    box.ack(stale2)
                    raise AssertionError("stale fence accepted")
                except mailbox_mod.StaleFence as exc:
                    assert exc.reason == "fenced"
                acked = box.ack(current)
                assert acked.status == "acked" and acked.fence == current.fence
                return {
                    "renew_extends_lease": True,
                    "boundary_ack_reason": "lease_expired",
                    "takeover_attempt_fence": [current.attempt, current.fence],
                    "stale_ack_reason": "fenced",
                }
            finally:
                box.close()

        rec.run(
            "mailbox_lease_boundary_and_fencing",
            case_mailbox_lease_boundary_and_fencing,
        )

        def case_mailbox_supersede_and_same_owner():
            box, db, clk = _fresh_box("mb-supersede.db")
            try:
                box.enqueue("alice", "old", message_id="m1")
                claim = box.claim("alice", "worker-a", lease_ms=100)
                try:
                    box.supersede("m1", "new", expected_revision=1)
                    raise AssertionError("wrong revision accepted")
                except mailbox_mod.RevisionConflict:
                    pass
                updated = box.supersede("m1", "new", expected_revision=claim.revision)
                assert (updated.body, updated.status, updated.attempt) == (
                    "new",
                    "pending",
                    0,
                )
                assert updated.revision == claim.revision + 1
                assert updated.fence == claim.fence + 1
                try:
                    box.ack(claim)
                    raise AssertionError("superseded claim accepted")
                except mailbox_mod.StaleFence:
                    pass
                same = box.claim("alice", "worker-a", lease_ms=100)
                assert (same.body, same.attempt, same.fence) == (
                    "new",
                    1,
                    claim.fence + 2,
                )
                clk.advance(100)
                takeover = box.claim("alice", "worker-a", lease_ms=100)
                assert takeover.fence == same.fence + 1 and takeover.attempt == 2
                try:
                    box.ack(same)
                    raise AssertionError("same-owner stale claim accepted")
                except mailbox_mod.StaleFence as exc:
                    assert exc.reason == "fenced"
                box.ack(takeover)
                try:
                    box.supersede(
                        "m1", "again", expected_revision=takeover.revision + 1
                    )
                    raise AssertionError("terminal supersede accepted")
                except mailbox_mod.InvalidTransition:
                    pass
                return {
                    "supersede_revision_fence_attempt_reset": True,
                    "same_owner_takeover_fenced": True,
                    "terminal_rejected": True,
                }
            finally:
                box.close()

        rec.run(
            "mailbox_supersede_and_same_owner_takeover",
            case_mailbox_supersede_and_same_owner,
        )

        def case_mailbox_dead_letter_and_recovery():
            clk = Clock()
            with mailbox_mod.Mailbox(
                work / "mb-dead2.db", clock=clk, max_attempts=2
            ) as b2:
                b2.enqueue("alice", "a", message_id="ma")
                b2.enqueue("bob", "b", message_id="mb")
                ca = b2.claim("alice", "wa", lease_ms=50)
                cb = b2.claim("bob", "wb", lease_ms=500)
                assert ca is not None and cb is not None
                clk.advance(50)
                scoped = b2.recover_expired(recipient="alice")
                assert (scoped.requeued, scoped.dead) == (1, 0)
                assert b2.get("ma").status == "pending"
                assert b2.get("mb").status == "claimed"
                second = b2.claim("alice", "wa2", lease_ms=50)
                assert second is not None and (second.attempt, second.fence) == (2, 2)
                clk.advance(50)
                report = b2.recover_expired()
                assert (report.requeued, report.dead) == (0, 1), report
                assert b2.get("ma").status == "dead"
                assert b2.claim("alice", "wa3", lease_ms=50) is None
                assert b2.recover_expired() == type(report)(0, 0)
                try:
                    b2.ack(second)
                    raise AssertionError("dead claim acked")
                except mailbox_mod.StaleFence:
                    pass
            clk1 = Clock()
            with mailbox_mod.Mailbox(
                work / "mb-dead3.db", clock=clk1, max_attempts=1
            ) as b3:
                b3.enqueue("alice", "x", message_id="m1")
                c = b3.claim("alice", "w1", lease_ms=10)
                assert c is not None
                clk1.advance(10)
                rep = b3.recover_expired()
                assert (rep.requeued, rep.dead) == (0, 1)
                assert b3.get("m1").status == "dead"
                assert b3.claim("alice", "w2", lease_ms=10) is None
            return {
                "max_attempts_2_dead": True,
                "scoped_recovery": True,
                "recovery_idempotent": True,
                "max_attempts_1_dead": True,
            }

        rec.run(
            "mailbox_dead_letter_and_recovery", case_mailbox_dead_letter_and_recovery
        )

        # -- shared database namespacing on local ext4 -------------------------
        def case_shared_db_order_and_preservation():
            results = []
            for order in ("cas_first", "mailbox_first"):
                db = work / f"shared-{order}.db"
                raw = sqlite3.connect(db)
                try:
                    raw.execute("PRAGMA journal_mode = WAL")
                    raw.execute("PRAGMA user_version = 7")
                    raw.execute(
                        "CREATE TABLE foreign_table (id INTEGER PRIMARY KEY, note TEXT)"
                    )
                    raw.execute("INSERT INTO foreign_table VALUES (1, 'keep')")
                    raw.commit()
                finally:
                    raw.close()
                os.chmod(db, 0o644)
                cas = artifacts.LocalCas(cas_root, db_path=db, clock=Clock())
                if order == "cas_first":
                    ref = cas.publish(
                        content,
                        media_type="text/plain",
                        producer=owner,
                        task="t",
                        base_revision="r",
                        readers=(reader,),
                    )
                    with mailbox_mod.Mailbox(db, clock=Clock()) as box:
                        box.enqueue("alice", "hello", message_id="m1")
                        claim = box.claim("alice", "w", lease_ms=100)
                        assert claim is not None
                        box.ack(claim, result="ok")
                        assert box.get("m1").status == "acked"
                    assert cas.resolve(ref, reader) == content
                else:
                    with mailbox_mod.Mailbox(db, clock=Clock()) as box:
                        box.enqueue("alice", "hello", message_id="m1")
                    ref = cas.publish(
                        content,
                        media_type="text/plain",
                        producer=owner,
                        task="t",
                        base_revision="r",
                        readers=(reader,),
                    )
                    with mailbox_mod.Mailbox(db, clock=Clock()) as box:
                        claim = box.claim("alice", "w", lease_ms=100)
                        assert claim is not None
                        box.ack(claim, result="ok")
                    assert cas.resolve(ref, reader) == content
                common.assert_wal_sidecars_local(db, active_root)
                conn = sqlite3.connect(db)
                try:
                    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
                    assert conn.execute(
                        "SELECT note FROM foreign_table"
                    ).fetchall() == [("keep",)]
                    tables = {
                        r[0]
                        for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    assert {
                        "artifact_meta",
                        "artifact_refs",
                        "artifact_leases",
                        "mailbox_meta",
                        "mailbox_messages",
                    } <= tables
                    assert conn.execute(
                        "SELECT value FROM artifact_meta WHERE key='schema_version'"
                    ).fetchone()[0] == str(artifacts.ARTIFACT_DB_SCHEMA_VERSION)
                    assert conn.execute(
                        "SELECT value FROM mailbox_meta WHERE key='schema_version'"
                    ).fetchone()[0] == str(mailbox_mod.MAILBOX_SCHEMA_VERSION)
                finally:
                    conn.close()
                assert common.file_mode(db) == 0o600
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(db) + suffix)
                    if sidecar.exists():
                        assert common.file_mode(sidecar) == 0o600
                results.append({"order": order, "user_version": 7, "mode": "0600"})
            return {"orders": results}

        rec.run(
            "shared_db_open_order_and_preservation",
            case_shared_db_order_and_preservation,
        )

        def case_schema_rejection():
            outcomes = {}
            # mailbox schema v2 rejected, no downgrade
            db = work / "reject-mb-v2.db"
            with mailbox_mod.Mailbox(db, clock=Clock()) as box:
                box.enqueue("alice", "keep", message_id="m1")
            conn = sqlite3.connect(db)
            try:
                conn.execute("PRAGMA user_version = 9")
                conn.execute(
                    "UPDATE mailbox_meta SET value='2' WHERE key='schema_version'"
                )
                conn.commit()
            finally:
                conn.close()
            try:
                mailbox_mod.Mailbox(db, clock=Clock())
                raise AssertionError("mailbox v2 accepted")
            except mailbox_mod.SchemaVersionError as exc:
                assert (exc.expected, exc.actual) == (
                    mailbox_mod.MAILBOX_SCHEMA_VERSION,
                    2,
                )
            conn = sqlite3.connect(db)
            try:
                assert (
                    conn.execute(
                        "SELECT value FROM mailbox_meta WHERE key='schema_version'"
                    ).fetchone()[0]
                    == "2"
                )
                assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
                assert (
                    conn.execute("SELECT COUNT(*) FROM mailbox_messages").fetchone()[0]
                    == 1
                )
            finally:
                conn.close()
            outcomes["mailbox_v2_rejected"] = True

            # unversioned mailbox table rejected
            db = work / "reject-mb-unversioned.db"
            conn = sqlite3.connect(db)
            try:
                conn.execute(
                    "CREATE TABLE mailbox_messages (id TEXT PRIMARY KEY, legacy TEXT)"
                )
                conn.execute("INSERT INTO mailbox_messages VALUES ('legacy', 'keep')")
                conn.commit()
            finally:
                conn.close()
            try:
                mailbox_mod.Mailbox(db, clock=Clock())
                raise AssertionError("unversioned mailbox table adopted")
            except mailbox_mod.SchemaMismatch:
                pass
            assert common.sql_scalar(db, "SELECT COUNT(*) FROM mailbox_messages") == 1
            assert (
                common.sql_scalar(
                    db, "SELECT COUNT(*) FROM sqlite_master WHERE name='mailbox_meta'"
                )
                == 0
            )
            outcomes["unversioned_mailbox_table_rejected"] = True

            # artifact tables without meta rejected, not overwritten
            db = work / "reject-cas-unversioned.db"
            conn = sqlite3.connect(db)
            try:
                conn.execute("CREATE TABLE artifact_refs (id TEXT PRIMARY KEY)")
                conn.execute("INSERT INTO artifact_refs VALUES ('keep-me')")
                conn.commit()
            finally:
                conn.close()
            try:
                artifacts.LocalCas(cas_root, db_path=db, clock=Clock())
                raise AssertionError("unversioned artifact table adopted")
            except artifacts.ArtifactSchemaMismatchError:
                pass
            assert common.sql_scalar(db, "SELECT id FROM artifact_refs") == "keep-me"
            outcomes["unversioned_artifact_table_rejected"] = True

            # newer artifact schema rejected
            db = work / "reject-cas-v2.db"
            artifacts.LocalCas(cas_root, db_path=db, clock=Clock())
            conn = sqlite3.connect(db)
            try:
                conn.execute("PRAGMA user_version = 9")
                conn.execute(
                    "UPDATE artifact_meta SET value='2' WHERE key='schema_version'"
                )
                conn.commit()
            finally:
                conn.close()
            try:
                artifacts.LocalCas(cas_root, db_path=db, clock=Clock())
                raise AssertionError("artifact v2 accepted")
            except artifacts.ArtifactSchemaVersionError:
                pass
            assert common.sql_scalar(db, "SELECT value FROM artifact_meta") == "2"
            assert common.sql_scalar(db, "PRAGMA user_version") == 9
            outcomes["artifact_v2_rejected"] = True
            return outcomes

        rec.run("schema_version_mismatch_rejection", case_schema_rejection)

        def case_permissions_and_parent():
            parent = work / "perm-parent"
            parent.mkdir(mode=0o755)
            os.chmod(parent, 0o755)
            db = parent / "perm.db"
            prev_umask = os.umask(0o000)
            try:
                with mailbox_mod.Mailbox(db, clock=Clock()) as box:
                    box.enqueue("alice", "secret", message_id="m1")
                    claim = box.claim("alice", "w", lease_ms=1000)
                    assert claim is not None
                    for suffix in ("", "-wal", "-shm"):
                        path = Path(str(db) + suffix)
                        assert path.exists(), path
                        assert common.file_mode(path) == 0o600, oct(
                            common.file_mode(path)
                        )
            finally:
                os.umask(prev_umask)
            assert common.file_mode(parent) == 0o755, "parent dir mode was changed"
            # loose pre-created file and live sidecars tightened
            loose = parent / "loose.db"
            loose.touch()
            os.chmod(loose, 0o644)
            with mailbox_mod.Mailbox(loose, clock=Clock()) as box:
                box.enqueue("alice", "x", message_id="m1")
                assert common.file_mode(loose) == 0o600
            return {
                "umask000_modes": "0600",
                "parent_mode_preserved": "0755",
                "loose_file_tightened": True,
            }

        rec.run("permissions_umask_and_parent", case_permissions_and_parent)

        def case_no_sqlite_under_shared():
            hits = common.find_sqlite_artifacts_under(artifacts_dir)
            # The only files under artifacts should be CAS payloads (no .db,
            # no -wal/-shm/-journal). None of our activity writes SQLite here.
            assert hits == [], hits
            return {"sqlite_sidecars_under_shared_root": hits}

        rec.run("no_sqlite_files_under_shared_root", case_no_sqlite_under_shared)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(cas_root, ignore_errors=True)

    return rec.write(args.out, extra=context)


if __name__ == "__main__":
    raise SystemExit(main())
