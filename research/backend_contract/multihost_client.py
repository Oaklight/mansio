"""Remote host client for the bounded multi-host PostgreSQL contract study.

All clients connect to one shared PostgreSQL container over TCP. The password
is read from MANSIO_PG_PASSWORD (or a DSN from MANSIO_PG_DSN); it is never
written to stdout, result files, or error strings.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from research.backend_contract.contract_core import ContractError, LeaseClaim


def _secret() -> str:
    return os.environ.get("MANSIO_PG_PASSWORD", "")


def safe_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    secret = _secret()
    if secret:
        text = text.replace(secret, "***")
    return text


def make_dsn() -> str:
    dsn = os.environ.get("MANSIO_PG_DSN", "")
    if dsn:
        return dsn
    from psycopg.conninfo import make_conninfo

    password = _secret()
    if not password:
        raise RuntimeError("MANSIO_PG_PASSWORD is not set")
    return make_conninfo(
        host=os.environ["MANSIO_PG_HOST"],
        port=os.environ["MANSIO_PG_PORT"],
        dbname=os.environ["MANSIO_PG_DB"],
        user=os.environ["MANSIO_PG_USER"],
        password=password,
        connect_timeout="5",
    )


def connect_backend():
    from research.backend_contract.pg_backend import PgBackend

    return PgBackend(make_dsn())


def server_now_ms(backend) -> int:
    # Commit the read transaction explicitly so later writes never become
    # nested savepoints inside an implicit autocommit=False transaction.
    with backend.conn.transaction():
        row = backend.conn.execute(
            "SELECT floor(extract(epoch from clock_timestamp()) * 1000)::bigint"
        ).fetchone()
    return int(row[0])


def receipt_dict(claim: LeaseClaim, *, backend_pid: int | None = None) -> dict[str, Any]:
    return {
        "message_id": claim.message_id,
        "recipient": claim.recipient,
        "owner": claim.owner,
        "fence": claim.fence,
        "revision": claim.revision,
        "attempt": claim.attempt,
        "lease_until_ms": claim.lease_until_ms,
        "backend_pid": backend_pid,
    }


def claim_from_receipt(obj: dict[str, Any]) -> LeaseClaim:
    return LeaseClaim(
        message_id=str(obj["message_id"]),
        recipient=str(obj["recipient"]),
        owner=str(obj["owner"]),
        fence=int(obj["fence"]),
        revision=int(obj["revision"]),
        attempt=int(obj["attempt"]),
        lease_until_ms=int(obj["lease_until_ms"]),
    )


def write_receipt(path: str | None, receipt: dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)


def emit(obj: dict[str, Any]) -> None:
    print(json.dumps(obj, sort_keys=True, separators=(",", ":")), flush=True)


def cmd_server_now(_args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        version = backend.conn.execute("SELECT version()").fetchone()[0]
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "server_version": version,
                "server_now_ms": server_now_ms(backend),
                "client_time_ns": time.time_ns(),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_contract_suite(args: argparse.Namespace) -> int:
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
        "research/backend_contract/test_backend_contract.py",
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
        timeout=120,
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
                "server_now_ms": server_now_ms(backend),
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
        backend_pid = int(backend.conn.info.backend_pid)
        receipt = receipt_dict(claim, backend_pid=backend_pid)
        write_receipt(args.receipt_file, receipt)
        emit(
            {
                "ok": True,
                "event": "claimed",
                "host": socket.gethostname(),
                "pid": os.getpid(),
                "backend_pid": backend_pid,
                "receipt": receipt,
                "server_now_ms": server_now_ms(backend),
            }
        )
        if args.mode == "sleep":
            deadline = time.monotonic() + args.timeout_s
            while time.monotonic() < deadline:
                time.sleep(0.2)
            emit(
                {
                    "ok": False,
                    "event": "timeout_not_killed",
                    "host": socket.gethostname(),
                }
            )
            return 2
        if args.mode == "poll":
            deadline = time.monotonic() + args.timeout_s
            while time.monotonic() < deadline:
                try:
                    backend.conn.execute("SELECT 1")
                except Exception as exc:  # noqa: BLE001
                    emit(
                        {
                            "ok": True,
                            "event": "connection_lost",
                            "host": socket.gethostname(),
                            "error": safe_error(exc),
                        }
                    )
                    return 0
                time.sleep(0.1)
            emit({"ok": False, "event": "timeout_not_terminated", "host": socket.gethostname()})
            return 2
        return 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass


def cmd_reclaim_ack(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        started = time.monotonic()
        deadline = started + args.timeout_s
        while True:
            claim = backend.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            if claim is not None:
                backend_pid = int(backend.conn.info.backend_pid)
                receipt = receipt_dict(claim, backend_pid=backend_pid)
                write_receipt(args.receipt_file, receipt)
                backend.ack(claim, result=args.result)
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "receipt": receipt,
                        "result": args.result,
                        "status": backend.status(claim.message_id),
                        "row": backend.get(claim.message_id),
                        "lease_wait_ms": round(
                            (time.monotonic() - started) * 1000.0, 3
                        ),
                        "server_now_ms": server_now_ms(backend),
                    }
                )
                return 0
            if time.monotonic() >= deadline:
                emit({"ok": False, "error": "claim_timeout", "host": socket.gethostname()})
                return 1
            time.sleep(0.05)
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
                backend_pid = int(backend.conn.info.backend_pid)
                receipt = receipt_dict(claim, backend_pid=backend_pid)
                write_receipt(args.receipt_file, receipt)
                emit(
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "receipt": receipt,
                        "status": backend.status(claim.message_id),
                        "row": backend.get(claim.message_id),
                        "lease_wait_ms": round(
                            (time.monotonic() - started) * 1000.0, 3
                        ),
                        "server_now_ms": server_now_ms(backend),
                    }
                )
                return 0
            if time.monotonic() >= deadline:
                emit({"ok": False, "error": "claim_timeout", "host": socket.gethostname()})
                return 1
            time.sleep(0.05)
    finally:
        backend.close()


def cmd_ack_receipt(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    backend = connect_backend()
    try:
        backend.ack(claim, result=args.result)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "result": args.result,
                "row": backend.get(claim.message_id),
                "status": backend.status(claim.message_id),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0
    finally:
        backend.close()


def cmd_stale_ops(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    backend = connect_backend()
    try:
        out: dict[str, Any] = {"ok": True, "host": socket.gethostname(), "receipt": receipt}
        try:
            backend.ack(claim, result="stale-ack")
            out["ack_rejected"] = False
            out["ack_error"] = "ack unexpectedly succeeded"
        except ContractError as exc:
            out["ack_rejected"] = True
            out["ack_error"] = safe_error(exc)
            out["ack_error_type"] = type(exc).__name__
        except Exception as exc:  # noqa: BLE001
            out["ack_rejected"] = False
            out["ack_error"] = safe_error(exc)
        try:
            backend.release(claim)
            out["release_rejected"] = False
            out["release_error"] = "release unexpectedly succeeded"
        except ContractError as exc:
            out["release_rejected"] = True
            out["release_error"] = safe_error(exc)
            out["release_error_type"] = type(exc).__name__
        except Exception as exc:  # noqa: BLE001
            out["release_rejected"] = False
            out["release_error"] = safe_error(exc)
        out["row"] = backend.get(claim.message_id)
        out["status"] = backend.status(claim.message_id)
        emit(out)
        return 0
    finally:
        backend.close()


def cmd_replay_ack(args: argparse.Namespace) -> int:
    receipt = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
    claim = claim_from_receipt(receipt)
    backend = connect_backend()
    try:
        backend.ack(claim, result=args.result)
        row = backend.get(claim.message_id)
        emit(
            {
                "ok": True,
                "host": socket.gethostname(),
                "replay_result": args.result,
                "row": row,
                "status": backend.status(claim.message_id),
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


def cmd_claim_race(args: argparse.Namespace) -> int:
    backend = connect_backend()
    try:
        backend.enqueue(args.message_id, args.recipient, args.body, sender="controller")
        n = args.claimers
        barrier = threading.Barrier(n)
        results: list[dict[str, Any] | None] = [None] * n
        errors: list[str] = []
        lock = threading.Lock()

        def run(i: int) -> None:
            owner = f"{args.owner_prefix}-{i}"
            conn = None
            try:
                conn = connect_backend()
                barrier.wait(timeout=15)
                while True:
                    if server_now_ms(conn) >= args.start_at_ms:
                        break
                    time.sleep(0.002)
                claim = conn.claim(args.recipient, owner, lease_ms=args.lease_ms)
                record: dict[str, Any] = {
                    "owner": owner,
                    "claimed": claim is not None,
                    "claim": receipt_dict(
                        claim,
                        backend_pid=(
                            int(conn.conn.info.backend_pid) if claim is not None else None
                        ),
                    )
                    if claim is not None
                    else None,
                }
                if claim is not None:
                    try:
                        conn.ack(claim, result=f"winner:{owner}")
                        record["ack_ok"] = True
                    except Exception as exc:  # noqa: BLE001
                        record["ack_ok"] = False
                        record["ack_error"] = safe_error(exc)
                with lock:
                    results[i] = record
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{owner}: {safe_error(exc)}")
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass

        threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        row = backend.get(args.message_id)
        emit(
            {
                "ok": not errors and all(r is not None for r in results),
                "host": socket.gethostname(),
                "message_id": args.message_id,
                "recipient": args.recipient,
                "claimers": n,
                "start_at_ms": args.start_at_ms,
                "results": results,
                "errors": errors,
                "row": row,
                "status": backend.status(args.message_id),
                "server_now_ms": server_now_ms(backend),
            }
        )
        return 0 if not errors and all(r is not None for r in results) else 1
    finally:
        backend.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("server-now")
    p.set_defaults(func=cmd_server_now)

    p = sub.add_parser("contract-suite")
    p.add_argument("--kind", choices=["sqlite", "postgres"], required=True)
    p.set_defaults(func=cmd_contract_suite)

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
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--receipt-file", default="")
    p.add_argument("--mode", choices=["sleep", "poll", "none"], default="none")
    p.add_argument("--timeout-s", type=float, default=15.0)
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("reclaim-ack")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--result", required=True)
    p.add_argument("--receipt-file", default="")
    p.set_defaults(func=cmd_reclaim_ack)

    p = sub.add_parser("reclaim-claim")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--lease-ms", type=int, required=True)
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--receipt-file", default="")
    p.set_defaults(func=cmd_reclaim_claim)

    p = sub.add_parser("ack-receipt")
    p.add_argument("--receipt-file", required=True)
    p.add_argument("--result", required=True)
    p.set_defaults(func=cmd_ack_receipt)

    p = sub.add_parser("stale-ops")
    p.add_argument("--receipt-file", required=True)
    p.set_defaults(func=cmd_stale_ops)

    p = sub.add_parser("replay-ack")
    p.add_argument("--receipt-file", required=True)
    p.add_argument("--result", required=True)
    p.set_defaults(func=cmd_replay_ack)

    p = sub.add_parser("terminate-backend")
    p.add_argument("--backend-pid", type=int, required=True)
    p.set_defaults(func=cmd_terminate_backend)

    p = sub.add_parser("claim-race")
    p.add_argument("--message-id", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--body", default="race")
    p.add_argument("--claimers", type=int, default=8)
    p.add_argument("--start-at-ms", type=int, required=True)
    p.add_argument("--lease-ms", type=int, default=5000)
    p.add_argument("--owner-prefix", default="w")
    p.set_defaults(func=cmd_claim_race)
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
