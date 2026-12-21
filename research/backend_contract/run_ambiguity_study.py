#!/usr/bin/env python3
"""Bounded two-host ambiguous-commit and contention contract study.

Exercises PostgreSQL 16 shared backend from monolith and buttercup with SQLite
local reference suites: lost-response release and FIFO claim (SIGKILL after
commit), successor-advisory-lock expiry contention, and concurrent cross-host
release vs ack_with_messages. No partition/failover/replication/sustained-load
or full distributed claim is made.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import platform
import re
import secrets
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from research.backend_contract.run_multihost_study import (
    cleanup_remote,
    parse_json_lines,
    parse_last_json,
    popen_ssh,
    prepare_host,
    read_line_timeout,
    ssh_run,
    start_pg,
    wait_pg_ready,
    wait_proc,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REFERENCE_SOURCE_FILES = ["src/mansio_v1/mailbox.py"]
SCRIPT_FILES = [
    "contract_core.py",
    "sqlite_backend.py",
    "pg_backend.py",
    "test_ambiguity_contract.py",
    "multihost_client.py",
    "run_multihost_study.py",
    "ambiguity_client.py",
    "run_ambiguity_study.py",
    "tests/test_ambiguity_helpers.py",
]
DEFAULT_SEEDS = "20261227,20261228,20261229"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True, timeout=10
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def source_dirty_for_study() -> bool:
    paths = [f"research/backend_contract/{name}" for name in SCRIPT_FILES]
    paths.extend(
        [
            "research/backend_contract/tests/test_ambiguity_helpers.py",
            "research/backend_contract/results",
            *REFERENCE_SOURCE_FILES,
        ]
    )
    out = git("status", "--porcelain", "--", *paths)
    return bool(out and out != "unknown")


def ambiguity_shell(
    work_root: str, client_args: list[str], *, pg_ip: str, pg_port: int
) -> str:
    repo = shlex.quote(f"{work_root}/repo")
    py = shlex.quote(f"{work_root}/venv/bin/python")
    return (
        "set -e\n"
        "IFS= read -r pgpw\n"
        'export MANSIO_PG_PASSWORD="$pgpw"\n'
        f"export MANSIO_PG_HOST={shlex.quote(pg_ip)}\n"
        f"export MANSIO_PG_PORT={shlex.quote(str(pg_port))}\n"
        "export MANSIO_PG_DB=mansio_mh\n"
        "export MANSIO_PG_USER=mansio\n"
        f"cd {repo}\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        "export PYTHONPATH=src:.\n"
        f"exec {py} -m research.backend_contract.ambiguity_client {shlex.join(client_args)}"
    )


def ambiguity_client(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 45.0,
) -> dict[str, Any]:
    cmd = ambiguity_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
    res = ssh_run(host, cmd, stdin_text=password + "\n", timeout=timeout)
    data = parse_last_json(res["stdout"])
    res["json"] = data
    res["ok"] = res["returncode"] == 0 and data is not None and data.get("ok") is not False
    return res


def _json(res: dict[str, Any]) -> dict[str, Any]:
    value = res.get("json")
    return value if isinstance(value, dict) else {}


def _row(res: dict[str, Any]) -> dict[str, Any]:
    value = _json(res).get("row")
    return value if isinstance(value, dict) else {}


def _receipt_arg(receipt: dict[str, Any]) -> list[str]:
    return [
        "--receipt-json",
        json.dumps(receipt, sort_keys=True, separators=(",", ":")),
    ]


def _successors_json(items: list[tuple[str, str, str]]) -> str:
    return json.dumps(
        [
            {"recipient": r, "body": b, "message_id": m, "sender": "dispatcher"}
            for r, b, m in items
        ],
        sort_keys=True,
        separators=(",", ":"),
    )


def _status(
    host: str, work_root: str, msg: str, password: str, *, pg_ip: str, pg_port: int
) -> dict[str, Any]:
    return ambiguity_client(
        host,
        work_root,
        ["status", "--message-id", msg],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
    )


def _read_marker(host: str, path: str) -> dict[str, Any] | None:
    res = ssh_run(
        host,
        f"if [ -f {shlex.quote(path)} ]; then cat {shlex.quote(path)}; "
        "else printf MISSING; fi",
        timeout=10.0,
    )
    text = res["stdout"].strip()
    if not text or text == "MISSING":
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _start_holder(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 15.0,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    cmd = ambiguity_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
    proc = popen_ssh(host, cmd)
    assert proc.stdin is not None
    proc.stdin.write(password + "\n")
    proc.stdin.close()
    try:
        line = read_line_timeout(proc, timeout)
        marker = json.loads(line)
    except Exception:
        proc.kill()
        wait_proc(proc, timeout=5.0)
        raise
    return proc, marker


def validate_contract_suite(
    data: dict[str, Any] | None, kind: str
) -> dict[str, Any]:
    errors: list[str] = []
    expected = {"sqlite": (3, 1), "postgres": (4, 0)}[kind]
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["missing suite JSON"]}
    if data.get("ok") is not True or data.get("returncode") != 0:
        errors.append(f"suite failed ok={data.get('ok')!r} rc={data.get('returncode')!r}")
    stdout = str(data.get("stdout", ""))
    passed_match = re.search(r"(\d+) passed", stdout)
    skipped_match = re.search(r"(\d+) skipped", stdout)
    passed = int(passed_match.group(1)) if passed_match else 0
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    if (passed, skipped) != expected:
        errors.append(
            f"expected passed/skipped={expected}, got {(passed, skipped)}"
        )
    return {
        "ok": not errors,
        "errors": errors,
        "passed": passed,
        "skipped": skipped,
    }


def validate_release_ambiguous_flow(
    *,
    claim: dict[str, Any],
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    stale_ops: dict[str, Any],
    reclaim: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    initial = _json(claim).get("receipt") or {}
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("ambiguous release client was not SIGKILLed")
    if not marker or marker.get("event") != "release_committed_before_kill":
        errors.append("release commit marker missing")
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("body"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
            row.get("lease_until_ms"),
        ) != ("pending", "payload", 2, 1, 3, None, None):
            errors.append(f"host {label} did not observe committed release: {row}")
    stale = _json(stale_ops)
    for op in ("renew", "ack", "release", "ack_with_messages"):
        if stale.get(f"{op}_rejected") is not True:
            errors.append(f"pre-release stale {op} not rejected")
        if stale.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"pre-release stale {op} class {stale.get(f'{op}_error_type')!r}")
    if stale.get("successor_rows") != [None]:
        errors.append("stale pre-release ack_with_messages inserted successor")
    stale_row = stale.get("row") or {}
    if (
        stale_row.get("status"),
        stale_row.get("fence"),
        stale_row.get("attempt"),
        stale_row.get("revision"),
    ) != ("pending", 2, 1, 3):
        errors.append(f"old-receipt operations mutated released row: {stale_row}")
    rec = _json(reclaim)
    rec_receipt = rec.get("receipt") or {}
    if rec.get("ok") is not True or not rec_receipt:
        errors.append("fresh claim after release did not return receipt")
    if (
        rec_receipt.get("owner"),
        rec_receipt.get("fence"),
        rec_receipt.get("attempt"),
        rec_receipt.get("revision"),
    ) != ("reclaim-B", 3, 2, 4):
        errors.append("fresh claim after release receipt mismatch")
    rec_row = rec.get("row") or {}
    if (
        rec_row.get("status"),
        rec_row.get("body"),
        rec_row.get("claim_owner"),
    ) != ("claimed", "payload", "reclaim-B"):
        errors.append(f"fresh claim row mismatch after release: {rec_row}")
    if _json(ack).get("committed") is not True:
        errors.append("ack after release reconnect failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("result"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
        ) != ("acked", expected_result, 3, 2, 5):
            errors.append(f"host {label} final release-lost-response row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} release-lost-response successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_claim_ambiguous_flow(
    *,
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    second_claim: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    successor_id: str,
    owner: str,
    before_now_ms: int,
) -> dict[str, Any]:
    errors: list[str] = []
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("ambiguous claim client was not SIGKILLed")
    if not marker or marker.get("event") != "claim_committed_before_kill":
        errors.append("claim commit marker missing")
    lease_values: list[int] = []
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        lease_until = row.get("lease_until_ms")
        if isinstance(lease_until, int):
            lease_values.append(lease_until)
        if (
            row.get("status"),
            row.get("body"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
        ) != ("claimed", "payload", 1, 1, 2, owner):
            errors.append(f"host {label} did not observe committed claim: {row}")
        if not isinstance(lease_until, int) or lease_until <= before_now_ms:
            errors.append(f"host {label} lease was not a future server-clock lease")
    if _json(second_claim).get("event") != "no_claim":
        errors.append("second claim during live lost-response lease did not return no_claim")
    if _json(ack).get("committed") is not True:
        errors.append("ack with reconstructed receipt after lost claim failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("result"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
        ) != ("acked", expected_result, 1, 1, 3):
            errors.append(f"host {label} final claim-lost-response row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} claim-lost-response successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_successor_lock_flow(
    *,
    claim: dict[str, Any],
    marker: dict[str, Any],
    ack_blocked: dict[str, Any],
    holder_exit: dict[str, Any],
    reclaim: dict[str, Any],
    ack_recover: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    initial = _json(claim).get("receipt") or {}
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if marker.get("event") != "successor_lock_held":
        errors.append("holder marker missing")
    if not isinstance(marker.get("backend_pid"), int):
        errors.append("holder backend_pid missing")
    events = parse_json_lines(str(holder_exit.get("stdout", "")))
    released = [e for e in events if e.get("event") == "successor_lock_released"]
    if holder_exit.get("exit_code") != 0 or not released:
        errors.append("holder did not exit cleanly with successor_lock_released")
    elif released[0].get("waiter_seen") is not True:
        errors.append("holder never observed blocked successor-lock waiter")
    elif released[0].get("expired_while_holding") is not True:
        errors.append("holder did not hold lock across trigger lease expiry")
    blocked = _json(ack_blocked)
    if (
        blocked.get("ok") is not True
        or blocked.get("committed") is not False
        or blocked.get("rejected") is not True
        or blocked.get("error_type") != "ContractStale"
    ):
        errors.append(f"blocked ack_with_messages was not rejected ContractStale: {blocked}")
    if blocked.get("successor_rows") != [None]:
        errors.append("blocked ack_with_messages inserted a successor")
    blocked_row = blocked.get("row") or {}
    if (
        blocked_row.get("status"),
        blocked_row.get("fence"),
        blocked_row.get("attempt"),
        blocked_row.get("revision"),
    ) != ("claimed", 1, 1, 2):
        errors.append(f"blocked ack_with_messages mutated trigger: {blocked_row}")
    rec = _json(reclaim)
    rec_receipt = rec.get("receipt") or {}
    if rec.get("ok") is not True or not rec_receipt:
        errors.append("reclaim-specific after expiry contention failed")
    if (
        rec_receipt.get("owner"),
        rec_receipt.get("fence"),
        rec_receipt.get("attempt"),
        rec_receipt.get("revision"),
    ) != ("reclaim-B", 2, 2, 4):
        errors.append("reclaim-specific receipt mismatch after contention")
    rec_row = rec.get("row") or {}
    if (rec_row.get("status"), rec_row.get("body")) != ("claimed", "payload"):
        errors.append(f"reclaim-specific row mismatch after contention: {rec_row}")
    if _json(ack_recover).get("committed") is not True:
        errors.append("ack with reclaim receipt after contention failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("result"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
        ) != ("acked", expected_result, 2, 2, 5):
            errors.append(f"host {label} final contention row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} contention successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_release_ack_race(
    *,
    release_res: dict[str, Any],
    ack_res: dict[str, Any],
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    rel = _json(release_res)
    ack = _json(ack_res)
    if rel.get("ok") is not True or ack.get("ok") is not True:
        errors.append("race client response missing ok=true JSON")
    rel_won = rel.get("released") is True
    ack_won = ack.get("committed") is True
    if rel_won == ack_won:
        errors.append(f"race did not have exactly one winner: release={rel_won} ack={ack_won}")
    winner = "release" if rel_won else ("ack_with_messages" if ack_won else "none")
    if rel_won:
        if ack.get("rejected") is not True or ack.get("error_type") != "ContractStale":
            errors.append(
                f"release-wins loser expected ContractStale, got {ack.get('error_type')!r}"
            )
        for label, res in (("A", status_a), ("B", status_b)):
            row = _row(res)
            if (
                row.get("status"),
                row.get("fence"),
                row.get("attempt"),
                row.get("revision"),
                row.get("claim_owner"),
                row.get("lease_until_ms"),
            ) != ("pending", 2, 1, 3, None, None):
                errors.append(f"host {label} release-wins row mismatch: {row}")
        for label, res in (("A", successor_a), ("B", successor_b)):
            if _row(res) != {}:
                errors.append(f"host {label} release-wins unexpectedly created successor")
    elif ack_won:
        if rel.get("rejected") is not True or rel.get("error_type") != "ContractInvalid":
            errors.append(
                f"ack-wins loser expected ContractInvalid, got {rel.get('error_type')!r}"
            )
        for label, res in (("A", status_a), ("B", status_b)):
            row = _row(res)
            if (
                row.get("status"),
                row.get("result"),
                row.get("fence"),
                row.get("attempt"),
                row.get("revision"),
            ) != ("acked", expected_result, 1, 1, 3):
                errors.append(f"host {label} ack-wins row mismatch: {row}")
        for label, res in (("A", successor_a), ("B", successor_b)):
            row = _row(res)
            if row.get("id") != successor_id or row.get("status") != "pending":
                errors.append(f"host {label} ack-wins successor not pending")
    return {"ok": not errors, "errors": errors, "winner": winner}


def _run_suite(
    host: str,
    kind: str,
    work_root: str,
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
) -> dict[str, Any]:
    res = ambiguity_client(
        host,
        work_root,
        ["suite", "--kind", kind],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
        timeout=45.0,
    )
    validation = validate_contract_suite(res["json"], kind)
    return {
        "host": host,
        "kind": kind,
        "ok": validation["ok"],
        "validation": validation,
        "result": res["json"],
        "ssh_returncode": res["returncode"],
        "stderr": res["stderr"],
        "duration_ms": res["duration_ms"],
    }


def scenario_release_ambiguous(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"amb-rel-{runid}-{seed}"
        succ = f"amb-rel-succ-{runid}-{seed}"
        rec = f"amb-rel-rec-{runid}-{seed}"
        result = f"release-amb-res-{seed}"
        ambiguity_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "payload"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = ambiguity_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "holder-A", "--lease-ms", "8000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt0 = _json(claim).get("receipt") or {}
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        crash = ambiguity_client(host_b, work_root_b, ["release", *_receipt_arg(receipt0), "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port)
        marker = _read_marker(host_b, marker_path)
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        drafts = _successors_json([(rec, f"release-successor-{seed}", succ)])
        stale = ambiguity_client(host_a, work_root_a, ["stale-lease-ops", *_receipt_arg(receipt0), "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        reclaim = ambiguity_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", "reclaim-B", "--lease-ms", "6000", "--receipt-file", f"{work_root_b}/receipts/{msg}-reclaim.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt1 = _json(reclaim).get("receipt") or {}
        ack = ambiguity_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(receipt1), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_release_ambiguous_flow(
            claim=claim, crash=crash, marker=marker, status_a=status_a,
            status_b=status_b, stale_ops=stale, reclaim=reclaim, ack=ack,
            final_a=final_a, final_b=final_b, successor_a=succ_a,
            successor_b=succ_b, expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "crash": crash, "marker": marker,
            "status_a": status_a, "status_b": status_b, "stale_ops": stale,
            "reclaim": reclaim, "ack": ack, "final_a": final_a,
            "final_b": final_b, "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "release_ambiguous_commit_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_claim_ambiguous(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"amb-claim-{runid}-{seed}"
        succ = f"amb-claim-succ-{runid}-{seed}"
        rec = f"amb-claim-rec-{runid}-{seed}"
        owner = f"lost-{seed}-B"
        result = f"claim-amb-res-{seed}"
        ambiguity_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "payload"], password, pg_ip=pg_ip, pg_port=pg_port)
        now_res = ambiguity_client(host_a, work_root_a, ["server-now"], password, pg_ip=pg_ip, pg_port=pg_port)
        before_now = _json(now_res).get("server_now_ms")
        if not isinstance(before_now, int):
            errors.append(f"seed {seed}: server-now unavailable")
            records.append({"seed": seed, "ok": False, "error": "server-now unavailable"})
            continue
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        crash = ambiguity_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", owner, "--lease-ms", "6000", "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port)
        marker = _read_marker(host_b, marker_path)
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        second_claim = ambiguity_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "other-A", "--lease-ms", "4000", "--receipt-file", f"{work_root_a}/receipts/{msg}-second.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        observed = _row(status_a)
        recovered = {
            "message_id": msg,
            "recipient": rec,
            "owner": observed.get("claim_owner"),
            "fence": observed.get("fence"),
            "revision": observed.get("revision"),
            "attempt": observed.get("attempt"),
            "lease_until_ms": observed.get("lease_until_ms"),
        }
        drafts = _successors_json([(rec, f"claim-successor-{seed}", succ)])
        ack = ambiguity_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(recovered), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_claim_ambiguous_flow(
            crash=crash, marker=marker, status_a=status_a, status_b=status_b,
            second_claim=second_claim, ack=ack, final_a=final_a,
            final_b=final_b, successor_a=succ_a, successor_b=succ_b,
            expected_result=result, successor_id=succ, owner=owner,
            before_now_ms=before_now,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "crash": crash, "marker": marker, "status_a": status_a,
            "status_b": status_b, "second_claim": second_claim,
            "recovered_receipt": recovered, "ack": ack, "final_a": final_a,
            "final_b": final_b, "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "claim_ambiguous_commit_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_successor_lock_contention(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"amb-lock-{runid}-{seed}"
        succ = f"amb-lock-succ-{runid}-{seed}"
        rec = f"amb-lock-rec-{runid}-{seed}"
        result = f"lock-contention-res-{seed}"
        ambiguity_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "payload"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = ambiguity_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "lock-owner", "--lease-ms", "3000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt0 = _json(claim).get("receipt") or {}
        lease_until = receipt0.get("lease_until_ms", 0)
        marker_path = f"{work_root_b}/receipts/{msg}.holder.json"
        try:
            holder, marker = _start_holder(
                host_b, work_root_b,
                ["hold-successor-lock", "--message-id", succ,
                 "--lease-until-ms", str(int(lease_until)),
                 "--marker-file", marker_path],
                password, pg_ip=pg_ip, pg_port=pg_port,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"seed {seed}: holder start failed: {type(exc).__name__}: {exc}")
            records.append({"seed": seed, "ok": False, "error": "holder start failed"})
            continue
        drafts = _successors_json([(rec, f"lock-successor-{seed}", succ)])
        ack_blocked = ambiguity_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(receipt0), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
        holder_exit = wait_proc(holder, timeout=15.0)
        reclaim = ambiguity_client(host_b, work_root_b, ["reclaim-specific", "--message-id", msg, "--recipient", rec, "--owner", "reclaim-B", "--lease-ms", "6000", "--timeout-s", "10", "--receipt-file", f"{work_root_b}/receipts/{msg}-reclaim.json"], password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
        receipt1 = _json(reclaim).get("receipt") or {}
        ack_recover = ambiguity_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(receipt1), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_successor_lock_flow(
            claim=claim, marker=marker, ack_blocked=ack_blocked,
            holder_exit=holder_exit, reclaim=reclaim, ack_recover=ack_recover,
            final_a=final_a, final_b=final_b, successor_a=succ_a,
            successor_b=succ_b, expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "marker": marker, "ack_blocked": ack_blocked,
            "holder_exit": holder_exit, "reclaim": reclaim,
            "ack_recover": ack_recover, "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "successor_lock_contention_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_release_ack_race(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, seed in enumerate(seeds):
        msg = f"amb-race-{runid}-{seed}"
        succ = f"amb-race-succ-{runid}-{seed}"
        rec = f"amb-race-rec-{runid}-{seed}"
        result = f"race-res-{seed}"
        ambiguity_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = ambiguity_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "race-A", "--lease-ms", "8000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        now_res = ambiguity_client(host_a, work_root_a, ["server-now"], password, pg_ip=pg_ip, pg_port=pg_port)
        now_ms = _json(now_res).get("server_now_ms")
        if not isinstance(now_ms, int):
            errors.append(f"seed {seed}: server-now unavailable")
            records.append({"seed": seed, "ok": False, "error": "server-now unavailable"})
            continue
        start_at = now_ms + 4000
        drafts = _successors_json([(rec, f"race-successor-{seed}", succ)])
        release_host, release_root = (host_a, work_root_a)
        ack_host, ack_root = (host_b, work_root_b)
        if index % 2 == 1:
            release_host, release_root = (host_b, work_root_b)
            ack_host, ack_root = (host_a, work_root_a)
        release_args = [
            "release", *_receipt_arg(receipt), "--start-at-ms", str(start_at),
        ]
        ack_args = [
            "ack-successors", *_receipt_arg(receipt), "--result", result,
            "--successors-json", drafts, "--start-at-ms", str(start_at),
        ]
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_rel = pool.submit(
                ambiguity_client, release_host, release_root, release_args,
                password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0,
            )
            fut_ack = pool.submit(
                ambiguity_client, ack_host, ack_root, ack_args,
                password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0,
            )
            release_res = fut_rel.result()
            ack_res = fut_ack.result()
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_release_ack_race(
            release_res=release_res, ack_res=ack_res, status_a=status_a,
            status_b=status_b, successor_a=succ_a, successor_b=succ_b,
            expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "start_at_ms": start_at,
            "release_host": release_host,
            "ack_host": ack_host,
            "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
            "release": release_res, "ack": ack_res,
            "status_a": status_a, "status_b": status_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "release_ack_race_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def _parse_seeds(text: str) -> list[int]:
    seeds = [int(part.strip()) for part in text.split(",") if part.strip()]
    if not seeds:
        raise ValueError("at least one seed is required")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique")
    return seeds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(HERE / "results" / "ambiguity_study.json"))
    parser.add_argument("--host-a", default="oaklight.monolith")
    parser.add_argument("--host-a-ip", default="192.168.99.1")
    parser.add_argument("--host-b", default="oaklight.buttercup")
    parser.add_argument("--host-b-ip", default="192.168.99.2")
    parser.add_argument("--pg-host-ip", default="")
    parser.add_argument("--pg-port", type=int, default=55433)
    parser.add_argument("--image", default="postgres:16-alpine")
    parser.add_argument("--repo-url", default="https://github.com/Oaklight/mansio.git")
    parser.add_argument("--commit", default="")
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--allow-dirty", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    commit = args.commit or git("rev-parse", "HEAD")
    dirty = source_dirty_for_study()
    if dirty and not args.allow_dirty:
        raise SystemExit("research/backend_contract study source is dirty; commit first")
    seeds = _parse_seeds(args.seeds)
    pg_host_ip = args.pg_host_ip or args.host_a_ip
    runid = (
        dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ").lower()
        + "-"
        + secrets.token_hex(3)
    )
    work_root_a = f"/tmp/mansio-rq3-ambiguity-{runid}-a"
    work_root_b = f"/tmp/mansio-rq3-ambiguity-{runid}-b"
    container = f"mansio-amb-pg-{runid}"
    password = secrets.token_urlsafe(24)
    started_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors: list[str] = []
    scenarios: dict[str, Any] = {}
    setup: dict[str, Any] = {}
    cleanup: dict[str, Any] = {}
    image_info: dict[str, Any] = {}
    try:
        image_info = ssh_run(
            args.host_a,
            f"docker image inspect {shlex.quote(args.image)} --format '{{{{.Id}}}} {{{{.Size}}}}'",
        )
        setup["image"] = image_info
        if image_info["returncode"] != 0:
            errors.append("PostgreSQL image not present on host A")
        prep_a = prepare_host(args.host_a, work_root_a, args.repo_url, commit)
        prep_b = prepare_host(args.host_b, work_root_b, args.repo_url, commit)
        setup["prepare_host_a"] = prep_a
        setup["prepare_host_b"] = prep_b
        if not prep_a["ok"] or not prep_b["ok"]:
            errors.append("remote host preparation failed")
        else:
            container_start = start_pg(
                args.host_a,
                container=container,
                image=args.image,
                bind_ip=pg_host_ip,
                port=args.pg_port,
                password=password,
            )
            setup["container_start"] = container_start
            if container_start["returncode"] != 0:
                errors.append("PostgreSQL container start failed")
            else:
                pg_ready = wait_pg_ready(
                    args.host_a,
                    args.host_b,
                    work_root_a=work_root_a,
                    work_root_b=work_root_b,
                    password=password,
                    bind_ip=pg_host_ip,
                    port=args.pg_port,
                )
                setup["pg_ready"] = pg_ready
                if not pg_ready["ok"]:
                    errors.append("PostgreSQL did not become ready on both hosts")
                else:
                    scenarios["sqlite_ambiguity_monolith"] = _run_suite(args.host_a, "sqlite", work_root_a, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["sqlite_ambiguity_buttercup"] = _run_suite(args.host_b, "sqlite", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["postgres_ambiguity_monolith"] = _run_suite(args.host_a, "postgres", work_root_a, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["postgres_ambiguity_buttercup"] = _run_suite(args.host_b, "postgres", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    common = dict(host_a=args.host_a, host_b=args.host_b, work_root_a=work_root_a, work_root_b=work_root_b, password=password, pg_ip=pg_host_ip, pg_port=args.pg_port, runid=runid, seeds=seeds)
                    scenarios["release_ambiguous_commit_cross_host"] = scenario_release_ambiguous(**common)
                    scenarios["claim_ambiguous_commit_cross_host"] = scenario_claim_ambiguous(**common)
                    scenarios["successor_lock_contention_cross_host"] = scenario_successor_lock_contention(**common)
                    scenarios["release_ack_race_cross_host"] = scenario_release_ack_race(**common)
    finally:
        cleanup = cleanup_remote(
            args.host_a,
            args.host_b,
            container=container,
            work_root_a=work_root_a,
            work_root_b=work_root_b,
        )
    for key in ("container_absent", "host_a_work_root_absent", "host_b_work_root_absent"):
        if cleanup.get(key) is not True:
            errors.append(f"cleanup check {key} is not true")
    scenario_ok = {name: bool(sc.get("ok")) for name, sc in scenarios.items()}
    all_ok = bool(scenario_ok) and all(scenario_ok.values()) and not errors
    sigkill_rounds = (
        scenarios.get("release_ambiguous_commit_cross_host", {}).get("rounds", [])
        + scenarios.get("claim_ambiguous_commit_cross_host", {}).get("rounds", [])
    )
    sigkill_markers_ok = sum(
        1
        for rec in sigkill_rounds
        if isinstance(rec.get("marker"), dict)
        and rec["marker"].get("event") in {
            "release_committed_before_kill",
            "claim_committed_before_kill",
        }
    )
    race_winners = [
        rec.get("validation", {}).get("winner")
        for rec in scenarios.get("release_ack_race_cross_host", {}).get("rounds", [])
    ]
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq1_rq3_ambiguous_atomic_cross_host_study",
        "generated_at": started_at,
        "controller": {
            "host": socket.gethostname(),
            "platform": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "git_head": commit,
        "source_dirty_for_study": dirty,
        "script_sha256": {name: sha256_file(HERE / name) for name in SCRIPT_FILES},
        "reference_source_sha256": {
            name: sha256_file(ROOT / name) for name in REFERENCE_SOURCE_FILES
        },
        "seeds": seeds,
        "budget": {
            "rounds_per_scenario": len(seeds),
            "lease_ms_range": [1200, 8000],
            "successor_lock_trigger_lease_ms": 3000,
            "successor_lock_post_expiry_ms": 300,
            "pg_cpus": 1,
            "pg_memory": "256m",
            "model_calls": 0,
            "sustained_load": False,
        },
        "topology": {
            "backend": "PostgreSQL 16 shared container on host A over LAN TCP",
            "host_a": {
                "ssh": args.host_a,
                "ip": args.host_a_ip,
                "role": "PostgreSQL server + contract client",
                "meta": setup.get("prepare_host_a", {}).get("remote_meta"),
                "remote_commit": setup.get("prepare_host_a", {}).get("remote_commit"),
                "remote_dirty": setup.get("prepare_host_a", {}).get("remote_dirty"),
            },
            "host_b": {
                "ssh": args.host_b,
                "ip": args.host_b_ip,
                "role": "contract client only",
                "meta": setup.get("prepare_host_b", {}).get("remote_meta"),
                "remote_commit": setup.get("prepare_host_b", {}).get("remote_commit"),
                "remote_dirty": setup.get("prepare_host_b", {}).get("remote_dirty"),
            },
            "postgres": {
                "image": args.image,
                "image_id_and_size": image_info.get("stdout"),
                "container": container,
                "bind_ip": pg_host_ip,
                "port": args.pg_port,
                "db": "mansio_mh",
                "user": "mansio",
                "cpus": 1,
                "memory": "256m",
                "password_recorded": False,
            },
            "storage_scope": (
                "SQLite WAL runs as a local single-host file on each host. "
                "PostgreSQL 16 is one shared external container on host A "
                "accessed over LAN TCP by both hosts. No network-filesystem "
                "SQLite WAL sharing was attempted or implied."
            ),
        },
        "scope": {
            "contract_subset": (
                "Ambiguous-commit and contention subset for release, FIFO claim, "
                "and ack_with_messages on top of the core and H3.6/H3.7 bounded "
                "contract subsets."
            ),
            "failure_injection": (
                "SIGKILL immediately after committed release or FIFO claim and "
                "before client output (lost response); PostgreSQL successor "
                "advisory lock held until a blocked ack_with_messages waiter is "
                "observed and the trigger lease has expired; concurrent "
                "cross-host release vs ack_with_messages synchronized on server "
                "clock."
            ),
            "not_claimed": [
                "network partitions, failover, replication, split-brain, or leader election",
                "NFS or network-filesystem SQLite WAL sharing",
                "list/scan queries, explicit recovery scans, schema migrations, or L2/L3/CAS/effect-journal multi-host support",
                "clock-skew injection, sustained load, performance superiority, or production readiness",
                "full distributed-systems guarantees",
            ],
        },
        "setup": setup,
        "scenarios": scenarios,
        "cleanup": cleanup,
        "summary": {
            "all_ok": all_ok,
            "errors": errors,
            "scenario_ok": scenario_ok,
            "scenarios_total": len(scenarios),
            "scenarios_passed": sum(1 for v in scenario_ok.values() if v),
            "seeds": seeds,
            "sigkill_injections": len(sigkill_rounds),
            "sigkill_markers_ok": sigkill_markers_ok,
            "race_winners": race_winners,
        },
    }
    text = json.dumps(raw, indent=2, sort_keys=True) + "\n"
    if password in text:
        raise RuntimeError("refusing to write result: secret appears in JSON")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
