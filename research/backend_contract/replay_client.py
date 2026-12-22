"""Remote host client and TCP proxy for the H3.9 replay/fencing study."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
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

JOURNAL_TABLE = "replay_journal"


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


def _ensure_journal(backend) -> None:
    with backend.conn.transaction():
        backend.conn.execute(
            f"CREATE TABLE IF NOT EXISTS {JOURNAL_TABLE} ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )


def _journal_rows(backend, key: str) -> list[dict[str, str]]:
    _ensure_journal(backend)
    with backend.conn.transaction():
        rows = backend.conn.execute(
            f"SELECT key, value FROM {JOURNAL_TABLE} WHERE key = %s ORDER BY key",
            (key,),
        ).fetchall()
    return [{"key": str(row[0]), "value": str(row[1])} for row in rows]


def cmd_suite(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    if args.kind == "postgres":
        env["MANSIO_PG_DSN"] = make_dsn()
    else:
        env["MANSIO_PG_DSN"] = ""
        env.pop("MANSIO_PG_PASSWORD", None)
    env["PYTHONPATH"] = f"{repo_root / 'src'}:{repo_root}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "research/backend_contract/test_replay_fencing_contract.py",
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


def cmd_wait_lease_expired(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    backend = connect_backend()
    try:
        started = time.monotonic()
        target = claim.lease_until_ms + args.margin_ms
        while server_now_ms(backend) < target:
            time.sleep(0.02)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "target_ms": target,
                "lease_until_ms": claim.lease_until_ms,
                "server_now_ms": server_now_ms(backend),
                "wait_ms": round((time.monotonic() - started) * 1000.0, 3),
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


def cmd_ack_successors(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    drafts = _drafts(args.successors_json)
    backend = connect_backend()
    try:
        _wait_for_start(backend, args.start_at_ms)
        expired_wait_ms = 0.0
        if args.wait_lease_expired:
            started = time.monotonic()
            while server_now_ms(backend) < claim.lease_until_ms + args.expiry_margin_ms:
                time.sleep(0.02)
            expired_wait_ms = round((time.monotonic() - started) * 1000.0, 3)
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
                    "expired_wait_ms": expired_wait_ms,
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
                "expired_wait_ms": expired_wait_ms,
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def cmd_renew(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    backend = connect_backend()
    try:
        _wait_for_start(backend, args.start_at_ms)
        try:
            renewed = backend.renew(claim, lease_ms=args.lease_ms)
        except ContractError as exc:
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "renewed": False,
                    "rejected": True,
                    "error_type": type(exc).__name__,
                    "error": safe_error(exc),
                    "row": backend.get(claim.message_id),
                }
            )
            return 0
        receipt = receipt_dict(renewed, backend_pid=int(backend.conn.info.backend_pid))
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "renewed": True,
                "rejected": False,
                "receipt": receipt,
                "row": backend.get(claim.message_id),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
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
        backend.close()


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


def cmd_fenced_replay(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    backend = connect_backend()
    try:
        _ensure_journal(backend)
        if args.mode == "upsert":
            sql = (
                f"INSERT INTO {JOURNAL_TABLE} (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO NOTHING"
            )
        else:
            sql = f"INSERT INTO {JOURNAL_TABLE} (key, value) VALUES (%s, %s)"
        try:
            with backend.fenced_transaction(claim) as conn:
                conn.execute(sql, (args.key, args.value))
        except Exception as exc:  # noqa: BLE001
            try:
                rows = _journal_rows(backend, args.key)
            except Exception:  # noqa: BLE001
                rows = []
            emit(
                {
                    "ok": True,
                    "host": socket.gethostname(),
                    "committed": False,
                    "rejected": True,
                    "error_type": type(exc).__name__,
                    "error": safe_error(exc),
                    "rows": rows,
                    "row": backend.get(claim.message_id),
                }
            )
            return 0
        _kill_marker(args.marker_file, "fenced_committed_before_kill")
        if args.crash_after_commit:
            os.kill(os.getpid(), signal.SIGKILL)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "committed": True,
                "rejected": False,
                "rows": _journal_rows(backend, args.key),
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


def cmd_hold_fenced(args: argparse.Namespace) -> int:
    claim, _raw = _receipt_claim(args)
    backend = connect_backend()
    try:
        _ensure_journal(backend)
        try:
            with backend.fenced_transaction(claim) as conn:
                conn.execute(
                    f"INSERT INTO {JOURNAL_TABLE} (key, value) VALUES (%s, %s)",
                    (args.key, args.value),
                )
                marker = {
                    "ok": True,
                    "host": socket.gethostname(),
                    "event": "fenced_open",
                    "pid": os.getpid(),
                    "backend_pid": int(conn.info.backend_pid),
                    "key": args.key,
                    "value": args.value,
                }
                if args.marker_file:
                    _write_json_marker(args.marker_file, marker)
                emit(marker)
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
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
    return 1


def cmd_journal_rows(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "key": args.key,
                "rows": _journal_rows(backend, args.key),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_tcp_proxy(args: argparse.Namespace) -> int:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", args.listen_port))
    listener.listen(5)
    marker = {
        "ok": True,
        "event": "proxy_ready",
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "listen_host": "127.0.0.1",
        "listen_port": args.listen_port,
        "connect_host": args.connect_host,
        "connect_port": args.connect_port,
    }
    if args.marker_file:
        _write_json_marker(args.marker_file, marker)
    emit(marker)

    def pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    while True:
        client, _peer = listener.accept()
        try:
            upstream = socket.create_connection(
                (args.connect_host, args.connect_port), timeout=5
            )
        except OSError:
            client.close()
            continue
        upstream.settimeout(None)
        client.settimeout(None)
        t1 = threading.Thread(target=pump, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=pump, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        client.close()
        upstream.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("suite")
    p.add_argument("--kind", choices=["sqlite", "postgres"], required=True)
    p.set_defaults(func=cmd_suite)

    p = sub.add_parser("server-now")
    p.set_defaults(func=cmd_server_now)

    p = sub.add_parser("wait-lease-expired")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--margin-ms", type=int, default=100)
    p.set_defaults(func=cmd_wait_lease_expired)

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
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("reclaim-specific")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_reclaim_specific)

    p = sub.add_parser("ack-successors")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--result", required=True)
    p.add_argument("--successors-json", required=True)
    p.add_argument("--start-at-ms", type=int, default=0)
    p.add_argument("--wait-lease-expired", action="store_true")
    p.add_argument("--expiry-margin-ms", type=int, default=100)
    p.add_argument("--crash-after-commit", action="store_true")
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_ack_successors)

    p = sub.add_parser("renew")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--start-at-ms", type=int, default=0)
    p.set_defaults(func=cmd_renew)

    p = sub.add_parser("release")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--start-at-ms", type=int, default=0)
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("stale-lease-ops")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--successors-json", default="[]")
    p.add_argument("--lease-ms", type=int, default=2000)
    p.set_defaults(func=cmd_stale_lease_ops)

    p = sub.add_parser("fenced-replay")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--key", required=True)
    p.add_argument("--value", required=True)
    p.add_argument("--mode", choices=["plain", "upsert"], required=True)
    p.add_argument("--crash-after-commit", action="store_true")
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_fenced_replay)

    p = sub.add_parser("hold-fenced")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--receipt-file")
    group.add_argument("--receipt-json")
    p.add_argument("--key", required=True)
    p.add_argument("--value", required=True)
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_hold_fenced)

    p = sub.add_parser("journal-rows")
    p.add_argument("--key", required=True)
    p.set_defaults(func=cmd_journal_rows)

    p = sub.add_parser("tcp-proxy")
    p.add_argument("--listen-port", type=int, required=True)
    p.add_argument("--connect-host", required=True)
    p.add_argument("--connect-port", type=int, required=True)
    p.add_argument("--marker-file", default="")
    p.set_defaults(func=cmd_tcp_proxy)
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
