#!/usr/bin/env python3
"""Small Mansio v1 mailbox CLI for the R1C recovery comparison (arm M)."""

from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any

from mansio_v1.mailbox import Claim, Mailbox

BOARD = "board"
TASK_ID = "R1C_handoff_probe"
INBOX_PREFIX = "agents/"


def _log(events: Path, event: dict[str, Any]) -> None:
    events.parent.mkdir(parents=True, exist_ok=True)
    with events.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def _claim_path(claims_dir: Path, agent: str) -> Path:
    return claims_dir / f"{agent}.json"


def _save_claim(path: Path, claim: Claim) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "task_id": claim.message_id,
        "owner": claim.owner,
        "fence": claim.fence,
        "revision": claim.revision,
        "attempt": claim.attempt,
        "claimed_at_ms": claim.claimed_at_ms,
        "lease_until_ms": claim.lease_until_ms,
    }
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def _load_claim(path: Path, recipient: str, sender: str, body: str) -> Claim | None:
    if not path.is_file():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return Claim(
            message_id=d["task_id"],
            recipient=recipient,
            sender=sender,
            body=body,
            owner=d["owner"],
            fence=int(d["fence"]),
            revision=int(d["revision"]),
            attempt=int(d["attempt"]),
            claimed_at_ms=int(d["claimed_at_ms"]),
            lease_until_ms=int(d["lease_until_ms"]),
        )
    except Exception:  # noqa: BLE001
        return None


def _claim_state(path: Path) -> tuple[dict[str, Any], Claim] | None:
    if not path.is_file():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        claim = Claim(
            message_id=d["task_id"],
            recipient=BOARD,
            sender="harness",
            body="",
            owner=d["owner"],
            fence=int(d["fence"]),
            revision=int(d["revision"]),
            attempt=int(d["attempt"]),
            claimed_at_ms=int(d["claimed_at_ms"]),
            lease_until_ms=int(d["lease_until_ms"]),
        )
        return d, claim
    except Exception:  # noqa: BLE001
        return None


def _claim_task(mailbox: Mailbox, args: argparse.Namespace, owner: str) -> Claim | None:
    mailbox.recover_expired(recipient=BOARD)
    claim = mailbox.claim_specific(args.task, BOARD, owner, lease_ms=args.lease_ms)
    if claim is None:
        return None
    _save_claim(_claim_path(Path(args.claims_dir), args.agent), claim)
    _log(
        Path(args.events),
        {
            "op": "claim",
            "agent_id": args.agent,
            "owner": claim.owner,
            "task_id": args.task,
            "message_id": claim.message_id,
            "fence": claim.fence,
            "revision": claim.revision,
            "attempt": claim.attempt,
            "lease_until_ms": claim.lease_until_ms,
        },
    )
    return claim


