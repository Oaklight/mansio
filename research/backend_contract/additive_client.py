"""Remote host client for the additive-L1 cross-host contract study."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from research.backend_contract.contract_core import (
    ContractError,
    LeaseClaim,
    OutgoingMessage,
)
from research.backend_contract.multihost_client import (
    claim_from_receipt,
    connect_backend,
    emit,
    make_dsn,
    receipt_dict,
    safe_error,
    write_receipt,
)


def cmd_suite(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    if args.kind == "postgres":
        env["MANSIO_PG_DSN"] = make_dsn()
    else:
        env["MANSIO_PG_DSN"] = ""
    env["PYTHONPATH"] = f"{repo_root / 'src'}:{repo_root}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "research/backend_contract/test_additive_contract.py",
        "-o",
        "addopts=",
        "-q",
        "-p",
        "no:cacheprovider",
        "-k",
        args.kind,
    ]
    cp = subprocess.run(
        cmd,
        cwd=str(repo_root),
        env=env,
        text=True,
        capture_output=True,
        timeout=180,
    )
    emit(
        {
            "ok": cp.returncode == 0,
            "host": socket.gethostname(),
            "kind": args.kind,
            "returncode": cp.returncode,
            "stdout": cp.stdout.strip(),
            "stderr": cp.stderr.strip()[-2000:],
        }
    )
    return cp.returncode


def cmd_enqueue(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        backend.enqueue(args.message_id, args.recipient, args.body, sender=args.sender)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "message_id": args.message_id,
                "recipient": args.recipient,
                "status": backend.status(args.message_id),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_claim(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        claim = backend.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
        if claim is None:
            emit({"ok": False, "event": "no_claim", "host": socket.gethostname()})
            return 1
        receipt = receipt_dict(claim, backend_pid=int(backend.conn.info.backend_pid))
        write_receipt(args.receipt_file, receipt)
        emit(
            {
                "ok": True,
                "event": "claimed",
                "host": socket.gethostname(),
                "pid": os.getpid(),
                "backend_pid": int(backend.conn.info.backend_pid),
                "receipt": receipt,
                "row": backend.get(args.message_id),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_reclaim_claim(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        started = time.monotonic()
        deadline = started + args.timeout_s
        while True:
            claim = backend.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            if claim is not None:
                receipt = receipt_dict(claim, backend_pid=int(backend.conn.info.backend_pid))
                write_receipt(args.receipt_file, receipt)
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "receipt": receipt,
                        "status": backend.status(args.message_id),
                        "row": backend.get(args.message_id),
                        "lease_wait_ms": round((time.monotonic() - started) * 1000.0, 3),
                    }
                )
                return 0
            if time.monotonic() >= deadline:
                emit({"ok": False, "error": "claim_timeout", "host": socket.gethostname()})
                return 1
            time.sleep(0.05)
    finally:
        backend.close()


def _drafts(text: str) -> list[OutgoingMessage]:
    raw = json.loads(text)
    if not isinstance(raw, list):
        raise ValueError("successors JSON must be a list")
    drafts = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each successor must be an object")
        drafts.append(
            OutgoingMessage(
                recipient=str(item["recipient"]),
                body=str(item["body"]),
                message_id=str(item["message_id"]),
                sender=str(item.get("sender", "")),
            )
        )
    return drafts


def _rows_for(backend, receipt_claim: LeaseClaim, drafts: list[OutgoingMessage]) -> dict[str, Any]:
    return {
        "trigger": backend.get(receipt_claim.message_id),
        "successors": [backend.get(draft.message_id) for draft in drafts],
    }


def cmd_ack_successors(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    drafts = _drafts(args.successors_json)
    backend = connect_backend()
    try:
        try:
            backend.ack_with_messages(
                claim, result=args.result, next_messages=drafts
            )
        except ContractError as exc:
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "committed": False,
                    "rejected": True,
                    "error_type": type(exc).__name__,
                    "error": safe_error(exc),
                    "rows": _rows_for(backend, claim, drafts),
                }
            )
            return 0
        if args.crash_after_commit:
            os.kill(os.getpid(), signal.SIGKILL)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "committed": True,
                "rejected": False,
                "rows": _rows_for(backend, claim, drafts),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_release(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    backend = connect_backend()
    try:
        try:
            backend.release(claim)
        except ContractError as exc:
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "released": False,
                    "rejected": True,
                    "error_type": type(exc).__name__,
                    "error": safe_error(exc),
                    "row": backend.get(claim.message_id),
                }
            )
            return 0
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "released": True,
                "rejected": False,
                "row": backend.get(claim.message_id),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_stale_additive(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    drafts = _drafts(args.successors_json)
    backend = connect_backend()
    try:
        out: dict[str, Any] = {"ok": True, "host": socket.gethostname()}
        for name, operation in (
            ("ack_with_messages", lambda: backend.ack_with_messages(claim, result="stale", next_messages=drafts)),
            ("release", lambda: backend.release(claim)),
            ("ack", lambda: backend.ack(claim, result="stale")),
        ):
            try:
                operation()
                out[f"{name}_rejected"] = False
                out[f"{name}_error_type"] = None
            except ContractError as exc:
                out[f"{name}_rejected"] = True
                out[f"{name}_error_type"] = type(exc).__name__
            except Exception as exc:  # noqa: BLE001
                out[f"{name}_rejected"] = False
                out[f"{name}_error_type"] = safe_error(exc)
        out["row"] = backend.get(claim.message_id)
        out["successor_rows"] = [backend.get(draft.message_id) for draft in drafts]
        emit(out)
        return 0
    finally:
        backend.close()


def _journal_values(backend) -> list[str]:
    with backend.conn.transaction():
        backend.conn.execute(
            "CREATE TABLE IF NOT EXISTS caller_journal (value TEXT NOT NULL)"
        )
        rows = backend.conn.execute("SELECT value FROM caller_journal ORDER BY value").fetchall()
    return [str(row[0]) for row in rows]


def cmd_journal_count(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        values = _journal_values(backend)
        filtered = [v for v in values if not args.value or v == args.value]
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "count": len(filtered),
                "total": len(values),
                "values": filtered,
            }
        )
        return 0
    finally:
        backend.close()


def cmd_fenced_insert(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    backend = connect_backend()
    try:
        _journal_values(backend)  # ensure journal table exists
        mode = args.mode
        if mode in ("commit", "commit-crash"):
            with backend.fenced_transaction(claim) as conn:
                conn.execute(
                    "INSERT INTO caller_journal (value) VALUES (%s)", (args.value,)
                )
            if mode == "commit-crash":
                os.kill(os.getpid(), signal.SIGKILL)
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "committed": True,
                    "journal_count": len(_journal_values(backend)),
                }
            )
            return 0
        if mode == "raise":
            try:
                with backend.fenced_transaction(claim) as conn:
                    conn.execute(
                        "INSERT INTO caller_journal (value) VALUES (%s)", (args.value,)
                    )
                    raise RuntimeError("injected callback failure")
            except RuntimeError as exc:
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "committed": False,
                        "error_type": type(exc).__name__,
                        "journal_count": len(_journal_values(backend)),
                    }
                )
                return 0
        if mode == "expire":
            try:
                with backend.fenced_transaction(claim) as conn:
                    conn.execute(
                        "INSERT INTO caller_journal (value) VALUES (%s)", (args.value,)
                    )
                    time.sleep(args.sleep_ms / 1000.0)
                emit({"ok": True, "committed": True, "rejected": False})
                return 0
            except ContractError as exc:
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "committed": False,
                        "rejected": True,
                        "error_type": type(exc).__name__,
                        "error": safe_error(exc),
                        "journal_count": len(_journal_values(backend)),
                    }
                )
                return 0
        if mode in ("hold-kill", "hold-terminate"):
            try:
                with backend.fenced_transaction(claim) as conn:
                    conn.execute(
                        "INSERT INTO caller_journal (value) VALUES (%s)", (args.value,)
                    )
                    emit(
                        {
                            "ok": True,
                            "event": "fenced_open",
                            "host": socket.gethostname(),
                            "pid": os.getpid(),
                            "backend_pid": int(conn.info.backend_pid),
                            "receipt": receipt,
                        }
                    )
                    if mode == "hold-kill":
                        while True:
                            time.sleep(0.5)
                    while True:
                        conn.execute("SELECT 1")
                        time.sleep(0.1)
            except ContractError as exc:
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "event": "fenced_rejected",
                        "error_type": type(exc).__name__,
                        "error": safe_error(exc),
                    }
                )
                return 0
            except Exception as exc:  # noqa: BLE001
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "event": "connection_lost",
                        "error_type": type(exc).__name__,
                        "error": safe_error(exc),
                    }
                )
                return 0
        raise ValueError(f"unknown mode {mode!r}")
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
    return 1


def cmd_status(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "message_id": args.message_id,
                "row": backend.get(args.message_id),
                "status": backend.status(args.message_id),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_terminate_backend(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        with backend.conn.transaction():
            row = backend.conn.execute(
                "SELECT pg_terminate_backend(%s, 5000)", (args.backend_pid,)
            ).fetchone()
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "terminated_pid": args.backend_pid,
                "terminated": bool(row[0]),
            }
        )
        return 0
    finally:
        backend.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("suite")
    p.add_argument("--kind", choices=["sqlite", "postgres"], required=True)
    p.set_defaults(func=cmd_suite)

    p = sub.add_parser("enqueue")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--body", required=True)
    p.add_argument("--sender", default="controller")
    p.set_defaults(func=cmd_enqueue)

    p = sub.add_parser("claim")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("reclaim-claim")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_reclaim_claim)

    p = sub.add_parser("ack-successors")
    p.add_argument("--receipt-file", required=True)
    p.add_argument("--result", required=True)
    p.add_argument("--successors-json", required=True)
    p.add_argument("--crash-after-commit", action="store_true")
    p.set_defaults(func=cmd_ack_successors)

    p = sub.add_parser("release")
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("stale-additive")
    p.add_argument("--receipt-file", required=True)
    p.add_argument("--successors-json", required=True)
    p.set_defaults(func=cmd_stale_additive)

    p = sub.add_parser("journal-count")
    p.add_argument("--value", default="")
    p.set_defaults(func=cmd_journal_count)

    p = sub.add_parser("fenced-insert")
    p.add_argument("--receipt-file", required=True)
    p.add_argument("--value", required=True)
    p.add_argument(
        "--mode",
        choices=[
            "commit",
            "commit-crash",
            "raise",
            "expire",
            "hold-kill",
            "hold-terminate",
        ],
        required=True,
    )
    p.add_argument("--sleep-ms", type=int, default=1200)
    p.set_defaults(func=cmd_fenced_insert)

    p = sub.add_parser("status")
    p.add_argument("--message-id", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("terminate-backend")
    p.add_argument("--backend-pid", type=int, required=True)
    p.set_defaults(func=cmd_terminate_backend)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001
        emit({"ok": False, "error": safe_error(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
