#!/usr/bin/env python3
"""Bounded two-host lease-maintenance/supersession contract study.

Exercises claim_specific, renew, and supersede on SQLite local reference and
one shared PostgreSQL 16 container across monolith and buttercup. Includes a
cross-host claim_specific race, lease renewal/takeover fencing, supersession
fencing, and committed-then-SIGKILL ambiguous-commit cases. No partition,
failover, replication, sustained-load, or full distributed claim is made.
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
    parse_last_json,
    prepare_host,
    ssh_run,
    start_pg,
    wait_pg_ready,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REFERENCE_SOURCE_FILES = ["src/mansio_v1/mailbox.py"]
SCRIPT_FILES = [
    "contract_core.py",
    "sqlite_backend.py",
    "pg_backend.py",
    "test_lease_revision_contract.py",
    "multihost_client.py",
    "run_multihost_study.py",
    "lease_client.py",
    "run_lease_study.py",
    "tests/test_lease_helpers.py",
]
DEFAULT_SEEDS = "20261224,20261225,20261226"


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
            "research/backend_contract/tests/test_lease_helpers.py",
            "research/backend_contract/results",
            *REFERENCE_SOURCE_FILES,
        ]
    )
    out = git("status", "--porcelain", "--", *paths)
    return bool(out and out != "unknown")


def lease_shell(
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
        f"exec {py} -m research.backend_contract.lease_client {shlex.join(client_args)}"
    )


def lease_client(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 30.0,
) -> dict[str, Any]:
    cmd = lease_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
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
    return lease_client(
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


def validate_contract_suite(
    data: dict[str, Any] | None, expected: int = 6
) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["missing suite JSON"]}
    if data.get("ok") is not True or data.get("returncode") != 0:
        errors.append(f"suite failed ok={data.get('ok')!r} rc={data.get('returncode')!r}")
    stdout = str(data.get("stdout", ""))
    match = re.search(r"(\d+) passed", stdout)
    passed = int(match.group(1)) if match else 0
    if passed != expected:
        errors.append(f"expected {expected} passed, got {passed}")
    return {"ok": not errors, "errors": errors, "passed": passed}


def validate_claim_specific_race(
    *,
    res_a: dict[str, Any],
    res_b: dict[str, Any],
    target_a: dict[str, Any],
    target_b: dict[str, Any],
    decoy_a: dict[str, Any],
    decoy_b: dict[str, Any],
) -> dict[str, Any]:
    errors: list[str] = []
    records: list[dict[str, Any]] = []
    for label, res in (("A", res_a), ("B", res_b)):
        data = _json(res)
        if res.get("ok") is not True or data.get("ok") is not True:
            errors.append(f"host {label} race command failed")
        for err in data.get("errors") or []:
            errors.append(f"host {label} claimer error: {err}")
        host_records = data.get("results")
        if not isinstance(host_records, list):
            errors.append(f"host {label} missing race results")
            continue
        if len(host_records) != data.get("claimers"):
            errors.append(f"host {label} result count mismatch")
        for record in host_records:
            if not isinstance(record, dict):
                errors.append(f"host {label} malformed race record")
                continue
            records.append(record)
    winners = [r for r in records if r.get("claimed") is True]
    if len(records) != 16:
        errors.append(f"expected 16 race records, got {len(records)}")
    if len(winners) != 1:
        errors.append(f"expected exactly 1 claim_specific winner, got {len(winners)}")
    ack_failures = [r for r in records if r.get("claimed") is True and r.get("ack_ok") is not True]
    if ack_failures:
        errors.append(f"winner ack missing or failed: {ack_failures}")
    winner_owner = winners[0].get("owner") if winners else None
    winner_claim = winners[0].get("claim") if winners else {}
    if winners:
        if (
            winner_claim.get("fence"),
            winner_claim.get("attempt"),
            winner_claim.get("revision"),
        ) != (1, 1, 2):
            errors.append("winner receipt fence/attempt/revision mismatch")
    for label, res in (("A", target_a), ("B", target_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("result"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
        ) != ("acked", f"winner:{winner_owner}" if winner_owner else None, 1, 1, 3):
            errors.append(f"host {label} target final row mismatch: {row}")
    for label, res in (("A", decoy_a), ("B", decoy_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("body"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
        ) != ("pending", "decoy", 0, 0, 1, None):
            errors.append(f"host {label} decoy row changed or missing: {row}")
    return {
        "ok": not errors,
        "errors": errors,
        "winner_owner": winner_owner,
        "total_claimers": len(records),
        "winners": len(winners),
    }


def validate_renew_flow(
    *,
    claim: dict[str, Any],
    renew: dict[str, Any],
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    stale_ops: dict[str, Any],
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
    renewed = _json(renew)
    receipt = renewed.get("receipt") or {}
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if renewed.get("renewed") is not True or renewed.get("rejected") is not False:
        errors.append("renew did not commit")
    if (
        receipt.get("fence"),
        receipt.get("attempt"),
        receipt.get("revision"),
        receipt.get("owner"),
    ) != (1, 1, 3, initial.get("owner")):
        errors.append("renewed receipt fence/attempt/revision/owner mismatch")
    if not (receipt.get("lease_until_ms") or 0) > (initial.get("lease_until_ms") or 0):
        errors.append("renew did not extend lease_until_ms")
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        if (
            row.get("status"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
            row.get("lease_until_ms"),
        ) != (
            "claimed",
            1,
            1,
            3,
            initial.get("owner"),
            receipt.get("lease_until_ms"),
        ):
            errors.append(f"host {label} row after renew mismatch: {row}")
    stale = _json(stale_ops)
    for op in ("renew", "ack", "release", "ack_with_messages"):
        if stale.get(f"{op}_rejected") is not True:
            errors.append(f"pre-renew stale {op} not rejected")
        if stale.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"pre-renew stale {op} class {stale.get(f'{op}_error_type')!r}")
    if stale.get("successor_rows") != [None]:
        errors.append("stale pre-renew ack_with_messages inserted successor")
    stale_row = stale.get("row") or {}
    if (
        stale_row.get("status"),
        stale_row.get("revision"),
        stale_row.get("fence"),
    ) != ("claimed", 3, 1):
        errors.append("stale pre-renew operations mutated row")
    if _json(ack).get("committed") is not True:
        errors.append("ack with renewed receipt failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (row.get("status"), row.get("result"), row.get("revision"), row.get("fence")) != (
            "acked",
            expected_result,
            4,
            1,
        ):
            errors.append(f"host {label} final renewed row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} renewed successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_takeover_flow(
    *,
    claim: dict[str, Any],
    reclaim: dict[str, Any],
    stale_ops: dict[str, Any],
    renew: dict[str, Any],
    observed_b: dict[str, Any],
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
    reclaim_json = _json(reclaim)
    reclaimed = reclaim_json.get("receipt") or {}
    if reclaim_json.get("ok") is not True or not reclaimed:
        errors.append("reclaim-specific did not return a receipt")
    if (
        reclaimed.get("owner"),
        reclaimed.get("fence"),
        reclaimed.get("attempt"),
        reclaimed.get("revision"),
    ) != ("same-agent", 2, 2, 4):
        errors.append("reclaim-specific receipt fence/attempt/revision/owner mismatch")
    if (reclaimed.get("lease_until_ms") or 0) <= (initial.get("lease_until_ms") or 0):
        errors.append("reclaim receipt lease not later than expired claim")
    stale = _json(stale_ops)
    for op in ("renew", "ack", "release", "ack_with_messages"):
        if stale.get(f"{op}_rejected") is not True:
            errors.append(f"expired/takeover stale {op} not rejected")
        if stale.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"expired/takeover stale {op} class {stale.get(f'{op}_error_type')!r}")
    if stale.get("successor_rows") != [None]:
        errors.append("stale takeover ack_with_messages inserted successor")
    stale_row = stale.get("row") or {}
    if (
        stale_row.get("status"),
        stale_row.get("fence"),
        stale_row.get("attempt"),
        stale_row.get("revision"),
        stale_row.get("claim_owner"),
    ) != ("claimed", 2, 2, 4, "same-agent"):
        errors.append(f"takeover row mismatch after stale ops: {stale_row}")
    renewed = _json(renew)
    receipt2 = renewed.get("receipt") or {}
    if renewed.get("renewed") is not True or renewed.get("rejected") is not False:
        errors.append("renew on reclaimed receipt failed")
    if (
        receipt2.get("fence"),
        receipt2.get("attempt"),
        receipt2.get("revision"),
        receipt2.get("owner"),
    ) != (2, 2, 5, "same-agent"):
        errors.append("renewed takeover receipt mismatch")
    if (receipt2.get("lease_until_ms") or 0) <= (reclaimed.get("lease_until_ms") or 0):
        errors.append("renew on takeover did not extend lease")
    observed = _row(observed_b)
    if (
        observed.get("status"),
        observed.get("revision"),
        observed.get("fence"),
        observed.get("lease_until_ms"),
    ) != ("claimed", 5, 2, receipt2.get("lease_until_ms")):
        errors.append(f"other host did not observe renewed takeover state: {observed}")
    if _json(ack).get("committed") is not True:
        errors.append("ack with renewed takeover receipt failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (row.get("status"), row.get("result"), row.get("revision")) != (
            "acked",
            expected_result,
            6,
        ):
            errors.append(f"host {label} final takeover row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} takeover successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_renew_ambiguous_flow(
    *,
    claim: dict[str, Any],
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    retry: dict[str, Any],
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
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("ambiguous renew client was not SIGKILLed")
    if not marker or marker.get("event") != "renew_committed_before_kill":
        errors.append("renew commit marker missing")
    rows = []
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        rows.append(row)
        if (
            row.get("status"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
        ) != ("claimed", 1, 1, 3, initial.get("owner")):
            errors.append(f"host {label} did not observe committed renew: {row}")
        if (row.get("lease_until_ms") or 0) <= (initial.get("lease_until_ms") or 0):
            errors.append(f"host {label} lease not extended after committed renew")
    retry_json = _json(retry)
    if retry_json.get("rejected") is not True:
        errors.append("old receipt retry after committed renew was not rejected")
    if retry_json.get("error_type") != "ContractStale":
        errors.append(f"old receipt retry class {retry_json.get('error_type')!r}")
    retry_row = retry_json.get("row") or {}
    if retry_row.get("revision") != 3:
        errors.append("old receipt retry mutated revision after ambiguous commit")
    if _json(ack).get("committed") is not True:
        errors.append("ack with observed recovered receipt failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (row.get("status"), row.get("result"), row.get("revision")) != (
            "acked",
            expected_result,
            4,
        ):
            errors.append(f"host {label} final ambiguous renew row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} ambiguous renew successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_supersede_flow(
    *,
    claim: dict[str, Any],
    wrong_revision: dict[str, Any],
    supersede: dict[str, Any],
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    stale_ops: dict[str, Any],
    claim_specific: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_body: str,
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    wrong = _json(wrong_revision)
    if wrong.get("rejected") is not True or wrong.get("error_type") != "ContractStale":
        errors.append("wrong expected_revision supersede not rejected ContractStale")
    wrong_row = wrong.get("row") or {}
    if (
        wrong_row.get("body"),
        wrong_row.get("status"),
        wrong_row.get("fence"),
        wrong_row.get("attempt"),
        wrong_row.get("revision"),
        wrong_row.get("claim_owner"),
    ) != ("v1", "claimed", 1, 1, 2, "holder-A"):
        errors.append(f"wrong-revision supersede mutated row: {wrong_row}")
    sup = _json(supersede)
    if sup.get("superseded") is not True or sup.get("rejected") is not False:
        errors.append("cross-host supersede did not commit")
    sup_row = sup.get("row") or {}
    if (
        sup_row.get("body"),
        sup_row.get("status"),
        sup_row.get("fence"),
        sup_row.get("attempt"),
        sup_row.get("revision"),
        sup_row.get("claim_owner"),
        sup_row.get("lease_until_ms"),
    ) != (expected_body, "pending", 2, 0, 3, None, None):
        errors.append(f"supersede returned unexpected row: {sup_row}")
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        if (
            row.get("body"),
            row.get("status"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
        ) != (expected_body, "pending", 2, 0, 3, None):
            errors.append(f"host {label} supersede visibility mismatch: {row}")
    stale = _json(stale_ops)
    for op in ("renew", "ack", "release", "ack_with_messages"):
        if stale.get(f"{op}_rejected") is not True:
            errors.append(f"old holder stale {op} after supersede not rejected")
        if stale.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"old holder stale {op} class {stale.get(f'{op}_error_type')!r}")
    if stale.get("successor_rows") != [None]:
        errors.append("stale old-holder ack_with_messages inserted successor")
    stale_row = stale.get("row") or {}
    if (stale_row.get("status"), stale_row.get("revision"), stale_row.get("fence")) != (
        "pending",
        3,
        2,
    ):
        errors.append("old holder stale ops mutated superseded row")
    cs = _json(claim_specific)
    cs_receipt = cs.get("receipt") or {}
    if cs.get("claimed") is not True:
        errors.append("claim_specific after supersede did not claim")
    if (
        cs_receipt.get("fence"),
        cs_receipt.get("attempt"),
        cs_receipt.get("revision"),
        cs_receipt.get("owner"),
    ) != (3, 1, 4, "holder-B"):
        errors.append("claim_specific after supersede receipt mismatch")
    cs_row = cs.get("row") or {}
    if (
        cs_row.get("body"),
        cs_row.get("status"),
        cs_row.get("claim_owner"),
    ) != (expected_body, "claimed", "holder-B"):
        errors.append(f"claim_specific after supersede row mismatch: {cs_row}")
    if _json(ack).get("committed") is not True:
        errors.append("ack after supersede reclaim failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (row.get("status"), row.get("result"), row.get("revision")) != (
            "acked",
            expected_result,
            5,
        ):
            errors.append(f"host {label} final supersede row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} supersede successor not pending")
    return {"ok": not errors, "errors": errors}


def validate_supersede_ambiguous_flow(
    *,
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    status_a: dict[str, Any],
    status_b: dict[str, Any],
    retry: dict[str, Any],
    claim_specific: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_body: str,
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("ambiguous supersede client was not SIGKILLed")
    if not marker or marker.get("event") != "supersede_committed_before_kill":
        errors.append("supersede commit marker missing")
    for label, res in (("A", status_a), ("B", status_b)):
        row = _row(res)
        if (
            row.get("body"),
            row.get("status"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("claim_owner"),
        ) != (expected_body, "pending", 1, 0, 2, None):
            errors.append(f"host {label} did not observe committed supersede: {row}")
    retry_json = _json(retry)
    if retry_json.get("rejected") is not True or retry_json.get("error_type") != "ContractStale":
        errors.append("retry with old expected_revision was not rejected ContractStale")
    retry_row = retry_json.get("row") or {}
    if (
        retry_row.get("body"),
        retry_row.get("status"),
        retry_row.get("revision"),
        retry_row.get("fence"),
    ) != (expected_body, "pending", 2, 1):
        errors.append("old expected_revision retry mutated superseded row")
    cs = _json(claim_specific)
    cs_receipt = cs.get("receipt") or {}
    if cs.get("claimed") is not True:
        errors.append("claim_specific after ambiguous supersede failed")
    if (
        cs_receipt.get("fence"),
        cs_receipt.get("attempt"),
        cs_receipt.get("revision"),
    ) != (2, 1, 3):
        errors.append("claim_specific after ambiguous supersede receipt mismatch")
    if _json(ack).get("committed") is not True:
        errors.append("ack after ambiguous supersede failed")
    for label, res in (("A", final_a), ("B", final_b)):
        row = _row(res)
        if (row.get("status"), row.get("result"), row.get("revision")) != (
            "acked",
            expected_result,
            4,
        ):
            errors.append(f"host {label} final ambiguous supersede row mismatch: {row}")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _row(res)
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} ambiguous supersede successor not pending")
    return {"ok": not errors, "errors": errors}


def _run_suite(
    host: str,
    kind: str,
    work_root: str,
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
) -> dict[str, Any]:
    res = lease_client(
        host,
        work_root,
        ["suite", "--kind", kind],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
        timeout=45.0,
    )
    validation = validate_contract_suite(res["json"])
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


def scenario_claim_specific_race(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds, claimers
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        target = f"lease-race-target-{runid}-{seed}"
        decoy = f"lease-race-decoy-{runid}-{seed}"
        rec = f"lease-race-rec-{runid}-{seed}"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", decoy, "--recipient", rec, "--body", "decoy"], password, pg_ip=pg_ip, pg_port=pg_port)
        lease_client(host_b, work_root_b, ["enqueue", "--message-id", target, "--recipient", rec, "--body", f"target-{seed}"], password, pg_ip=pg_ip, pg_port=pg_port)
        now_res = _status(host_a, work_root_a, target, password, pg_ip=pg_ip, pg_port=pg_port)
        now_ms = _json(now_res).get("server_now_ms")
        if not isinstance(now_ms, int):
            errors.append(f"seed {seed}: server-now unavailable")
            records.append({"seed": seed, "ok": False, "error": "server-now unavailable"})
            continue
        start_at = now_ms + 4000
        common = [
            "claim-specific-race", "--message-id", target, "--recipient", rec,
            "--lease-ms", "5000", "--claimers", str(claimers), "--start-at-ms", str(start_at),
        ]
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(lease_client, host_a, work_root_a, [*common, "--owner-prefix", "A"], password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
            fut_b = pool.submit(lease_client, host_b, work_root_b, [*common, "--owner-prefix", "B"], password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
            res_a, res_b = fut_a.result(), fut_b.result()
        target_a = _status(host_a, work_root_a, target, password, pg_ip=pg_ip, pg_port=pg_port)
        target_b = _status(host_b, work_root_b, target, password, pg_ip=pg_ip, pg_port=pg_port)
        decoy_a = _status(host_a, work_root_a, decoy, password, pg_ip=pg_ip, pg_port=pg_port)
        decoy_b = _status(host_b, work_root_b, decoy, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_claim_specific_race(
            res_a=res_a, res_b=res_b, target_a=target_a, target_b=target_b,
            decoy_a=decoy_a, decoy_b=decoy_b,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "start_at_ms": start_at,
            "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
            "host_a": res_a, "host_b": res_b,
            "target_a": target_a, "target_b": target_b,
            "decoy_a": decoy_a, "decoy_b": decoy_b,
        })
    return {"name": "claim_specific_race_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_renew_cross_host(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg, succ = f"lease-renew-{runid}-{seed}", f"lease-renew-succ-{runid}-{seed}"
        rec = f"lease-renew-rec-{runid}-{seed}"
        result = f"renew-result-{seed}"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", f"payload-{seed}"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = lease_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "holder-A", "--lease-ms", "4000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        renew = lease_client(host_b, work_root_b, ["renew", *_receipt_arg(receipt), "--lease-ms", "8000", "--out-receipt-file", f"{work_root_b}/receipts/{msg}-ren.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        renewed = _json(renew).get("receipt") or {}
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        drafts = _successors_json([(rec, f"renew-successor-{seed}", succ)])
        stale = lease_client(host_b, work_root_b, ["stale-lease-ops", *_receipt_arg(receipt), "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        ack = lease_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(renewed), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_renew_flow(
            claim=claim, renew=renew, status_a=status_a, status_b=status_b,
            stale_ops=stale, ack=ack, final_a=final_a, final_b=final_b,
            successor_a=succ_a, successor_b=succ_b,
            expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "renew": renew, "status_a": status_a, "status_b": status_b,
            "stale_ops": stale, "ack": ack, "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "renew_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_renew_expiry_takeover(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg, succ = f"lease-take-{runid}-{seed}", f"lease-take-succ-{runid}-{seed}"
        rec = f"lease-take-rec-{runid}-{seed}"
        result = f"takeover-result-{seed}"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", f"payload-{seed}"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = lease_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "same-agent", "--lease-ms", "1200", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        reclaim = lease_client(host_b, work_root_b, ["reclaim-specific", "--message-id", msg, "--recipient", rec, "--owner", "same-agent", "--lease-ms", "6000", "--timeout-s", "10", "--receipt-file", f"{work_root_b}/receipts/{msg}-reclaim.json"], password, pg_ip=pg_ip, pg_port=pg_port, timeout=40.0)
        reclaimed = _json(reclaim).get("receipt") or {}
        drafts = _successors_json([(rec, f"takeover-successor-{seed}", succ)])
        stale = lease_client(host_a, work_root_a, ["stale-lease-ops", *_receipt_arg(receipt), "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        renew = lease_client(host_a, work_root_a, ["renew", *_receipt_arg(reclaimed), "--lease-ms", "6000", "--out-receipt-file", f"{work_root_a}/receipts/{msg}-ren.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        renewed = _json(renew).get("receipt") or {}
        observed_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        ack = lease_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(renewed), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_takeover_flow(
            claim=claim, reclaim=reclaim, stale_ops=stale, renew=renew,
            observed_b=observed_b, ack=ack, final_a=final_a, final_b=final_b,
            successor_a=succ_a, successor_b=succ_b,
            expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "reclaim": reclaim, "stale_ops": stale, "renew": renew,
            "observed_b": observed_b, "ack": ack, "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "renew_expiry_takeover_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_renew_ambiguous(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg, succ = f"lease-unc-renew-{runid}-{seed}", f"lease-unc-renew-succ-{runid}-{seed}"
        rec = f"lease-unc-renew-rec-{runid}-{seed}"
        result = f"unc-renew-result-{seed}"
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", f"payload-{seed}"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = lease_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "unc-A", "--lease-ms", "4000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        crash = lease_client(host_b, work_root_b, ["renew", *_receipt_arg(receipt), "--lease-ms", "8000", "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port, timeout=30.0)
        marker = _read_marker(host_b, marker_path)
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        retry = lease_client(host_a, work_root_a, ["renew", *_receipt_arg(receipt), "--lease-ms", "8000"], password, pg_ip=pg_ip, pg_port=pg_port)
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
        drafts = _successors_json([(rec, f"unc-renew-successor-{seed}", succ)])
        ack = lease_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(recovered), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_renew_ambiguous_flow(
            claim=claim, crash=crash, marker=marker, status_a=status_a,
            status_b=status_b, retry=retry, ack=ack, final_a=final_a,
            final_b=final_b, successor_a=succ_a, successor_b=succ_b,
            expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "crash": crash, "marker": marker,
            "status_a": status_a, "status_b": status_b, "retry": retry,
            "recovered_receipt": recovered, "ack": ack,
            "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "renew_ambiguous_commit_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_supersede_cross_host(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg, succ = f"lease-sup-{runid}-{seed}", f"lease-sup-succ-{runid}-{seed}"
        rec = f"lease-sup-rec-{runid}-{seed}"
        body2 = f"v2-{seed}"
        result = f"supersede-result-{seed}"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "v1"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = lease_client(host_a, work_root_a, ["claim", "--recipient", rec, "--owner", "holder-A", "--lease-ms", "8000", "--receipt-file", f"{work_root_a}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt0 = _json(claim).get("receipt") or {}
        wrong = lease_client(host_b, work_root_b, ["supersede", "--message-id", msg, "--body", "bad", "--expected-revision", "1"], password, pg_ip=pg_ip, pg_port=pg_port)
        supersede = lease_client(host_b, work_root_b, ["supersede", "--message-id", msg, "--body", body2, "--expected-revision", "2"], password, pg_ip=pg_ip, pg_port=pg_port)
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        drafts = _successors_json([(rec, f"supersede-successor-{seed}", succ)])
        stale = lease_client(host_a, work_root_a, ["stale-lease-ops", *_receipt_arg(receipt0), "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        claim_specific = lease_client(host_b, work_root_b, ["claim-specific", "--message-id", msg, "--recipient", rec, "--owner", "holder-B", "--lease-ms", "6000", "--receipt-file", f"{work_root_b}/receipts/{msg}-b.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt1 = _json(claim_specific).get("receipt") or {}
        ack = lease_client(host_a, work_root_a, ["ack-successors", *_receipt_arg(receipt1), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_supersede_flow(
            claim=claim, wrong_revision=wrong, supersede=supersede,
            status_a=status_a, status_b=status_b, stale_ops=stale,
            claim_specific=claim_specific, ack=ack, final_a=final_a,
            final_b=final_b, successor_a=succ_a, successor_b=succ_b,
            expected_body=body2, expected_result=result, successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "wrong_revision": wrong, "supersede": supersede,
            "status_a": status_a, "status_b": status_b, "stale_ops": stale,
            "claim_specific": claim_specific, "ack": ack,
            "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "supersede_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_supersede_ambiguous(
    *, host_a, host_b, work_root_a, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg, succ = f"lease-unc-sup-{runid}-{seed}", f"lease-unc-sup-succ-{runid}-{seed}"
        rec = f"lease-unc-sup-rec-{runid}-{seed}"
        body2 = f"v2-{seed}"
        result = f"unc-supersede-result-{seed}"
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        lease_client(host_a, work_root_a, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "v1"], password, pg_ip=pg_ip, pg_port=pg_port)
        crash = lease_client(host_b, work_root_b, ["supersede", "--message-id", msg, "--body", body2, "--expected-revision", "1", "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port, timeout=30.0)
        marker = _read_marker(host_b, marker_path)
        status_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        retry = lease_client(host_a, work_root_a, ["supersede", "--message-id", msg, "--body", "duplicate", "--expected-revision", "1"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim_specific = lease_client(host_a, work_root_a, ["claim-specific", "--message-id", msg, "--recipient", rec, "--owner", "holder-A", "--lease-ms", "6000", "--receipt-file", f"{work_root_a}/receipts/{msg}-a.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim_specific).get("receipt") or {}
        drafts = _successors_json([(rec, f"unc-supersede-successor-{seed}", succ)])
        ack = lease_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_supersede_ambiguous_flow(
            crash=crash, marker=marker, status_a=status_a, status_b=status_b,
            retry=retry, claim_specific=claim_specific, ack=ack,
            final_a=final_a, final_b=final_b, successor_a=succ_a,
            successor_b=succ_b, expected_body=body2, expected_result=result,
            successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "crash": crash, "marker": marker, "status_a": status_a,
            "status_b": status_b, "retry": retry,
            "claim_specific": claim_specific, "ack": ack,
            "final_a": final_a, "final_b": final_b,
            "successor_a": succ_a, "successor_b": succ_b,
        })
    return {"name": "supersede_ambiguous_commit_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def _parse_seeds(text: str) -> list[int]:
    seeds = [int(part.strip()) for part in text.split(",") if part.strip()]
    if not seeds:
        raise ValueError("at least one seed is required")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique")
    return seeds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(HERE / "results" / "lease_study.json"))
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
    parser.add_argument("--claimers-per-host", type=int, default=8)
    parser.add_argument("--allow-dirty", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    commit = args.commit or git("rev-parse", "HEAD")
    dirty = source_dirty_for_study()
    if dirty and not args.allow_dirty:
        raise SystemExit("research/backend_contract study source is dirty; commit first")
    seeds = _parse_seeds(args.seeds)
    if args.claimers_per_host != 8:
        raise SystemExit("predeclared claimer budget is 8 per host")
    pg_host_ip = args.pg_host_ip or args.host_a_ip
    runid = (
        dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ").lower()
        + "-"
        + secrets.token_hex(3)
    )
    work_root_a = f"/tmp/mansio-rq3-lease-{runid}-a"
    work_root_b = f"/tmp/mansio-rq3-lease-{runid}-b"
    container = f"mansio-lease-pg-{runid}"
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
                    scenarios["sqlite_lease_monolith"] = _run_suite(args.host_a, "sqlite", work_root_a, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["sqlite_lease_buttercup"] = _run_suite(args.host_b, "sqlite", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["postgres_lease_monolith"] = _run_suite(args.host_a, "postgres", work_root_a, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["postgres_lease_buttercup"] = _run_suite(args.host_b, "postgres", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    common = dict(host_a=args.host_a, host_b=args.host_b, work_root_a=work_root_a, work_root_b=work_root_b, password=password, pg_ip=pg_host_ip, pg_port=args.pg_port, runid=runid, seeds=seeds)
                    scenarios["claim_specific_race_cross_host"] = scenario_claim_specific_race(claimers=args.claimers_per_host, **common)
                    scenarios["renew_cross_host"] = scenario_renew_cross_host(**common)
                    scenarios["renew_expiry_takeover_cross_host"] = scenario_renew_expiry_takeover(**common)
                    scenarios["renew_ambiguous_commit_cross_host"] = scenario_renew_ambiguous(**common)
                    scenarios["supersede_cross_host"] = scenario_supersede_cross_host(**common)
                    scenarios["supersede_ambiguous_commit_cross_host"] = scenario_supersede_ambiguous(**common)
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
        scenarios.get("renew_ambiguous_commit_cross_host", {}).get("rounds", [])
        + scenarios.get("supersede_ambiguous_commit_cross_host", {}).get("rounds", [])
    )
    sigkill_markers_ok = sum(
        1
        for rec in sigkill_rounds
        if isinstance(rec.get("marker"), dict)
        and rec["marker"].get("event") in {
            "renew_committed_before_kill",
            "supersede_committed_before_kill",
        }
    )
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq1_rq3_lease_supersession_cross_host_study",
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
            "claimers_per_host": args.claimers_per_host,
            "lease_ms_range": [1200, 8000],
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
                "Additive lease-maintenance and supersession subset: "
                "claim_specific named-message claim, renew lease extension "
                "with revision fencing, and supersede body replacement with "
                "expected-revision and holder fencing, on top of core and "
                "H3.6 contract APIs."
            ),
            "failure_injection": (
                "SIGKILL immediately after committed renew or supersede and "
                "before client output (ambiguous commit); lease expiry and "
                "cross-host reclaim-specific takeover (same owner id); wrong "
                "expected_revision and stale-receipt fencing; concurrent "
                "claim_specific across both hosts (8 claimers/host)."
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
            "claim_specific_claims": sum(
                int((rec.get("validation") or {}).get("total_claimers", 0))
                for rec in scenarios.get("claim_specific_race_cross_host", {}).get(
                    "rounds", []
                )
            ),
            "sigkill_injections": len(sigkill_rounds),
            "sigkill_markers_ok": sigkill_markers_ok,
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
