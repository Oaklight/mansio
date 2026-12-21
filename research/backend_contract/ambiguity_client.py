"""Remote host client for the H3.8 ambiguous-commit/contention study."""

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

from research.backend_contract.contract_core import ContractError, LeaseClaim, OutgoingMessage
from research.backend_contract.multihost_client import (
    claim_from_receipt,
    connect_backend,
    emit,
    make_dsn,
    receipt_dict,
    safe_error,
    server_now_ms,
    write_receipt,
)


def _receipt_claim(args: argparse.Namespace) -> tuple[LeaseClaim, dict[str, Any]]:
    if getattr(args, "receipt_json", ""):
        raw = json.loads(args.receipt_json)
    else:
        raw = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("receipt must be a JSON object")
    return claim_from_receipt(raw), raw


def _drafts(text: str) -> list[OutgoingMessage]:
    raw = json.loads(text) if text else []
    if not isinstance(raw, list):
        raise ValueError("successors JSON must be a list")
    drafts: list[OutgoingMessage] = []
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


def _write_json_marker(path: str, payload: dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _kill_marker(path: str, event: str) -> None:
    _write_json_marker(path, {"event": event, "pid": os.getpid()})


def _wait_for_start(backend, start_at_ms: int) -> None:
    if start_at_ms <= 0:
        return
    while server_now_ms(backend) < start_at_ms:
        time.sleep(0.002)


def cmd_suite(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["MANSIO_PG_DSN"] = make_dsn() if args.kind == "postgres" else ""
    env["PYTHONPATH"] = f"{repo_root / 'src'}:{repo_root}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "research/backend_contract/test_ambiguity_contract.py",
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
        timeout=40,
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


def cmd_server_now(_args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_enqueue(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        backend.enqueue(args.message_id, args.recipient, args.body, sender=args.sender)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "message_id": args.message_id,
                "row": backend.get(args.message_id),
            }
        )
        return 0
    finally:
        backend.close()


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
                "server_now_ms": server_now_ms(backend),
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
        if args.marker_file:
            _kill_marker(args.marker_file, "claim_committed_before_kill")
        if args.crash_after_commit:
            os.kill(os.getpid(), signal.SIGKILL)
        receipt = receipt_dict(claim, backend_pid=int(backend.conn.info.backend_pid))
        if args.receipt_file:
            write_receipt(args.receipt_file, receipt)
        emit(
            {
                "ok": True,
                "event": "claimed",
                "host": socket.gethostname(),
                "receipt": receipt,
                "row": backend.get(claim.message_id),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def cmd_claim_specific(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        claim = backend.claim_specific(
            args.message_id, args.recipient, args.owner, lease_ms=args.lease_ms
        )
        if claim is None:
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "claimed": False,
                    "receipt": None,
                    "row": backend.get(args.message_id),
                }
            )
            return 0
        receipt = receipt_dict(claim, backend_pid=int(backend.conn.info.backend_pid))
        if args.receipt_file:
            write_receipt(args.receipt_file, receipt)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "claimed": True,
                "receipt": receipt,
                "row": backend.get(args.message_id),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_reclaim_specific(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        started = time.monotonic()
        deadline = started + args.timeout_s
        while True:
            claim = backend.claim_specific(
                args.message_id, args.recipient, args.owner, lease_ms=args.lease_ms
            )
            if claim is not None:
                receipt = receipt_dict(claim, backend_pid=int(backend.conn.info.backend_pid))
                write_receipt(args.receipt_file, receipt)
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "receipt": receipt,
                        "row": backend.get(args.message_id),
                        "lease_wait_ms": round((time.monotonic() - started) * 1000.0, 3),
                        "server_now_ms": server_now_ms(backend),
                    }
                )
                return 0
            if time.monotonic() >= deadline:
                emit(
                    {
                        "ok": False,
                        "error": "claim_specific_timeout",
                        "host": socket.gethostname(),
                        "row": backend.get(args.message_id),
                    }
                )
                return 1
            time.sleep(0.05)
    finally:
        backend.close()


def cmd_release(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    backend = connect_backend()
    try:
        _wait_for_start(backend, args.start_at_ms)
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
        _kill_marker(args.marker_file, "release_committed_before_kill")
        if args.crash_after_commit:
            os.kill(os.getpid(), signal.SIGKILL)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "released": True,
                "rejected": False,
                "row": backend.get(claim.message_id),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def cmd_ack_successors(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    drafts = _drafts(args.successors_json)
    backend = connect_backend()
    try:
        _wait_for_start(backend, args.start_at_ms)
        try:
            backend.ack_with_messages(claim, result=args.result, next_messages=drafts)
        except ContractError as exc:
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "committed": False,
                    "rejected": True,
                    "error_type": type(exc).__name__,
                    "error": safe_error(exc),
                    "row": backend.get(claim.message_id),
                    "successor_rows": [backend.get(d.message_id) for d in drafts],
                }
            )
            return 0
        _kill_marker(args.marker_file, "ack_with_messages_committed_before_kill")
        if args.crash_after_commit:
            os.kill(os.getpid(), signal.SIGKILL)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "committed": True,
                "rejected": False,
                "row": backend.get(claim.message_id),
                "successor_rows": [backend.get(d.message_id) for d in drafts],
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def cmd_stale_lease_ops(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    drafts = _drafts(args.successors_json)
    backend = connect_backend()
    try:
        out: dict[str, Any] = {"ok": True, "host": socket.gethostname()}
        operations = (
            ("renew", lambda: backend.renew(claim, lease_ms=args.lease_ms)),
            ("ack", lambda: backend.ack(claim, result="stale")),
            ("release", lambda: backend.release(claim)),
            (
                "ack_with_messages",
                lambda: backend.ack_with_messages(
                    claim, result="stale", next_messages=drafts
                ),
            ),
        )
        for name, operation in operations:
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
        out["successor_rows"] = [backend.get(d.message_id) for d in drafts]
        emit(out)
        return 0
    finally:
        backend.close()


def cmd_hold_successor_lock(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        if not hasattr(backend, "conn"):
            raise RuntimeError("successor advisory lock holder requires PostgreSQL backend")
        with backend.conn.transaction():
            backend.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
                (f"msg:{args.message_id}",),
            )
            marker = {
                "ok": True,
                "host": socket.gethostname(),
                "event": "successor_lock_held",
                "pid": os.getpid(),
                "backend_pid": int(backend.conn.info.backend_pid),
                "message_id": args.message_id,
                "lease_until_ms": args.lease_until_ms,
            }
            if args.marker_file:
                _write_json_marker(args.marker_file, marker)
            emit(marker)
            started = time.monotonic()
            waiter_seen = False
            while time.monotonic() - started < args.waiter_timeout_s:
                with backend.conn.transaction():
                    row = backend.conn.execute(
                        "SELECT count(*) FROM pg_locks "
                        "WHERE locktype = 'advisory' AND NOT granted"
                    ).fetchone()
                if int(row[0]) > 0:
                    waiter_seen = True
                    break
                time.sleep(0.02)
            expired_while_holding = False
            while time.monotonic() - started < args.max_hold_s:
                if server_now_ms(backend) >= args.lease_until_ms + args.post_expiry_ms:
                    expired_while_holding = True
                    break
                time.sleep(0.02)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "event": "successor_lock_released",
                "message_id": args.message_id,
                "waiter_seen": waiter_seen,
                "expired_while_holding": expired_while_holding,
            }
        )
        return 0 if waiter_seen and expired_while_holding else 1
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("suite")
    p.add_argument("--kind", choices=["sqlite", "postgres"], required=True)
    p.set_defaults(func=cmd_suite)

    p = sub.add_parser("server-now")
    p.set_defaults(func=cmd_server_now)

    p = sub.add_parser("enqueue")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--body", required=True)
    p.add_argument("--sender", default="controller")
    p.set_defaults(func=cmd_enqueue)

    p = sub.add_parser("status")
    p.add_argument("--message-id", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("claim")
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--receipt-file", default="")
    p.add_argument("--crash-after-commit", action="store_true")
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("claim-specific")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--receipt-file", default="")
    p.set_defaults(func=cmd_claim_specific)

    p = sub.add_parser("reclaim-specific")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_reclaim_specific)

    p = sub.add_parser("release")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--start-at-ms", type=int, default=0)
    p.add_argument("--crash-after-commit", action="store_true")
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("ack-successors")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--result", required=True)
    p.add_argument("--successors-json", required=True)
    p.add_argument("--start-at-ms", type=int, default=0)
    p.add_argument("--crash-after-commit", action="store_true")
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_ack_successors)

    p = sub.add_parser("stale-lease-ops")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--successors-json", default="[]")
    p.add_argument("--lease-ms", type=int, default=2000)
    p.set_defaults(func=cmd_stale_lease_ops)

    p = sub.add_parser("hold-successor-lock")
    p.add_argument("--message-id", required=True)
    p.add_argument("--lease-until-ms", type=int, required=True)
    p.add_argument("--post-expiry-ms", type=int, default=300)
    p.add_argument("--waiter-timeout-s", type=float, default=8.0)
    p.add_argument("--max-hold-s", type=float, default=15.0)
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_hold_successor_lock)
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
