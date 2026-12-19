#!/usr/bin/env python3
"""R3: tiny multi-process coordination patterns and process-count scaling.

Every cell uses a fixed, tiny number of processes and messages on a
node-local ext4 SQLite WAL database. This verifies single-flight delivery,
per-recipient isolation, crash takeover under competing consumers, and
supersede/claim races as process count grows. It is not a sustained load or
throughput benchmark and runs only bounded fixed work.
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
    parser.add_argument("--messages", type=int, default=24)
    return parser.parse_args()


def _spawn(
    mailbox_src: Path, db: Path, marker: Path, mode: str, *extra: str
) -> subprocess.Popen:
    argv = [
        sys.executable,
        "-B",
        str(WORKER),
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
    return subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=common.child_env(mailbox_src),
    )


def _read_json(path: Path) -> dict:
    import json

    return json.loads(path.read_text(encoding="utf-8"))


def _wait_marker(marker: Path, proc: subprocess.Popen, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if marker.exists():
            return
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(
                f"worker exited early rc={proc.returncode} out={out!r} err={err!r}"
            )
        time.sleep(0.01)
    proc.kill()
    proc.wait(timeout=5)
    raise AssertionError(f"marker not written: {marker}")


def main() -> int:
    args = _parse_args()
    active_root = Path(args.active_root).resolve()
    shared_root = Path(args.shared_root).resolve()
    mailbox_src = Path(args.mailbox_src).resolve()
    common.configure_sources(cas_src=None, mailbox_src=mailbox_src)
    mailbox_mod = common.import_mailbox()
    rec = common.Recorder("r3_coordination_patterns")

    work = Path(tempfile.mkdtemp(prefix="r3-work-", dir=active_root))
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
        "messages_per_cell": args.messages,
        "bounded_fixed_work_only": True,
    }
    try:

        def case_scaling_single_flight():
            rows = []
            for consumers in (1, 2, 4, 8):
                db = work / f"scale-{consumers}.db"
                with mailbox_mod.Mailbox(db) as box:
                    for i in range(args.messages):
                        box.enqueue("alice", f"body-{i}", message_id=f"m-{i}")
                procs = []
                markers = []
                start_file = work / f"scale-{consumers}.start"
                t0 = time.perf_counter()
                for i in range(consumers):
                    marker = work / f"scale-{consumers}-{i}.json"
                    markers.append(marker)
                    procs.append(
                        _spawn(
                            mailbox_src,
                            db,
                            marker,
                            "drain_all",
                            "--recipient",
                            "alice",
                            "--owner",
                            f"w-{i}",
                            "--lease-ms",
                            "30000",
                            "--count",
                            str(args.messages),
                            "--start-file",
                            str(start_file),
                        )
                    )
                # Wait until every worker is ready, then release them together.
                for marker, proc in zip(markers, procs):
                    _wait_marker(marker, proc, timeout_s=30.0)
                start_file.write_text("go\n", encoding="utf-8")
                per_worker = []
                worker_stats = []
                for proc in procs:
                    out, err = proc.communicate(timeout=60)
                    assert proc.returncode == 0, (consumers, out, err)
                wall_ms = (time.perf_counter() - t0) * 1000.0
                drained_all = []
                for marker in markers:
                    payload = _read_json(marker)
                    per_worker.append(payload["count"])
                    drained_all.extend(payload["drained"])
                    worker_stats.append(
                        {
                            "acked": payload["count"],
                            "claim_attempts": payload["claim_attempts"],
                            "empty_polls": payload["empty_polls"],
                        }
                    )
                assert len(drained_all) == args.messages, (consumers, per_worker)
                assert sorted(drained_all) == sorted(
                    f"m-{i}" for i in range(args.messages)
                )
                with mailbox_mod.Mailbox(db) as box:
                    msgs = box.list_messages()
                    assert len(msgs) == args.messages
                    assert all(m.status == "acked" and m.attempt == 1 for m in msgs)
                rows.append(
                    {
                        "consumers": consumers,
                        "messages": args.messages,
                        "acked_total": len(drained_all),
                        "duplicates": len(drained_all) - args.messages,
                        "per_worker": per_worker,
                        "worker_stats": worker_stats,
                        "wall_ms": round(wall_ms, 2),
                    }
                )
                common.assert_wal_sidecars_local(db, active_root)
            context["scaling_rows"] = rows
            return {"rows": rows}

        rec.run("process_count_single_flight_coordination", case_scaling_single_flight)

        def case_recipient_isolation():
            db = work / "recipients.db"
            recipients = ["alice", "bob", "carol", "dave"]
            per = 3
            with mailbox_mod.Mailbox(db) as box:
                for r in recipients:
                    for i in range(per):
                        box.enqueue(r, f"{r}-{i}", message_id=f"{r}-{i}")
            procs = []
            markers = []
            for r in recipients:
                marker = work / f"recip-{r}.json"
                markers.append(marker)
                procs.append(
                    _spawn(
                        mailbox_src,
                        db,
                        marker,
                        "drain_all",
                        "--recipient",
                        r,
                        "--owner",
                        f"worker-{r}",
                        "--lease-ms",
                        "30000",
                        "--count",
                        str(per),
                    )
                )
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, (out, err)
            got = {}
            for r, marker in zip(recipients, markers):
                drained = _read_json(marker)["drained"]
                assert sorted(drained) == sorted(f"{r}-{i}" for i in range(per))
                got[r] = drained
            return {"recipients": got, "complete": True}

        rec.run("per_recipient_isolation_multi_process", case_recipient_isolation)

        def case_crash_takeover_competing():
            db = work / "takeover.db"
            with mailbox_mod.Mailbox(db) as box:
                box.enqueue("alice", "hello", message_id="m1")
            marker = work / "takeover-original.json"
            original = _spawn(
                mailbox_src,
                db,
                marker,
                "claim_then_hang",
                "--recipient",
                "alice",
                "--owner",
                "crashed",
                "--lease-ms",
                "300",
            )
            try:
                _wait_marker(marker, original)
                os.kill(original.pid, signal.SIGKILL)
                rc = original.wait(timeout=5)
            finally:
                if original.poll() is None:
                    original.kill()
                    original.wait(timeout=5)
            assert rc == -signal.SIGKILL
            time.sleep(0.45)
            n = 6
            procs = []
            markers = []
            for i in range(n):
                m = work / f"takeover-{i}.json"
                markers.append(m)
                procs.append(
                    _spawn(
                        mailbox_src,
                        db,
                        m,
                        "pause_then_claim",
                        "--recipient",
                        "alice",
                        "--owner",
                        f"w-{i}",
                        "--lease-ms",
                        "5000",
                        "--count",
                        str(5 + i),
                    )
                )
            results = []
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, (out, err)
            for m in markers:
                results.append(_read_json(m)["claimed"])
            winners = [r for r in results if r is not None]
            assert len(winners) == 1, results
            win = winners[0]
            assert (win["message_id"], win["attempt"], win["fence"]) == ("m1", 2, 2)
            with mailbox_mod.Mailbox(db) as box:
                msg = box.get("m1")
                assert msg.status == "claimed" and msg.attempt == 2 and msg.fence == 2
            return {
                "competing_consumers": n,
                "winners": len(winners),
                "winner": win,
                "others_none": n - 1,
            }

        rec.run("crash_takeover_single_winner", case_crash_takeover_competing)

        def case_claim_vs_supersede():
            db = work / "supersede-race.db"
            with mailbox_mod.Mailbox(db) as box:
                box.enqueue("alice", "old", message_id="m1")
            # One process claims and acks; another tries supersede on old revision.
            a_marker = work / "supersede-claim.json"
            b_marker = work / "supersede-op.json"
            a = _spawn(
                mailbox_src,
                db,
                a_marker,
                "drain_all",
                "--recipient",
                "alice",
                "--owner",
                "w-claim",
                "--lease-ms",
                "30000",
                "--count",
                "1",
            )
            out, err = a.communicate(timeout=30)
            assert a.returncode == 0, (out, err)
            assert _read_json(a_marker)["count"] == 1
            b = _spawn(
                mailbox_src,
                db,
                b_marker,
                "supersede",
                "--message-id",
                "m1",
                "--body",
                "new",
                "--expected-revision",
                "1",
            )
            out, err = b.communicate(timeout=30)
            assert b.returncode == 0, (out, err)
            op = _read_json(b_marker)
            # Stale revision on an acked message is rejected by revision check.
            assert op["outcome"] == "RevisionConflict", op
            # Supersede at the current revision of a terminal message is
            # rejected as an invalid transition.
            with mailbox_mod.Mailbox(db) as box:
                current = box.get("m1")
                assert current is not None and current.status == "acked"
            c_marker = work / "supersede-current.json"
            c = _spawn(
                mailbox_src,
                db,
                c_marker,
                "supersede",
                "--message-id",
                "m1",
                "--body",
                "new",
                "--expected-revision",
                str(current.revision),
            )
            out, err = c.communicate(timeout=30)
            assert c.returncode == 0, (out, err)
            op_current = _read_json(c_marker)
            assert op_current["outcome"] == "InvalidTransition", op_current
            # Supersede of a pending message at the right revision succeeds and
            # fences any older claim.
            db2 = work / "supersede-ok.db"
            with mailbox_mod.Mailbox(db2) as box:
                box.enqueue("alice", "old", message_id="m1")
            c = _spawn(
                mailbox_src,
                db2,
                work / "supersede-ok.json",
                "supersede",
                "--message-id",
                "m1",
                "--body",
                "new",
                "--expected-revision",
                "1",
            )
            out, err = c.communicate(timeout=30)
            assert c.returncode == 0, (out, err)
            ok = _read_json(work / "supersede-ok.json")
            assert ok["outcome"] == "ok" and ok["revision"] == 2 and ok["fence"] == 1
            assert ok["status"] == "pending"
            return {
                "supersede_after_ack_stale_revision": op,
                "supersede_acked_current_revision": op_current,
                "supersede_pending": ok,
            }

        rec.run("supersede_vs_ack_cross_process", case_claim_vs_supersede)

        def case_duplicate_enqueue_cross_process():
            db = work / "dup-enqueue.db"
            n = 6
            procs = []
            markers = []
            for i in range(n):
                marker = work / f"dup-enqueue-{i}.json"
                markers.append(marker)
                procs.append(
                    _spawn(
                        mailbox_src,
                        db,
                        marker,
                        "enqueue",
                        "--recipient",
                        "alice",
                        "--sender",
                        "bob",
                        "--message-id",
                        "m-same",
                        "--body",
                        "same-body",
                    )
                )
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, (out, err)
            outcomes = [_read_json(m) for m in markers]
            assert all(o["outcome"] == "ok" and o["revision"] == 1 for o in outcomes)
            with mailbox_mod.Mailbox(db) as box:
                msgs = box.list_messages()
                assert len(msgs) == 1 and msgs[0].revision == 1
            # Conflicting id: exactly one winner, rest IdConflict.
            db2 = work / "dup-conflict.db"
            procs = []
            markers = []
            for i in range(n):
                marker = work / f"dup-conflict-{i}.json"
                markers.append(marker)
                body = "body" if i % 2 == 0 else "other-body"
                procs.append(
                    _spawn(
                        mailbox_src,
                        db2,
                        marker,
                        "enqueue",
                        "--recipient",
                        "alice",
                        "--message-id",
                        "m-conflict",
                        "--body",
                        body,
                    )
                )
            for proc in procs:
                proc.communicate(timeout=30)
            outcomes = [_read_json(m)["outcome"] for m in markers]
            assert outcomes.count("ok") >= 1
            assert set(outcomes) <= {"ok", "IdConflict"}, outcomes
            with mailbox_mod.Mailbox(db2) as box:
                assert len(box.list_messages()) == 1
            return {"identical_id_outcomes": n, "conflicting_outcomes": outcomes}

        rec.run("duplicate_enqueue_cross_process", case_duplicate_enqueue_cross_process)

        def case_no_sqlite_under_shared():
            hits = common.find_sqlite_artifacts_under(shared_root)
            assert hits == [], hits
            return {"sqlite_sidecars_under_shared_root": hits}

        rec.run("no_sqlite_files_under_shared_root", case_no_sqlite_under_shared)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return rec.write(args.out, extra=context)


if __name__ == "__main__":
    raise SystemExit(main())
