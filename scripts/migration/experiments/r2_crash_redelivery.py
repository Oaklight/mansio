#!/usr/bin/env python3
"""R2: process-crash redelivery, lease fencing, and stale-worker rejection.

Uses real child processes killed with SIGKILL against a SQLite WAL mailbox
database on node-local ext4. Lease expiry uses the real wall clock with short
millisecond leases; every worker is bounded to a handful of statements.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

WORKER = Path(__file__).resolve().parent / "mailbox_worker.py"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--mailbox-src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--umask", default="000")
    return parser.parse_args()


def _spawn(
    worker: Path,
    mailbox_src: Path,
    db: Path,
    marker: Path,
    mode: str,
    *extra: str,
    umask: str | None = None,
) -> subprocess.Popen:
    argv = [
        sys.executable,
        "-B",
        str(worker),
        "--src",
        str(mailbox_src),
        "--db",
        str(db),
        "--mode",
        mode,
        "--marker",
        str(marker),
        *extra,
    ]
    preexec = None
    if umask is not None:

        def preexec():  # noqa: ANN202
            os.umask(int(umask, 8))

    return subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=common.child_env(mailbox_src),
        preexec_fn=preexec,
    )


def _wait_marker(marker: Path, proc: subprocess.Popen, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if marker.exists():
            return
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(
                f"worker exited early rc={proc.returncode} stdout={out!r} stderr={err!r}"
            )
        time.sleep(0.01)
    proc.kill()
    proc.wait(timeout=5)
    raise AssertionError(f"worker did not write marker {marker} within {timeout_s}s")


def _read_json(path: Path) -> dict:
    import json

    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    args = _parse_args()
    active_root = Path(args.active_root).resolve()
    shared_root = Path(args.shared_root).resolve()
    mailbox_src = Path(args.mailbox_src).resolve()
    common.configure_sources(cas_src=None, mailbox_src=mailbox_src)
    mailbox_mod = common.import_mailbox()
    rec = common.Recorder("r2_crash_redelivery")

    work = Path(tempfile.mkdtemp(prefix="r2-work-", dir=active_root))
    context = {
        "source_commits": common.source_commits(
            mailbox_src=mailbox_src, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [
                __file__,
                Path(__file__).parent / "common.py",
                Path(__file__).parent / "mailbox_worker.py",
            ]
        ),
        "active_root": str(active_root),
        "shared_root": str(shared_root),
        "mailbox_src": str(mailbox_src),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "real_sigkill": True,
    }
    try:

        def case_kill_mid_tx():
            db = work / "mid-tx.db"
            marker = work / "mid-tx.json"
            with mailbox_mod.Mailbox(db) as box:
                box.enqueue("alice", "baseline", message_id="m-base")
            proc = _spawn(
                WORKER,
                mailbox_src,
                db,
                marker,
                "kill_mid_tx",
                "--recipient",
                "alice",
                "--body",
                "uncommitted",
            )
            try:
                _wait_marker(marker, proc)
                os.kill(proc.pid, signal.SIGKILL)
                rc = proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            assert rc == -signal.SIGKILL, rc
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(db) + suffix)
                if path.exists():
                    assert active_root in path.resolve().parents, path
                    assert common.file_mode(path) == 0o600, oct(common.file_mode(path))
            with mailbox_mod.Mailbox(db) as box:
                assert box.get("m-uncommitted") is None
                assert box.get("m-base").body == "baseline"
                box.enqueue("alice", "after-crash", message_id="m-after")
                assert box.get("m-after") is not None
            conn = sqlite3.connect(db)
            try:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                conn.close()
            common.assert_wal_sidecars_local(db, active_root)
            return {
                "killed_rc": rc,
                "uncommitted_absent": True,
                "committed_preserved": True,
                "integrity_check": "ok",
            }

        rec.run("sigkill_mid_transaction_rolls_back", case_kill_mid_tx)

        def case_kill_after_claim_before_ack():
            db = work / "claim-crash.db"
            marker = work / "claim-crash.json"
            with mailbox_mod.Mailbox(db) as box:
                box.enqueue("alice", "hello", message_id="m1")
            proc = _spawn(
                WORKER,
                mailbox_src,
                db,
                marker,
                "claim_then_hang",
                "--recipient",
                "alice",
                "--owner",
                "crashed-worker",
                "--lease-ms",
                "300",
            )
            try:
                _wait_marker(marker, proc)
                killed = _read_json(marker)
                os.kill(proc.pid, signal.SIGKILL)
                rc = proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            assert rc == -signal.SIGKILL, rc
            old = killed["claimed"]
            assert old is not None and old["message_id"] == "m1"
            assert (old["attempt"], old["fence"]) == (1, 1)
            # Sidecars after an unclean kill stay local and owner-only.
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(db) + suffix)
                if path.exists():
                    assert active_root in path.resolve().parents, path
                    assert common.file_mode(path) == 0o600, oct(common.file_mode(path))
            with mailbox_mod.Mailbox(db) as box:
                survived = box.get("m1")
                assert survived.status == "claimed"
                assert survived.claim_owner == "crashed-worker"
                assert survived.attempt == 1 and survived.fence == 1
            time.sleep(0.45)  # lease 300 ms expires on the real clock
            with mailbox_mod.Mailbox(db) as box:
                current = box.claim("alice", "new-worker", lease_ms=1000)
                assert current is not None
                assert (current.message_id, current.attempt, current.fence) == (
                    "m1",
                    2,
                    2,
                )
                assert current.revision == old["revision"] + 2
                acked = box.ack(current, result="done")
                assert acked.status == "acked" and acked.fence == current.fence
                replay = box.ack(current, result="done")
                assert replay.status == "acked"
            # The crashed worker's late ack, replayed in a new process, is fenced.
            late_marker = work / "late-ack.json"
            late = _spawn(
                WORKER,
                mailbox_src,
                db,
                late_marker,
                "ack_from_json",
                "--claim-file",
                str(marker),
            )
            out, err = late.communicate(timeout=20)
            assert late.returncode == 0, (out, err)
            late_result = _read_json(late_marker)
            assert late_result["outcome"] == "StaleFence", late_result
            with mailbox_mod.Mailbox(db) as box:
                final = box.get("m1")
                assert final.status == "acked" and final.fence == 2
            return {
                "killed_rc": rc,
                "pre_crash_state": "claimed",
                "takeover_attempt_fence": [2, 2],
                "takeover_revision_delta": 2,
                "late_ack": late_result,
                "idempotent_ack_replay": True,
            }

        rec.run(
            "sigkill_after_claim_redelivery_and_stale_ack",
            case_kill_after_claim_before_ack,
        )

        def case_idempotent_ack_past_lease():
            db = work / "ack-past-lease.db"
            marker = work / "ack-past-lease.json"
            with mailbox_mod.Mailbox(db) as box:
                box.enqueue("alice", "hello", message_id="m1")
            proc = _spawn(
                WORKER,
                mailbox_src,
                db,
                marker,
                "ack_then_replay_past_lease",
                "--recipient",
                "alice",
                "--owner",
                "w1",
                "--lease-ms",
                "150",
            )
            out, err = proc.communicate(timeout=20)
            assert proc.returncode == 0, (out, err)
            result = _read_json(marker)
            assert result["first_status"] == "acked"
            assert result["replay_status"] == "acked"
            return result

        rec.run(
            "idempotent_ack_replay_after_lease_expiry", case_idempotent_ack_past_lease
        )

        def case_concurrent_process_first_open():
            db = work / "open-race.db"
            n = 6
            procs = []
            markers = []
            for i in range(n):
                marker = work / f"open-race-{i}.json"
                markers.append(marker)
                procs.append(
                    _spawn(
                        WORKER,
                        mailbox_src,
                        db,
                        marker,
                        "open_race",
                        "--recipient",
                        "alice",
                        "--body",
                        f"body-{i}",
                        "--message-id",
                        f"m-{i}",
                        umask=args.umask,
                    )
                )
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, (out, err)
            for marker in markers:
                assert _read_json(marker)["outcome"] == "ok"
            with mailbox_mod.Mailbox(db) as box:
                assert len(box.list_messages()) == n
            conn = sqlite3.connect(db)
            try:
                assert (
                    conn.execute("SELECT COUNT(*) FROM mailbox_meta").fetchone()[0] == 1
                )
                assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
            finally:
                conn.close()
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(db) + suffix)
                if path.exists():
                    assert common.file_mode(path) == 0o600, (
                        path,
                        oct(common.file_mode(path)),
                    )
            assert common.file_mode(work) == 0o700
            return {
                "processes": n,
                "meta_rows": 1,
                "user_version": 0,
                "mode": "0o600",
                "umask": args.umask,
                "messages": n,
            }

        rec.run(
            f"concurrent_process_fresh_open_umask{args.umask}",
            case_concurrent_process_first_open,
        )

        def case_concurrent_process_claims_single_flight():
            db = work / "claim-race.db"
            with mailbox_mod.Mailbox(db) as box:
                for i in range(12):
                    box.enqueue("alice", f"body-{i}", message_id=f"m-{i}")
            n = 6
            procs = []
            markers = []
            for i in range(n):
                marker = work / f"claim-race-{i}.json"
                markers.append(marker)
                procs.append(
                    _spawn(
                        WORKER,
                        mailbox_src,
                        db,
                        marker,
                        "claim_ack_batch",
                        "--recipient",
                        "alice",
                        "--owner",
                        f"w-{i}",
                        "--count",
                        "12",
                        "--lease-ms",
                        "5000",
                    )
                )
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, (out, err)
            per_worker = [_read_json(m)["acked"] for m in markers]
            assert sum(per_worker) == 12, per_worker
            with mailbox_mod.Mailbox(db) as box:
                msgs = box.list_messages()
                assert len(msgs) == 12
                assert all(m.status == "acked" and m.attempt == 1 for m in msgs)
            return {
                "processes": n,
                "messages": 12,
                "acked_total": sum(per_worker),
                "per_worker": per_worker,
                "attempt_all_one": True,
            }

        rec.run(
            "concurrent_process_claim_ack_single_flight",
            case_concurrent_process_claims_single_flight,
        )

        def case_no_sqlite_files_under_shared():
            hits = common.find_sqlite_artifacts_under(shared_root)
            assert hits == [], hits
            return {"sqlite_sidecars_under_shared_root": hits}

        rec.run("no_sqlite_files_under_shared_root", case_no_sqlite_files_under_shared)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return rec.write(args.out, extra=context)


if __name__ == "__main__":
    raise SystemExit(main())
