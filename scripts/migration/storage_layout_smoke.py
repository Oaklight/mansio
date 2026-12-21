#!/usr/bin/env python3
"""Verify the lambda10 split layout with one tiny artifact and one message.

Object bytes live on the NFSv4 shared root; the SQLite catalog and mailbox WAL
database live on node-local ext4. This is a functional smoke check, not a
benchmark or load test.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--pr594-src", required=True)
    parser.add_argument("--pr595-src", required=True)
    return parser.parse_args()


def _load_mailbox(pr594_src: Path):
    module_path = pr594_src / "mansio_v1" / "mailbox.py"
    if not module_path.is_file():
        raise FileNotFoundError(module_path)
    spec = importlib.util.spec_from_file_location("mansio_v1_mailbox_smoke", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _filesystem_type(path: Path) -> str:
    result = subprocess.run(
        ["findmnt", "-no", "FSTYPE", "-T", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"cannot determine filesystem type for {path}")
    return result.stdout.strip().lower()


def _journal_mode(db_path: Path) -> str:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else ""
    finally:
        conn.close()


def _synchronous(db_path: Path) -> int:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("PRAGMA synchronous").fetchone()
        return int(row[0]) if row else -1
    finally:
        conn.close()


def _check_database(db_path: Path, expected_dev: int, label: str) -> None:
    if not db_path.is_file():
        raise SystemExit(f"{label} database is missing: {db_path}")
    if db_path.stat().st_dev != expected_dev:
        raise SystemExit(f"{label} database is not on the active root device: {db_path}")
    if _journal_mode(db_path) != "wal":
        raise SystemExit(f"{label} database is not in WAL mode: {db_path}")
    if _synchronous(db_path) != 2:
        raise SystemExit(f"{label} database synchronous PRAGMA is not FULL (2): {db_path}")


def main() -> int:
    args = _parse_args()
    shared_root = Path(args.shared_root).resolve()
    active_root = Path(args.active_root).resolve()
    pr594_src = Path(args.pr594_src).resolve()
    pr595_src = Path(args.pr595_src).resolve()

    if not shared_root.is_dir() or not active_root.is_dir():
        raise SystemExit("shared and active roots must exist; run prepare_lambda10.sh")
    shared_fs = _filesystem_type(shared_root)
    if shared_fs not in ("nfs", "nfs4"):
        raise SystemExit(f"shared root is not NFS/NFSv4: {shared_root} ({shared_fs})")
    active_fs = _filesystem_type(active_root)
    if active_fs != "ext4":
        raise SystemExit(f"active root is not ext4: {active_root} ({active_fs})")
    shared_dev = os.stat(shared_root).st_dev
    active_dev = os.stat(active_root).st_dev
    if shared_dev == active_dev:
        raise SystemExit("shared root and active root resolve to the same device")
    artifacts_dir = shared_root / "artifacts"
    if not artifacts_dir.is_dir():
        raise SystemExit(f"missing artifacts directory: {artifacts_dir}")

    sys.path.insert(0, str(pr595_src))
    from mansio_v1.artifacts import LocalCas  # noqa: E402

    mailbox_module = _load_mailbox(pr594_src)

    cas_root = Path(tempfile.mkdtemp(prefix="smoke-cas-", dir=artifacts_dir))
    local_dir = Path(tempfile.mkdtemp(prefix="smoke-active-", dir=active_root))
    try:
        content = b"mansio lambda10 layout smoke\n"
        cas_db = local_dir / "artifacts.db"
        cas = LocalCas(cas_root, db_path=cas_db)
        ref = cas.publish(
            content,
            media_type="text/plain",
            producer="smoke-producer",
            task="layout-smoke",
            base_revision="r1",
            readers=("smoke-reader",),
        )
        if cas.resolve(ref, "smoke-reader") != content:
            raise SystemExit("artifact roundtrip mismatch")
        object_path = cas.object_path(ref.digest)
        if shared_root not in object_path.resolve().parents:
            raise SystemExit(f"artifact object is not on shared root: {object_path}")
        if object_path.stat().st_dev != shared_dev:
            raise SystemExit(f"artifact object is not on shared root device: {object_path}")
        if active_root not in cas_db.resolve().parents:
            raise SystemExit(f"artifact catalog is not on active root: {cas_db}")
        _check_database(cas_db, active_dev, "artifact catalog")

        mailbox_db = local_dir / "mailbox.db"
        with mailbox_module.Mailbox(mailbox_db) as mailbox:
            mailbox.enqueue(
                "smoke-recipient",
                "smoke-body",
                sender="smoke-sender",
                message_id="smoke-message-1",
            )
            claim = mailbox.claim("smoke-recipient", "smoke-worker", lease_ms=5000)
            if claim is None:
                raise SystemExit("mailbox claim returned None")
            acked = mailbox.ack(claim, result="ok")
            if acked.status != "acked":
                raise SystemExit(f"unexpected mailbox status: {acked.status}")
        if active_root not in mailbox_db.resolve().parents:
            raise SystemExit(f"mailbox database is not on active root: {mailbox_db}")
        _check_database(mailbox_db, active_dev, "mailbox")

        print(f"artifact_object={object_path}")
        print(f"artifact_catalog={cas_db}")
        print(f"mailbox_db={mailbox_db}")
        print("layout_smoke=PASS")
    finally:
        shutil.rmtree(cas_root, ignore_errors=True)
        shutil.rmtree(local_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