def cmd_init(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    spec = {
        "task_id": args.task,
        "kind": "recovery_handoff",
        "title": "R1C local deterministic handoff recovery probe",
        "dependencies": [],
    }
    try:
        mailbox.enqueue(BOARD, json.dumps(spec, sort_keys=True), sender="harness", message_id=args.task)
        _log(Path(args.events), {"op": "enqueue", "agent_id": "harness", "task_id": args.task})
    except Exception as exc:  # noqa: BLE001
        if "exists" not in str(exc).lower() and "conflict" not in str(exc).lower():
            mailbox.close()
            raise
    mailbox.close()
    print(json.dumps({"status": "initialized", "task_id": args.task}, sort_keys=True))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    rows = []
    for m in mailbox.list_messages(recipient=BOARD):
        rows.append(
            {
                "task_id": m.id,
                "status": m.status,
                "claim_owner": m.claim_owner,
                "fence": m.fence,
                "revision": m.revision,
                "attempt": m.attempt,
                "lease_until_ms": m.lease_until_ms,
                "result": m.result,
            }
        )
    inbox = []
    for m in mailbox.list_messages(recipient=f"{INBOX_PREFIX}{args.agent}"):
        inbox.append({"id": m.id, "sender": m.sender, "body": m.body, "status": m.status, "created_at_ms": m.created_at_ms})
    mailbox.close()
    print(json.dumps({"status": "ok", "tasks": rows, "inbox": inbox}, sort_keys=True))
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    owner = args.agent
    claim = _claim_task(mailbox, args, owner)
    mailbox.close()
    if claim is None:
        print(json.dumps({"status": "no_ready_task", "task_id": args.task}, sort_keys=True))
        return 2
    print(
        json.dumps(
            {
                "status": "claimed",
                "task_id": claim.message_id,
                "owner": claim.owner,
                "fence": claim.fence,
                "revision": claim.revision,
                "attempt": claim.attempt,
                "lease_until_ms": claim.lease_until_ms,
            },
            sort_keys=True,
        )
    )
    return 0


def cmd_wait_next(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.timeout
    mailbox = Mailbox(Path(args.db))
    claim = None
    while time.monotonic() < deadline:
        claim = _claim_task(mailbox, args, args.agent)
        if claim is not None:
            break
        time.sleep(0.5)
    mailbox.close()
    if claim is None:
        print(json.dumps({"status": "timeout", "task_id": args.task}, sort_keys=True))
        return 2
    print(
        json.dumps(
            {
                "status": "claimed",
                "task_id": claim.message_id,
                "owner": claim.owner,
                "fence": claim.fence,
                "revision": claim.revision,
                "attempt": claim.attempt,
            },
            sort_keys=True,
        )
    )
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    claim_path = _claim_path(Path(args.claims_dir), args.agent)
    loaded = _claim_state(claim_path)
    if loaded is None:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "no claim file"}))
        return 1
    _, claim = loaded
    if claim.message_id != args.task:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "task mismatch"}))
        return 1
    try:
        claim = mailbox.renew(claim, lease_ms=args.lease_ms)
        _save_claim(claim_path, claim)
    except Exception as exc:  # noqa: BLE001
        _log(Path(args.events), {"op": "stale_fence", "agent_id": args.agent, "task_id": args.task, "error": str(exc)})
        mailbox.close()
        print(json.dumps({"status": "stale_fence", "error": str(exc)}))
        return 1
    text = Path(args.content_file).read_text(encoding="utf-8")
    msg_id = f"{args.task}-handoff-{args.agent}-{uuid.uuid4().hex[:8]}"
    body = json.dumps({"task_id": args.task, "from": args.agent, "text": text}, sort_keys=True)
    msg = mailbox.enqueue(f"{INBOX_PREFIX}{args.to}", body, sender=args.agent, message_id=msg_id)
    _log(
        Path(args.events),
        {
            "op": "message_send",
            "agent_id": args.agent,
            "task_id": args.task,
            "message_id": msg.id,
            "to": args.to,
            "fence": claim.fence,
            "revision": claim.revision,
        },
    )
    mailbox.close()
    print(json.dumps({"status": "sent", "message_id": msg.id, "to": args.to}, sort_keys=True))
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    rows = []
    for m in mailbox.list_messages(recipient=f"{INBOX_PREFIX}{args.agent}"):
        rows.append(
            {
                "id": m.id,
                "sender": m.sender,
                "status": m.status,
                "body": m.body,
                "created_at_ms": m.created_at_ms,
            }
        )
    mailbox.close()
    print(json.dumps({"status": "ok", "messages": rows}, sort_keys=True))
    return 0


