#!/usr/bin/env python3
"""Bash-callable Mansio CLI for hybrid Arm C.

Native Claude agents use this CLI through Bash to record durable cross-project
state in the real Mansio SQLite WAL Mailbox + LocalCas while using native
SendMessage/Task tools for intra-team coordination.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.mailbox import Claim, Mailbox

from research.background.swarm import (
    AGENTS,
    AUDITOR,
    BOARD,
    COORDINATOR,
    _safe_filename,
    log_event,
    now_ms,
    parse_task_message,
    task_body,
)
from research.claude_native_compare.evidence_contract import validate_evidence
from research.claude_native_compare.workload import TASK_ORDER, TASKS

OWNER_PREFIX = "hybrid-"


def _claim_path(claims_dir: Path, agent: str) -> Path:
    return claims_dir / f"{_safe_filename(agent)}.json"


def _load_claim(path: Path) -> tuple[dict[str, Any], Claim]:
    data = json.loads(path.read_text(encoding="utf-8"))
    claim = Claim(
        message_id=data["task_id"],
        recipient=BOARD,
        sender=COORDINATOR,
        body="",
        owner=data["owner"],
        fence=int(data["fence"]),
        revision=int(data["revision"]),
        attempt=int(data["attempt"]),
        claimed_at_ms=int(data["claimed_at_ms"]),
        lease_until_ms=int(data["lease_until_ms"]),
    )
    return data, claim


def _save_claim(path: Path, claim: Claim, spec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "task_id": claim.message_id,
        "owner": claim.owner,
        "fence": claim.fence,
        "revision": claim.revision,
        "attempt": claim.attempt,
        "claimed_at_ms": claim.claimed_at_ms,
        "lease_until_ms": claim.lease_until_ms,
        "spec": spec,
    }
    path.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")


def _deps_ok(mailbox: Mailbox, spec: dict[str, Any]) -> bool:
    for dep in spec.get("dependencies") or []:
        message = mailbox.get(str(dep))
        if message is None or message.status != "acked":
            return False
    return True


def cmd_init(args: argparse.Namespace) -> int:
    db = Path(args.db)
    claims_dir = Path(args.claims_dir)
    claims_dir.mkdir(parents=True, exist_ok=True)
    mailbox = Mailbox(db)
    LocalCas(args.cas, db_path=db)
    events = Path(args.events)
    log_event(
        events,
        {
            "op": "enqueue",
            "agent_id": COORDINATOR,
            "owner": COORDINATOR,
            "task_id": "fixed-workload",
            "scripted_workload": True,
        },
    )
    for tid in TASK_ORDER:
        spec = dict(TASKS[tid])
        spec["parent"] = None
        spec["origin_agent"] = COORDINATOR
        spec["created_ms"] = now_ms()
        try:
            mailbox.enqueue(
                BOARD,
                task_body(spec),
                sender=COORDINATOR,
                message_id=tid,
            )
            log_event(
                events,
                {
                    "op": "enqueue",
                    "agent_id": COORDINATOR,
                    "owner": COORDINATOR,
                    "task_id": tid,
                    "project": spec.get("project"),
                    "dependencies": spec.get("dependencies", []),
                    "kind": spec.get("kind"),
                },
            )
        except Exception as exc:  # noqa: BLE001
            if "already exists" not in str(exc):
                raise
    mailbox.close()
    print(json.dumps({"status": "initialized", "tasks": TASK_ORDER}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    rows = []
    for message in mailbox.list_messages(recipient=BOARD):
        try:
            spec = parse_task_message(message.body)
        except Exception:  # noqa: BLE001
            spec = {"task_id": message.id}
        result: dict[str, Any] = {}
        if message.result:
            try:
                result = json.loads(message.result)
            except json.JSONDecodeError:
                result = {"raw": message.result}
        rows.append(
            {
                "task_id": message.id,
                "project": spec.get("project"),
                "dependencies": spec.get("dependencies", []),
                "kind": spec.get("kind"),
                "status": message.status,
                "attempt": message.attempt,
                "fence": message.fence,
                "revision": message.revision,
                "claim_owner": message.claim_owner,
                "lease_until_ms": message.lease_until_ms,
                "artifact": result.get("artifact"),
            }
        )
    mailbox.close()
    print(json.dumps({"status": "ok", "tasks": rows}, sort_keys=True))
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    events = Path(args.events)
    claims_dir = Path(args.claims_dir)
    claims_dir.mkdir(parents=True, exist_ok=True)
    owner = OWNER_PREFIX + args.agent
    claim_path = _claim_path(claims_dir, args.agent)
    if claim_path.is_file():
        try:
            existing_data, existing_claim = _load_claim(claim_path)
            message = mailbox.get(existing_claim.message_id)
            now = now_ms()
            stale = (
                message is None
                or message.status == "acked"
                or (
                    message.status == "claimed"
                    and message.claim_owner == existing_claim.owner
                    and now >= existing_claim.lease_until_ms
                )
            )
            if not stale:
                requested_task = getattr(args, "task", None)
                if requested_task and existing_claim.message_id != requested_task:
                    print(
                        json.dumps(
                            {
                                "status": "error",
                                "error": (
                                    f"agent {args.agent} already holds claim "
                                    f"{existing_claim.message_id}, not {requested_task}"
                                ),
                            },
                            sort_keys=True,
                        )
                    )
                    mailbox.close()
                    return 1
                print(
                    json.dumps(
                        {
                            "status": "already_claimed",
                            "task": existing_data.get("spec"),
                            "claim": {
                                "task_id": existing_claim.message_id,
                                "owner": existing_claim.owner,
                                "fence": existing_claim.fence,
                                "revision": existing_claim.revision,
                                "attempt": existing_claim.attempt,
                                "lease_until_ms": existing_claim.lease_until_ms,
                            },
                        },
                        sort_keys=True,
                    )
                )
                mailbox.close()
                return 0
            claim_path.unlink()
        except Exception:  # noqa: BLE001
            claim_path.unlink(missing_ok=True)
    report = mailbox.recover_expired(recipient=BOARD)
    if report.requeued or report.dead:
        log_event(
            events,
            {
                "op": "recover_expired",
                "agent_id": args.agent,
                "owner": owner,
                "requeued": report.requeued,
                "dead": report.dead,
            },
        )
    chosen = None
    requested_task = getattr(args, "task", None)
    for message in mailbox.list_messages(recipient=BOARD, status="pending"):
        if requested_task and message.id != requested_task:
            continue
        try:
            spec = parse_task_message(message.body)
        except Exception:  # noqa: BLE001
            continue
        if _deps_ok(mailbox, spec):
            chosen = (message.id, spec)
            break
    if chosen is None:
        mailbox.close()
        print(json.dumps({"status": "no_ready_task"}))
        return 2
    task_id, spec = chosen
    claim = mailbox.claim_specific(task_id, BOARD, owner, lease_ms=args.lease_ms)
    if claim is None:
        mailbox.close()
        print(json.dumps({"status": "claim_race_lost", "task_id": task_id}))
        return 3
    _save_claim(claim_path, claim, spec)
    log_event(
        events,
        {
            "op": "claim",
            "agent_id": args.agent,
            "owner": owner,
            "task_id": task_id,
            "message_id": task_id,
            "project": spec.get("project"),
            "kind": spec.get("kind"),
            "dependencies": spec.get("dependencies", []),
            "fence": claim.fence,
            "revision": claim.revision,
            "attempt": claim.attempt,
            "lease_until_ms": claim.lease_until_ms,
        },
    )
    mailbox.close()
    print(
        json.dumps(
            {
                "status": "claimed",
                "task": spec,
                "claim": {
                    "task_id": task_id,
                    "owner": owner,
                    "fence": claim.fence,
                    "revision": claim.revision,
                    "attempt": claim.attempt,
                    "lease_until_ms": claim.lease_until_ms,
                },
            },
            sort_keys=True,
        )
    )
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    db = Path(args.db)
    mailbox = Mailbox(db)
    cas = LocalCas(args.cas, db_path=db)
    events = Path(args.events)
    claims_dir = Path(args.claims_dir)
    claim_path = _claim_path(claims_dir, args.agent)
    owner = OWNER_PREFIX + args.agent
    if not claim_path.is_file():
        print(json.dumps({"status": "error", "error": "no claim file"}))
        mailbox.close()
        return 1
    data, claim = _load_claim(claim_path)
    if data["task_id"] != args.task:
        print(
            json.dumps(
                {"status": "error", "error": "task mismatch with active claim"}
            )
        )
        mailbox.close()
        return 1
    spec = data["spec"]
    kind = str(spec.get("kind") or "literature")
    content_path = Path(args.content_file)
    if not content_path.is_file():
        print(json.dumps({"status": "error", "error": "content file missing"}))
        mailbox.close()
        return 1
    raw = content_path.read_bytes()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        parsed = None
        errors = [f"content is not valid JSON: {exc}"]
    else:
        errors = (
            validate_evidence(kind, parsed, expected_task_id=args.task)
            if isinstance(parsed, dict)
            else ["content JSON is not an object"]
        )
    if errors:
        log_event(
            events,
            {
                "op": "validation_error",
                "agent_id": args.agent,
                "owner": owner,
                "task_id": args.task,
                "errors": errors,
            },
        )
        print(json.dumps({"status": "validation_error", "errors": errors}))
        mailbox.close()
        return 1
    if kind == "synthesis":
        payload_text = str(parsed.get("report_markdown") or "")
        payload = payload_text.encode("utf-8")
        media_type = "text/markdown"
    else:
        payload = json.dumps(
            {"task_id": args.task, "agent_id": args.agent, "spec": spec, "result": parsed},
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        media_type = "application/json"
    try:
        claim = mailbox.renew(claim, lease_ms=args.lease_ms)
        log_event(
            events,
            {
                "op": "renew",
                "agent_id": args.agent,
                "owner": owner,
                "task_id": args.task,
                "fence": claim.fence,
                "revision": claim.revision,
                "lease_until_ms": claim.lease_until_ms,
            },
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            events,
            {
                "op": "stale_fence",
                "agent_id": args.agent,
                "owner": owner,
                "task_id": args.task,
                "fence": claim.fence,
                "revision": claim.revision,
                "error": str(exc),
            },
        )
        claim_path.unlink(missing_ok=True)
        print(json.dumps({"status": "stale_fence", "error": str(exc)}))
        mailbox.close()
        return 1
    readers = [COORDINATOR, AUDITOR, *AGENTS, "alpha", "beta", "gamma", "lead"]
    artifact = cas.publish(
        payload,
        media_type=media_type,
        producer=args.agent,
        task=args.task,
        base_revision=str(claim.revision),
        readers=readers,
    )
    log_event(
        events,
        {
            "op": "artifact_publish",
            "agent_id": args.agent,
            "owner": owner,
            "task_id": args.task,
            "artifact_digest": artifact.digest,
            "artifact_uri": artifact.uri,
            "artifact_size": artifact.size,
            "media_type": media_type,
            "base_revision": str(claim.revision),
            "readers": readers,
            "producer": artifact.producer,
        },
    )
    ack_payload = {
        "status": "ok",
        "kind": kind,
        "summary": str(parsed.get("summary") or ""),
        "artifact": artifact.to_json(),
        "project": spec.get("project"),
    }
    try:
        acked = mailbox.ack_with_messages(
            claim,
            result=json.dumps(ack_payload, sort_keys=True),
            next_messages=(),
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            events,
            {
                "op": "stale_fence",
                "agent_id": args.agent,
                "owner": owner,
                "task_id": args.task,
                "fence": claim.fence,
                "revision": claim.revision,
                "error": str(exc),
            },
        )
        claim_path.unlink(missing_ok=True)
        print(json.dumps({"status": "stale_fence", "error": str(exc)}))
        mailbox.close()
        return 1
    claim_path.unlink(missing_ok=True)
    log_event(
        events,
        {
            "op": "ack",
            "agent_id": args.agent,
            "owner": owner,
            "task_id": acked.id,
            "status": acked.status,
            "fence": claim.fence,
            "revision": claim.revision,
            "ack_revision": acked.revision,
            "outcome": "ok",
            "artifact_digest": artifact.digest,
            "project": spec.get("project"),
        },
    )
    mailbox.close()
    print(
        json.dumps(
            {
                "status": "acked",
                "task_id": args.task,
                "fence": claim.fence,
                "revision": acked.revision,
                "artifact": artifact.to_json(),
                "artifact_digest": artifact.digest,
            },
            sort_keys=True,
        )
    )
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    mailbox = Mailbox(Path(args.db))
    claim_path = _claim_path(Path(args.claims_dir), args.agent)
    if not claim_path.is_file():
        print(json.dumps({"status": "error", "error": "no claim file"}))
        mailbox.close()
        return 1
    data, claim = _load_claim(claim_path)
    if data["task_id"] != args.task:
        print(json.dumps({"status": "error", "error": "task mismatch"}))
        mailbox.close()
        return 1
    try:
        message = mailbox.release(claim)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "error": str(exc)}))
        mailbox.close()
        return 1
    claim_path.unlink(missing_ok=True)
    log_event(
        Path(args.events),
        {
            "op": "release",
            "agent_id": args.agent,
            "owner": claim.owner,
            "task_id": message.id,
            "fence": claim.fence,
            "revision": claim.revision,
        },
    )
    mailbox.close()
    print(json.dumps({"status": "released", "task_id": message.id}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--cas", required=True)
    parser.add_argument("--events", required=True)
    parser.add_argument("--claims-dir", required=True)
    parser.add_argument("--lease-ms", type=int, default=120_000)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    nxt = sub.add_parser("next")
    nxt.add_argument("--agent", required=True)
    nxt.add_argument("--task", default=None)
    pub = sub.add_parser("publish")
    pub.add_argument("--agent", required=True)
    pub.add_argument("--task", required=True)
    pub.add_argument("--content-file", required=True)
    rel = sub.add_parser("release")
    rel.add_argument("--agent", required=True)
    rel.add_argument("--task", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return cmd_init(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "next":
        return cmd_next(args)
    if args.command == "publish":
        return cmd_publish(args)
    if args.command == "release":
        return cmd_release(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
