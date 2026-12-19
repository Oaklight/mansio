#!/usr/bin/env python3
"""Subprocess worker for R2/R3 mailbox crash and coordination tests.

Modes are deliberately small and deterministic. The parent kills this
process with SIGKILL for crash modes; no mode loops unboundedly.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path


def _load_mailbox(src: str):
    module_path = Path(src).resolve() / "mansio_v1" / "mailbox.py"
    spec = importlib.util.spec_from_file_location(
        "mansio_v1_mailbox_worker", module_path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_json(path: str, payload: dict) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _wait_forever() -> None:
    while True:
        time.sleep(60)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--recipient")
    parser.add_argument("--owner")
    parser.add_argument("--message-id")
    parser.add_argument("--body")
    parser.add_argument("--sender", default="")
    parser.add_argument("--lease-ms", type=int, default=1000)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--claim-file")
    parser.add_argument("--claim-json")
    parser.add_argument("--expected-revision", type=int)
    parser.add_argument("--start-file")
    args = parser.parse_args(argv)
    mailbox_mod = _load_mailbox(args.src)

    if args.mode == "claim_then_hang":
        box = mailbox_mod.Mailbox(args.db)
        claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
        if claim is None:
            _write_json(args.marker, {"claimed": None})
            return 0
        payload = {
            "message_id": claim.message_id,
            "recipient": claim.recipient,
            "sender": claim.sender,
            "body": claim.body,
            "owner": claim.owner,
            "fence": claim.fence,
            "revision": claim.revision,
            "attempt": claim.attempt,
            "claimed_at_ms": claim.claimed_at_ms,
            "lease_until_ms": claim.lease_until_ms,
        }
        _write_json(args.marker, {"claimed": payload})
        _wait_forever()
    if args.mode == "claim_and_hang_n":
        # Concurrent competing consumers: claim up to count messages then hang if asked.
        box = mailbox_mod.Mailbox(args.db)
        out = []
        for _ in range(args.count):
            claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            if claim is None:
                break
            out.append(claim.message_id)
        _write_json(args.marker, {"claimed": out})
        return 0
    if args.mode == "kill_mid_tx":
        conn = sqlite3.connect(args.db, isolation_level=None)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO mailbox_messages (id, recipient, sender, body, status, revision, "
            "attempt, fence, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, '', 'uncommitted', 'pending', 1, 0, 0, 1, 1)",
            ("m-uncommitted", args.recipient),
        )
        _write_json(args.marker, {"in_tx": True})
        _wait_forever()
    if args.mode == "ack_from_json":
        box = mailbox_mod.Mailbox(args.db)
        data = json.loads(Path(args.claim_file).read_text(encoding="utf-8"))
        data = data.get("claimed", data)
        claim = mailbox_mod.Claim(
            message_id=data["message_id"],
            recipient=data["recipient"],
            sender=data["sender"],
            body=data["body"],
            owner=data["owner"],
            fence=data["fence"],
            revision=data["revision"],
            attempt=data["attempt"],
            claimed_at_ms=data["claimed_at_ms"],
            lease_until_ms=data["lease_until_ms"],
        )
        try:
            msg = box.ack(claim, result="stale-attempt")
            _write_json(args.marker, {"outcome": "acked", "status": msg.status})
        except mailbox_mod.StaleFence as exc:
            _write_json(args.marker, {"outcome": "StaleFence", "reason": exc.reason})
        except Exception as exc:  # noqa: BLE001
            _write_json(args.marker, {"outcome": type(exc).__name__, "error": str(exc)})
        return 0
    if args.mode == "ack_then_replay_past_lease":
        box = mailbox_mod.Mailbox(args.db)
        claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
        if claim is None:
            _write_json(args.marker, {"error": "claim_none"})
            return 1
        acked = box.ack(claim, result="done")
        time.sleep(args.lease_ms / 1000.0 + 0.15)
        replay = box.ack(claim, result="done")
        _write_json(
            args.marker,
            {
                "first_status": acked.status,
                "replay_status": replay.status,
                "fence": claim.fence,
                "revision": claim.revision,
                "attempt": claim.attempt,
            },
        )
        return 0
    if args.mode == "claim_ack_batch":
        box = mailbox_mod.Mailbox(args.db)
        done = 0
        for _ in range(args.count):
            claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            if claim is None:
                break
            box.ack(claim, result="batch")
            done += 1
        _write_json(args.marker, {"acked": done})
        return 0
    if args.mode == "supersede":
        box = mailbox_mod.Mailbox(args.db)
        try:
            msg = box.supersede(
                args.message_id, args.body, expected_revision=args.expected_revision
            )
            _write_json(
                args.marker,
                {
                    "outcome": "ok",
                    "revision": msg.revision,
                    "fence": msg.fence,
                    "status": msg.status,
                },
            )
        except Exception as exc:  # noqa: BLE001
            _write_json(args.marker, {"outcome": type(exc).__name__, "error": str(exc)})
        return 0
    if args.mode == "enqueue":
        box = mailbox_mod.Mailbox(args.db)
        try:
            msg = box.enqueue(
                args.recipient,
                args.body,
                sender=args.sender,
                message_id=args.message_id,
            )
            _write_json(args.marker, {"outcome": "ok", "revision": msg.revision})
        except Exception as exc:  # noqa: BLE001
            _write_json(args.marker, {"outcome": type(exc).__name__, "error": str(exc)})
        return 0
    if args.mode == "drain_all":
        box = mailbox_mod.Mailbox(args.db)
        if args.start_file:
            _write_json(args.marker, {"ready": True})
            while not os.path.exists(args.start_file):
                time.sleep(0.002)
        drained = []
        claim_attempts = 0
        empty_polls = 0
        while True:
            claim_attempts += 1
            claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            if claim is None:
                empty_polls += 1
                break
            box.ack(claim, result="drained")
            drained.append(claim.message_id)
            if len(drained) >= args.count:
                break
        _write_json(
            args.marker,
            {
                "drained": drained,
                "count": len(drained),
                "claim_attempts": claim_attempts,
                "empty_polls": empty_polls,
            },
        )
        return 0
    if args.mode == "pause_then_claim":
        time.sleep(args.count / 1000.0)
        box = mailbox_mod.Mailbox(args.db)
        claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
        _write_json(
            args.marker,
            {
                "claimed": None
                if claim is None
                else {
                    "message_id": claim.message_id,
                    "attempt": claim.attempt,
                    "fence": claim.fence,
                    "revision": claim.revision,
                }
            },
        )
        return 0
    if args.mode == "open_race":
        box = mailbox_mod.Mailbox(args.db)
        box.enqueue(args.recipient, args.body, message_id=args.message_id)
        _write_json(args.marker, {"outcome": "ok"})
        return 0
    raise SystemExit(f"unknown mode: {args.mode}")


if __name__ == "__main__":
    raise SystemExit(main())
