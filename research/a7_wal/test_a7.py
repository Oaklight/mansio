"""Light local checks for the A7 variant installer (run in a subprocess: install() patches Mailbox)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

SCRIPT = textwrap.dedent(
    """
    import json, sys
    from research.a7_wal import variants as a7
    db = sys.argv[1]
    a7.install()
    from mansio_v1.mailbox import Mailbox
    mb = Mailbox(db)
    ids = [mb.enqueue("r", json.dumps({"i": i})).id for i in range(5)]
    c = mb.claim("r", "w1", lease_ms=5000)
    mb.ack(c, result="ok")
    c2 = mb.claim("r", "w2", lease_ms=5000)
    plan = [r[3] for r in mb._conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM mailbox_messages "
        "WHERE recipient = ? AND status = 'pending' ORDER BY rowid LIMIT 1", ("r",))]
    plan2 = [r[3] for r in mb._conn.execute(
        "EXPLAIN QUERY PLAN UPDATE mailbox_messages SET status='dead' WHERE status = 'claimed' "
        "AND lease_until_ms IS NOT NULL AND lease_until_ms <= 1 AND attempt >= 3 AND recipient = ?", ("r",))]
    print(json.dumps({
        "sync": mb._conn.execute("PRAGMA synchronous").fetchone()[0],
        "ac": mb._conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0],
        "cache": mb._conn.execute("PRAGMA cache_size").fetchone()[0],
        "idx": [r[1] for r in mb._conn.execute("PRAGMA index_list(mailbox_messages)")],
        "plan": plan, "plan2": plan2,
        "statuses": sorted(m.status for m in mb.list_messages()),
        "snap": a7.snapshot()["commit"]["n"],
        "c2": c2.message_id == ids[1],
    }))
    """
)


def run(tmp_path, variant):
    env = dict(os.environ, A7_VARIANT=variant, PYTHONPATH=f"{REPO / 'src'}:{REPO}")
    out = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path / "q.db")],
        cwd=REPO, env=env, capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_pragmas_keep_full_sync(tmp_path):
    r = run(tmp_path, "ac4000,cache256")
    assert r["sync"] == 2  # FULL
    assert r["ac"] == 4000 and r["cache"] == -256
    assert r["statuses"] == ["acked", "claimed", "pending", "pending", "pending"]
    assert r["c2"] and r["snap"] > 0


def test_ckthread_disables_worker_autocheckpoint(tmp_path):
    r = run(tmp_path, "ckthread4")
    assert r["sync"] == 2 and r["ac"] == 0


def test_sync_normal_is_diagnostic_only(tmp_path):
    assert run(tmp_path, "sync_normal")["sync"] == 1


def test_partial_layout_used_by_claim_and_recovery(tmp_path):
    r = run(tmp_path, "partial")
    assert "idx_mailbox_messages_inbox" not in r["idx"]
    assert any("a7_pending" in p for p in r["plan"]), r["plan"]
    assert any("a7_claimed" in p for p in r["plan2"]), r["plan2"]
    assert r["statuses"] == ["acked", "claimed", "pending", "pending", "pending"]


def test_suite_repo_root_and_env():
    from research.a7_wal import suite

    assert (suite.REPO / "research" / "a7_wal" / "suite.py").exists()
    assert (suite.REPO / "src" / "mansio_v1").is_dir()
    env = suite.cell_env("ac4000")
    assert env["PYTHONPATH"].startswith(str(suite.REPO / "src"))
    assert suite.cell_cmd("py", "0-11", 256, 1, 20, "d")[6:8] == ["py", "-m"]


def test_suite_fails_loudly_when_cell_cannot_run(tmp_path):
    env = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}:{REPO}")
    r = subprocess.run(
        [sys.executable, "-c",
         "import research.a7_wal.suite as s, sys; s.REPO = s.Path('/nonexistent'); s.preflight(sys.executable)"],
        cwd=REPO, env=env, capture_output=True, text=True,
    )
    assert r.returncode != 0


def test_suite_output_glob_matches_real_cell_filename():
    import fnmatch

    from research.a7_wal import suite

    name = "mansio-n256-h20-uniform-k8-nofault-s20261201.json"  # real harness file name
    assert fnmatch.fnmatch(name, suite.out_glob(256, 20, 20261201))
    assert not fnmatch.fnmatch(name, suite.out_glob(512, 20, 20261201))