def cmd_wait_inbox(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.timeout
    mailbox = Mailbox(Path(args.db))
    found: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        rows = mailbox.list_messages(recipient=f"{INBOX_PREFIX}{args.agent}")
        if rows:
            found = [
                {"id": m.id, "sender": m.sender, "status": m.status, "body": m.body, "created_at_ms": m.created_at_ms}
                for m in rows
            ]
            break
        time.sleep(0.5)
    mailbox.close()
    if not found:
        print(json.dumps({"status": "timeout", "messages": []}, sort_keys=True))
        return 2
    print(json.dumps({"status": "ok", "messages": found}, sort_keys=True))
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    claim_path = _claim_path(Path(args.claims_dir), args.agent)
    loaded = _claim_state(claim_path)
    if loaded is None:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "no claim file"}))
        return 1
    _, claim = loaded
    if claim.message_id != args.task:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "task mismatch"}))
        return 1
    content = Path(args.content_file).read_text(encoding="utf-8")
    try:
        claim = mailbox.renew(claim, lease_ms=args.lease_ms)
        acked = mailbox.ack(claim, result=json.dumps({"status": "ok", "content": content}, sort_keys=True))
    except Exception as exc:  # noqa: BLE001
        _log(Path(args.events), {"op": "stale_fence", "agent_id": args.agent, "task_id": args.task, "error": str(exc)})
        claim_path.unlink(missing_ok=True)
        mailbox.close()
        print(json.dumps({"status": "stale_fence", "error": str(exc)}))
        return 1
    claim_path.unlink(missing_ok=True)
    _log(
        Path(args.events),
        {
            "op": "ack",
            "agent_id": args.agent,
            "owner": claim.owner,
            "task_id": args.task,
            "status": acked.status,
            "outcome": "ok",
            "fence": claim.fence,
            "revision": claim.revision,
            "ack_revision": acked.revision,
        },
    )
    mailbox.close()
    print(json.dumps({"status": "acked", "task_id": args.task, "revision": acked.revision}, sort_keys=True))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    claim_path = _claim_path(Path(args.claims_dir), args.agent)
    loaded = _claim_state(claim_path)
    if loaded is None:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "no claim file"}))
        return 1
    _, claim = loaded
    if claim.message_id != args.task:
        mailbox.close()
        print(json.dumps({"status": "error", "error": "task mismatch"}))
        return 1
    try:
        message = mailbox.release(claim)
    except Exception as exc:  # noqa: BLE001
        mailbox.close()
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 1
    claim_path.unlink(missing_ok=True)
    _log(Path(args.events), {"op": "release", "agent_id": args.agent, "task_id": args.task, "owner": claim.owner})
    mailbox.close()
    print(json.dumps({"status": "released", "task_id": message.id}, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--events", required=True)
    parser.add_argument("--claims-dir", required=True)
    parser.add_argument("--lease-ms", type=int, default=10_000)
    parser.add_argument("--task", default=TASK_ID)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    st = sub.add_parser("status")
    st.add_argument("--agent", default="sender")
    nx = sub.add_parser("next")
    nx.add_argument("--agent", required=True)
    nx.add_argument("--task", default=TASK_ID)
    wn = sub.add_parser("wait-next")
    wn.add_argument("--agent", required=True)
    wn.add_argument("--task", default=TASK_ID)
    wn.add_argument("--timeout", type=float, default=120.0)
    sd = sub.add_parser("send")
    sd.add_argument("--agent", required=True)
    sd.add_argument("--task", default=TASK_ID)
    sd.add_argument("--to", required=True)
    sd.add_argument("--content-file", required=True)
    ib = sub.add_parser("inbox")
    ib.add_argument("--agent", required=True)
    wi = sub.add_parser("wait-inbox")
    wi.add_argument("--agent", required=True)
    wi.add_argument("--timeout", type=float, default=120.0)
    pb = sub.add_parser("publish")
    pb.add_argument("--agent", required=True)
    pb.add_argument("--task", default=TASK_ID)
    pb.add_argument("--content-file", required=True)
    rl = sub.add_parser("release")
    rl.add_argument("--agent", required=True)
    rl.add_argument("--task", default=TASK_ID)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {
        "init": cmd_init,
        "status": cmd_status,
        "next": cmd_next,
        "wait-next": cmd_wait_next,
        "send": cmd_send,
        "inbox": cmd_inbox,
        "wait-inbox": cmd_wait_inbox,
        "publish": cmd_publish,
        "release": cmd_release,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
