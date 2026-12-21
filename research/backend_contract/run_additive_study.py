#!/usr/bin/env python3
"""Bounded two-host additive-L1 contract study: SQLite local vs PostgreSQL remote.

Extends the core-contract study with atomic ack_with_messages, release, and
fenced_transaction across a shared PostgreSQL 16 container over LAN TCP.
Injects SIGKILL, pg_terminate_backend session loss, commit-response loss, and
lease-expiry stale fencing. Does not test or claim partition/failover behavior.
"""

from __future__ import annotations

import argparse
import datetime as dt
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
SCRIPT_FILES = [
    "contract_core.py",
    "sqlite_backend.py",
    "pg_backend.py",
    "test_backend_contract.py",
    "test_additive_contract.py",
    "multihost_client.py",
    "run_multihost_study.py",
    "additive_client.py",
    "run_additive_study.py",
    "tests/test_additive_helpers.py",
    "tests/test_multihost_helpers.py",
]


def sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True, timeout=10
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def source_dirty_for_study() -> bool:
    pods = [f"research/backend_contract/{name}" for name in SCRIPT_FILES]
    pods.extend(
        [
            "research/backend_contract/tests",
            "research/backend_contract/results",
        ]
    )
    out = git("status", "--porcelain", "--", *pods)
    return bool(out and out != "unknown")


def additive_shell(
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
        f"exec {py} -m research.backend_contract.additive_client {shlex.join(client_args)}"
    )


def additive_client(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 30.0,
) -> dict[str, Any]:
    cmd = additive_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
    res = ssh_run(host, cmd, stdin_text=password + "\n", timeout=timeout)
    data = parse_last_json(res["stdout"])
    res["json"] = data
    res["ok"] = res["returncode"] == 0 and data is not None and data.get("ok") is not False
    return res


def start_holder(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 10.0,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    cmd = additive_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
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


def kill_remote(host: str, pid: int) -> dict[str, Any]:
    kill = ssh_run(host, f"kill -9 {int(pid)}", timeout=10.0)
    check: dict[str, Any] = {}
    attempts = 0
    for _ in range(20):
        attempts += 1
        check = ssh_run(
            host,
            f"if kill -0 {int(pid)} 2>/dev/null; then echo alive; else echo gone; fi",
            timeout=10.0,
        )
        if check["stdout"].strip() == "gone":
            break
        time.sleep(0.05)
    return {
        "kill_ok": kill["returncode"] == 0,
        "process_gone": check.get("stdout", "").strip() == "gone",
        "attempts": attempts,
    }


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


def _json(res: dict[str, Any]) -> dict[str, Any]:
    return res.get("json") if isinstance(res.get("json"), dict) else {}


def _row_status(res: dict[str, Any]) -> tuple[Any, Any]:
    data = _json(res)
    row = data.get("row") or {}
    return row.get("status"), row.get("result")


def validate_ack_flow(
    *,
    commit: dict[str, Any],
    status_a_trigger: dict[str, Any],
    status_b_trigger: dict[str, Any],
    status_a_successor: dict[str, Any],
    status_b_successor: dict[str, Any],
    replay: dict[str, Any],
    conflict_replay: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    commit_json = _json(commit)
    if commit_json.get("committed") is not True:
        errors.append("normal ack_with_messages did not commit")
    if status_a_trigger.get("json", {}).get("row", {}).get("status") != "acked":
        errors.append("host A trigger not acked")
    if status_b_trigger.get("json", {}).get("row", {}).get("status") != "acked":
        errors.append("host B trigger not acked")
    for label, res in (
        ("A", status_a_trigger),
        ("B", status_b_trigger),
    ):
        row = _json(res).get("row") or {}
        if row.get("result") != expected_result:
            errors.append(f"host {label} trigger result mismatch")
    for label, res in (("A", status_a_successor), ("B", status_b_successor)):
        row = _json(res).get("row") or {}
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} successor not pending")
        if row.get("fence") != 0 or row.get("attempt") != 0 or row.get("revision") != 1:
            errors.append(f"host {label} successor fields unexpected")
    if _json(replay).get("committed") is not True:
        errors.append("idempotent successor replay failed")
    if _json(conflict_replay).get("rejected") is not True or _json(conflict_replay).get(
        "error_type"
    ) != "ContractConflict":
        errors.append("conflicting successor replay was not rejected with ContractConflict")
    return {"ok": not errors, "errors": errors}


def validate_ack_conflict_rollback(
    *,
    conflict: dict[str, Any],
    trigger_after: dict[str, Any],
    new_successor_after: dict[str, Any],
    existing_after: dict[str, Any],
) -> dict[str, Any]:
    errors: list[str] = []
    c = _json(conflict)
    if c.get("rejected") is not True or c.get("error_type") != "ContractConflict":
        errors.append("conflicting ack_with_messages not rejected with ContractConflict")
    trigger = _json(trigger_after).get("row") or {}
    if trigger.get("status") != "claimed" or trigger.get("result") is not None:
        errors.append("trigger ACK was not rolled back")
    if _json(new_successor_after).get("row") is not None:
        errors.append("first valid successor was not rolled back")
    existing = _json(existing_after).get("row") or {}
    if existing.get("status") != "pending":
        errors.append("pre-existing conflicting message changed")
    return {"ok": not errors, "errors": errors}


def validate_release_flow(
    *,
    release: dict[str, Any],
    stale_before: dict[str, Any],
    status_after_release: dict[str, Any],
    reclaim: dict[str, Any],
    stale_after: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    rel = _json(release)
    row = rel.get("row") or {}
    if rel.get("released") is not True or row.get("status") != "pending":
        errors.append("live release did not return pending")
    if row.get("fence") != 2 or row.get("revision") != 3:
        errors.append("release fence/revision mismatch")
    if _json(status_after_release).get("row", {}).get("status") != "pending":
        errors.append("other host did not observe pending after release")
    pre = _json(stale_before)
    for op in ("ack_with_messages", "release", "ack"):
        if pre.get(f"{op}_rejected") is not True:
            errors.append(f"stale {op} not rejected before reclaim")
        if pre.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"stale {op} error type {pre.get(f'{op}_error_type')!r}")
    if pre.get("successor_rows") != [None]:
        errors.append("stale ack_with_messages inserted a successor")
    rec = _json(reclaim).get("receipt") or {}
    if rec.get("fence") != 3 or rec.get("attempt") != 2 or rec.get("revision") != 4:
        errors.append("reclaim after release fence/attempt/revision mismatch")
    post = _json(stale_after)
    for op in ("ack_with_messages", "release", "ack"):
        if post.get(f"{op}_rejected") is not True:
            errors.append(f"stale {op} not rejected after reclaim")
        if post.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"stale-after {op} error type {post.get(f'{op}_error_type')!r}")
    if _json(ack).get("committed") is not True:
        errors.append("reclaimer ack_with_messages failed")
    for label, res in (("A", final_a), ("B", final_b)):
        status, result = _row_status(res)
        if status != "acked" or result != expected_result:
            errors.append(f"host {label} final trigger status/result mismatch")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _json(res).get("row") or {}
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} successor not pending after release flow")
    return {"ok": not errors, "errors": errors}


def validate_timeout_flow(
    *,
    marker: dict[str, Any],
    journal_before: dict[str, Any],
    terminate: dict[str, Any],
    holder_exit: dict[str, Any],
    journal_after: dict[str, Any],
    reclaim: dict[str, Any],
    stale: dict[str, Any],
    ack: dict[str, Any],
    final_a: dict[str, Any],
    final_b: dict[str, Any],
    successor_a: dict[str, Any],
    successor_b: dict[str, Any],
    expected_result: str,
    value: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    if marker.get("event") != "fenced_open":
        errors.append("holder fenced_open marker missing")
    if _json(journal_before).get("count") != 0:
        errors.append("uncommitted journal row visible before termination")
    if _json(terminate).get("terminated") is not True:
        errors.append("pg_terminate_backend did not terminate holder")
    events = parse_json_lines(str(holder_exit.get("stdout", "")))
    if not any(e.get("event") == "connection_lost" for e in events):
        errors.append("holder did not report connection_lost")
    if _json(journal_after).get("count") != 0:
        errors.append("aborted journal row remained after timeout")
    receipt = _json(reclaim).get("receipt") or {}
    if receipt.get("fence") != 2 or receipt.get("attempt") != 2:
        errors.append("timeout reclaim fence/attempt mismatch")
    stale_json = _json(stale)
    for op in ("ack_with_messages", "release", "ack"):
        if stale_json.get(f"{op}_rejected") is not True:
            errors.append(f"stale {op} after timeout not rejected")
        if stale_json.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"stale {op} after timeout type {stale_json.get(f'{op}_error_type')!r}")
    if _json(ack).get("committed") is not True:
        errors.append("reclaimer ack_with_messages after timeout failed")
    for label, res in (("A", final_a), ("B", final_b)):
        status, result = _row_status(res)
        if status != "acked" or result != expected_result:
            errors.append(f"host {label} final trigger status/result mismatch")
    for label, res in (("A", successor_a), ("B", successor_b)):
        row = _json(res).get("row") or {}
        if row.get("id") != successor_id or row.get("status") != "pending":
            errors.append(f"host {label} successor not pending after timeout flow")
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
    res = additive_client(
        host,
        work_root,
        ["suite", "--kind", kind],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
        timeout=200.0,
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
    return additive_client(
        host,
        work_root,
        ["status", "--message-id", msg],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
    )


def scenario_ack_successors(
    *,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"add-ack-{runid}-r{r}"
        succ = f"add-ack-succ-{runid}-r{r}"
        rec = f"add-ack-rec-{runid}-r{r}"
        result = f"ack-result-r{r}"
        existing = f"add-ack-existing-{runid}-r{r}"
        msg2 = f"add-ack2-{runid}-r{r}"
        new_succ = f"add-ack2-succ-{runid}-r{r}"
        rec2 = f"add-ack2-rec-{runid}-r{r}"
        for m, rc, body in (
            (msg, rec, "trigger"),
            (msg2, rec2, "trigger2"),
            (existing, "other-recipient", "existing-body"),
        ):
            additive_client(
                host_a,
                work_root_a,
                ["enqueue", "--message-id", m, "--recipient", rc, "--body", body],
                password,
                pg_ip=pg_ip,
                pg_port=pg_port,
            )
        receipt_a = f"{work_root_a}/receipts/{msg}.json"
        receipt_a2 = f"{work_root_a}/receipts/{msg2}.json"
        claim = additive_client(
            host_a,
            work_root_a,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "holder-A",
             "--lease-ms", "4000", "--receipt-file", receipt_a],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        drafts = _successors_json([(rec, f"successor-r{r}", succ)])
        commit = additive_client(
            host_a,
            work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", drafts],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        s_a_t = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        s_b_t = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        s_a_s = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        s_b_s = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        replay = additive_client(
            host_a,
            work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", drafts],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        conflict_drafts = _successors_json([(rec, "different-body", succ)])
        conflict_replay = additive_client(
            host_a,
            work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", conflict_drafts],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        val1 = validate_ack_flow(
            commit=commit,
            status_a_trigger=s_a_t,
            status_b_trigger=s_b_t,
            status_a_successor=s_a_s,
            status_b_successor=s_b_s,
            replay=replay,
            conflict_replay=conflict_replay,
            expected_result=result,
            successor_id=succ,
        )
        claim2 = additive_client(
            host_a,
            work_root_a,
            ["claim", "--message-id", msg2, "--recipient", rec2, "--owner", "holder-A",
             "--lease-ms", "4000", "--receipt-file", receipt_a2],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        conflict_drafts2 = _successors_json(
            [(rec2, "new", new_succ), ("other-recipient", "conflicting", existing)]
        )
        conflict = additive_client(
            host_a,
            work_root_a,
            ["ack-successors", "--receipt-file", receipt_a2, "--result", "r2",
             "--successors-json", conflict_drafts2],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        trig_after = _status(host_b, work_root_b, msg2, password, pg_ip=pg_ip, pg_port=pg_port)
        new_after = _status(host_b, work_root_b, new_succ, password, pg_ip=pg_ip, pg_port=pg_port)
        existing_after = _status(host_b, work_root_b, existing, password, pg_ip=pg_ip, pg_port=pg_port)
        val2 = validate_ack_conflict_rollback(
            conflict=conflict,
            trigger_after=trig_after,
            new_successor_after=new_after,
            existing_after=existing_after,
        )
        ok = val1["ok"] and val2["ok"]
        if not ok:
            errors.append(f"round {r}: {val1['errors'] + val2['errors']}")
        records.append(
            {
                "round": r,
                "ok": ok,
                "validation_normal": val1,
                "validation_conflict": val2,
                "claim": claim,
                "commit": commit,
                "replay": replay,
                "conflict_replay": conflict_replay,
                "claim2": claim2,
                "conflict": conflict,
                "statuses": {
                    "a_trigger": s_a_t,
                    "b_trigger": s_b_t,
                    "a_successor": s_a_s,
                    "b_successor": s_b_s,
                    "trigger_after_conflict": trig_after,
                    "new_successor_after_conflict": new_after,
                    "existing_after_conflict": existing_after,
                },
            }
        )
    return {"name": "ack_successors_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_release_stale(
    *,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"add-rel-{runid}-r{r}"
        succ = f"add-rel-succ-{runid}-r{r}"
        rec = f"add-rel-rec-{runid}-r{r}"
        result = f"release-result-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_a = f"{work_root_a}/receipts/{msg}-a.json"
        receipt_b = f"{work_root_b}/receipts/{msg}-b.json"
        claim = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "holder-A",
             "--lease-ms", "5000", "--receipt-file", receipt_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        release = additive_client(
            host_a, work_root_a,
            ["release", "--receipt-file", receipt_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        drafts = _successors_json([(rec, f"release-successor-r{r}", succ)])
        stale_before = additive_client(
            host_a, work_root_a,
            ["stale-additive", "--receipt-file", receipt_a, "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        status_after_release = _status(
            host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port
        )
        reclaim = additive_client(
            host_b, work_root_b,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "reclaim-B",
             "--lease-ms", "5000", "--receipt-file", receipt_b],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        stale_after = additive_client(
            host_a, work_root_a,
            ["stale-additive", "--receipt-file", receipt_a, "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        ack = additive_client(
            host_b, work_root_b,
            ["ack-successors", "--receipt-file", receipt_b, "--result", result,
             "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        successor_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        successor_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_release_flow(
            release=release,
            stale_before=stale_before,
            status_after_release=status_after_release,
            reclaim=reclaim,
            stale_after=stale_after,
            ack=ack,
            final_a=final_a,
            final_b=final_b,
            successor_a=successor_a,
            successor_b=successor_b,
            expected_result=result,
            successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"round {r}: {validation['errors']}")
        records.append(
            {
                "round": r,
                "ok": validation["ok"],
                "validation": validation,
                "claim": claim,
                "release": release,
                "stale_before": stale_before,
                "status_after_release": status_after_release,
                "reclaim": reclaim,
                "stale_after": stale_after,
                "ack": ack,
                "final_a": final_a,
                "final_b": final_b,
            }
        )
    return {"name": "release_stale_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def _journal_count(
    host: str, work_root: str, value: str, password: str, *, pg_ip: str, pg_port: int
) -> dict[str, Any]:
    return additive_client(
        host,
        work_root,
        ["journal-count", "--value", value],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
    )


def scenario_fenced_transaction(
    *,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        # Part 1: commit visibility, rollback on exception, cross-host commit count.
        msg = f"add-ft-{runid}-r{r}"
        rec = f"add-ft-rec-{runid}-r{r}"
        val_commit = f"ft-commit-{runid}-r{r}"
        val_rollback = f"ft-rollback-{runid}-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_a = f"{work_root_a}/receipts/{msg}-a.json"
        claim = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "holder-A",
             "--lease-ms", "8000", "--receipt-file", receipt_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        commit = additive_client(
            host_a, work_root_a,
            ["fenced-insert", "--receipt-file", receipt_a, "--value", val_commit, "--mode", "commit"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        count_b_commit = _journal_count(
            host_b, work_root_b, val_commit, password, pg_ip=pg_ip, pg_port=pg_port
        )
        rollback = additive_client(
            host_a, work_root_a,
            ["fenced-insert", "--receipt-file", receipt_a, "--value", val_rollback, "--mode", "raise"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        count_b_rollback = _journal_count(
            host_b, work_root_b, val_rollback, password, pg_ip=pg_ip, pg_port=pg_port
        )
        ack_normal = additive_client(
            host_a, work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", f"ft-result-r{r}",
             "--successors-json", _successors_json([(rec, "done", f"add-ft-succ-{runid}-r{r}")])],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )

        # Part 2: lease expiry during callback rolls back and fences the old receipt.
        msg_exp = f"add-ft-exp-{runid}-r{r}"
        rec_exp = f"add-ft-exp-rec-{runid}-r{r}"
        succ_exp = f"add-ft-exp-succ-{runid}-r{r}"
        val_late = f"ft-late-{runid}-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg_exp, "--recipient", rec_exp, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_exp_a = f"{work_root_a}/receipts/{msg_exp}-a.json"
        receipt_exp_b = f"{work_root_b}/receipts/{msg_exp}-b.json"
        claim_exp = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg_exp, "--recipient", rec_exp, "--owner", "exp-A",
             "--lease-ms", "700", "--receipt-file", receipt_exp_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        expire = additive_client(
            host_a, work_root_a,
            ["fenced-insert", "--receipt-file", receipt_exp_a, "--value", val_late,
             "--mode", "expire", "--sleep-ms", "1000"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        count_late = _journal_count(
            host_b, work_root_b, val_late, password, pg_ip=pg_ip, pg_port=pg_port
        )
        reclaim_exp = additive_client(
            host_b, work_root_b,
            ["reclaim-claim", "--message-id", msg_exp, "--recipient", rec_exp,
             "--owner", "reclaim-B", "--lease-ms", "5000", "--timeout-s", "10",
             "--receipt-file", receipt_exp_b],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        drafts_exp = _successors_json([(rec_exp, "exp-successor", succ_exp)])
        stale_exp = additive_client(
            host_a, work_root_a,
            ["stale-additive", "--receipt-file", receipt_exp_a, "--successors-json", drafts_exp],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        ack_exp = additive_client(
            host_b, work_root_b,
            ["ack-successors", "--receipt-file", receipt_exp_b,
             "--result", f"exp-result-r{r}", "--successors-json", drafts_exp],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        final_exp_a = _status(host_a, work_root_a, msg_exp, password, pg_ip=pg_ip, pg_port=pg_port)
        final_exp_b = _status(host_b, work_root_b, msg_exp, password, pg_ip=pg_ip, pg_port=pg_port)

        # Part 3: SIGKILL while a fenced transaction is open rolls back.
        msg_kill = f"add-ft-kill-{runid}-r{r}"
        rec_kill = f"add-ft-kill-rec-{runid}-r{r}"
        succ_kill = f"add-ft-kill-succ-{runid}-r{r}"
        val_kill = f"ft-kill-{runid}-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg_kill, "--recipient", rec_kill, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_kill_a = f"{work_root_a}/receipts/{msg_kill}-a.json"
        receipt_kill_b = f"{work_root_b}/receipts/{msg_kill}-b.json"
        claim_kill = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg_kill, "--recipient", rec_kill, "--owner", "kill-A",
             "--lease-ms", "1000", "--receipt-file", receipt_kill_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        try:
            holder, marker_kill = start_holder(
                host_a, work_root_a,
                ["fenced-insert", "--receipt-file", receipt_kill_a, "--value", val_kill,
                 "--mode", "hold-kill"],
                password, pg_ip=pg_ip, pg_port=pg_port,
            )
        except Exception as exc:  # noqa: BLE001
            holder = None
            marker_kill = {"error": f"{type(exc).__name__}: {exc}"}
        count_kill_open = _journal_count(
            host_b, work_root_b, val_kill, password, pg_ip=pg_ip, pg_port=pg_port
        )
        if holder is not None:
            kill = kill_remote(host_a, int(marker_kill["pid"]))
            holder_exit = wait_proc(holder, timeout=10.0)
        else:
            kill = {"kill_ok": False, "process_gone": False}
            holder_exit = {}
        count_kill_closed = _journal_count(
            host_b, work_root_b, val_kill, password, pg_ip=pg_ip, pg_port=pg_port
        )
        reclaim_kill = additive_client(
            host_b, work_root_b,
            ["reclaim-claim", "--message-id", msg_kill, "--recipient", rec_kill,
             "--owner", "reclaim-B", "--lease-ms", "5000", "--timeout-s", "10",
             "--receipt-file", receipt_kill_b],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        drafts_kill = _successors_json([(rec_kill, "kill-successor", succ_kill)])
        stale_kill = additive_client(
            host_a, work_root_a,
            ["stale-additive", "--receipt-file", receipt_kill_a, "--successors-json", drafts_kill],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        ack_kill = additive_client(
            host_b, work_root_b,
            ["ack-successors", "--receipt-file", receipt_kill_b,
             "--result", f"kill-result-r{r}", "--successors-json", drafts_kill],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        final_kill_a = _status(host_a, work_root_a, msg_kill, password, pg_ip=pg_ip, pg_port=pg_port)
        final_kill_b = _status(host_b, work_root_b, msg_kill, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_kill_b = _status(host_b, work_root_b, succ_kill, password, pg_ip=pg_ip, pg_port=pg_port)

        # Part 4: commit then SIGKILL (lost commit response; outcome must be visible/idempotent).
        msg_unc = f"add-ft-unc-{runid}-r{r}"
        rec_unc = f"add-ft-unc-rec-{runid}-r{r}"
        succ_unc = f"add-ft-unc-succ-{runid}-r{r}"
        val_unc = f"ft-unc-{runid}-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg_unc, "--recipient", rec_unc, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_unc = f"{work_root_a}/receipts/{msg_unc}-a.json"
        claim_unc = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg_unc, "--recipient", rec_unc, "--owner", "unc-A",
             "--lease-ms", "8000", "--receipt-file", receipt_unc],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        unc_res = additive_client(
            host_a, work_root_a,
            ["fenced-insert", "--receipt-file", receipt_unc, "--value", val_unc,
             "--mode", "commit-crash"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        count_unc_b = _journal_count(
            host_b, work_root_b, val_unc, password, pg_ip=pg_ip, pg_port=pg_port
        )
        count_unc_a = _journal_count(
            host_a, work_root_a, val_unc, password, pg_ip=pg_ip, pg_port=pg_port
        )
        ack_unc = additive_client(
            host_a, work_root_a,
            ["ack-successors", "--receipt-file", receipt_unc, "--result", f"unc-result-r{r}",
             "--successors-json", _successors_json([(rec_unc, "unc-done", succ_unc)])],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        final_unc_a = _status(host_a, work_root_a, msg_unc, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_unc_b = _status(host_b, work_root_b, succ_unc, password, pg_ip=pg_ip, pg_port=pg_port)

        errors_round: list[str] = []
        if _json(commit).get("committed") is not True:
            errors_round.append("fenced commit did not commit")
        if _json(count_b_commit).get("count") != 1:
            errors_round.append("cross-host committed journal row not visible once")
        if _json(rollback).get("committed") is not False or _json(rollback).get(
            "error_type"
        ) != "RuntimeError":
            errors_round.append("fenced callback exception did not roll back")
        if _json(count_b_rollback).get("count") != 0:
            errors_round.append("rolled-back journal row visible")
        if _json(ack_normal).get("committed") is not True:
            errors_round.append("normal ack after fenced commit failed")
        if _json(claim).get("ok") is not True or _json(claim_exp).get("ok") is not True:
            errors_round.append("claim setup failed")
        if _json(expire).get("rejected") is not True or _json(expire).get(
            "error_type"
        ) != "ContractStale":
            errors_round.append("lease expiry inside fenced transaction not rejected ContractStale")
        if _json(count_late).get("count") != 0:
            errors_round.append("expired fenced transaction journal row visible")
        if (_json(reclaim_exp).get("receipt") or {}).get("fence") != 2:
            errors_round.append("expiry reclaim fence mismatch")
        if _json(stale_exp).get("ack_with_messages_rejected") is not True:
            errors_round.append("stale receipt after expiry not rejected")
        if _json(ack_exp).get("committed") is not True:
            errors_round.append("reclaim ack after expiry failed")
        for label, res in (("A", final_exp_a), ("B", final_exp_b)):
            if _row_status(res) != ("acked", f"exp-result-r{r}"):
                errors_round.append(f"host {label} final expiry status mismatch")
        if _json(count_kill_open).get("count") != 0:
            errors_round.append("open killed fenced transaction row visible before kill")
        if kill.get("process_gone") is not True:
            errors_round.append("killed fenced holder process did not disappear")
        if _json(count_kill_closed).get("count") != 0:
            errors_round.append("killed fenced transaction row visible after kill")
        if (_json(reclaim_kill).get("receipt") or {}).get("fence") != 2:
            errors_round.append("kill reclaim fence mismatch")
        if _json(stale_kill).get("ack_with_messages_rejected") is not True:
            errors_round.append("stale receipt after kill not rejected")
        if _json(ack_kill).get("committed") is not True:
            errors_round.append("reclaim ack after kill failed")
        for label, res in (("A", final_kill_a), ("B", final_kill_b)):
            if _row_status(res) != ("acked", f"kill-result-r{r}"):
                errors_round.append(f"host {label} final kill status mismatch")
        if _json(succ_kill_b).get("row", {}).get("status") != "pending":
            errors_round.append("kill successor not pending on host B")
        if _json(count_unc_b).get("count") != 1 or _json(count_unc_a).get("count") != 1:
            errors_round.append("post-commit crash journal row not exactly one on both hosts")
        if _json(ack_unc).get("committed") is not True:
            errors_round.append("ack after fenced commit-crash failed")
        if _row_status(final_unc_a) != ("acked", f"unc-result-r{r}"):
            errors_round.append("host A final uncertain status mismatch")
        if _json(succ_unc_b).get("row", {}).get("status") != "pending":
            errors_round.append("uncertain fenced successor not pending")
        if _json(claim_kill).get("ok") is not True or _json(claim_unc).get("ok") is not True:
            errors_round.append("claim setup failed for kill/uncertain")
        if errors_round:
            errors.append(f"round {r}: {errors_round}")
        records.append(
            {
                "round": r,
                "ok": not errors_round,
                "errors": errors_round,
                "parts": {
                    "normal": {
                        "claim": claim,
                        "commit": commit,
                        "journal_b_commit": count_b_commit,
                        "rollback": rollback,
                        "journal_b_rollback": count_b_rollback,
                        "ack": ack_normal,
                    },
                    "expiry": {
                        "claim": claim_exp,
                        "expire": expire,
                        "journal_b_late": count_late,
                        "reclaim": reclaim_exp,
                        "stale": stale_exp,
                        "ack": ack_exp,
                        "final_a": final_exp_a,
                        "final_b": final_exp_b,
                    },
                    "sigkill_open": {
                        "claim": claim_kill,
                        "marker": marker_kill,
                        "journal_open": count_kill_open,
                        "kill": kill,
                        "holder_exit": holder_exit,
                        "journal_closed": count_kill_closed,
                        "reclaim": reclaim_kill,
                        "stale": stale_kill,
                        "ack": ack_kill,
                        "final_a": final_kill_a,
                        "final_b": final_kill_b,
                        "successor_b": succ_kill_b,
                    },
                    "commit_crash": {
                        "claim": claim_unc,
                        "client_result": unc_res,
                        "journal_b": count_unc_b,
                        "journal_a": count_unc_a,
                        "ack": ack_unc,
                        "final_a": final_unc_a,
                        "successor_b": succ_unc_b,
                    },
                },
            }
        )
    return {"name": "fenced_transaction_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_uncertain_ack(
    *,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"add-unc-{runid}-r{r}"
        succ = f"add-unc-succ-{runid}-r{r}"
        rec = f"add-unc-rec-{runid}-r{r}"
        result = f"uncertain-ack-result-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_a = f"{work_root_a}/receipts/{msg}.json"
        claim = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "unc-A",
             "--lease-ms", "8000", "--receipt-file", receipt_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        drafts = _successors_json([(rec, f"unc-successor-r{r}", succ)])
        crash_res = additive_client(
            host_a, work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", drafts, "--crash-after-commit"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        status_b_trigger = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        status_b_succ = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        replay = additive_client(
            host_a, work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        conflict_drafts = _successors_json([(rec, "different", succ)])
        conflict = additive_client(
            host_a, work_root_a,
            ["ack-successors", "--receipt-file", receipt_a, "--result", result,
             "--successors-json", conflict_drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        status_b_succ_after = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        errs: list[str] = []
        if _json(claim).get("ok") is not True:
            errs.append("claim setup failed")
        if crash_res["returncode"] == 0 or _json(crash_res).get("committed") is True:
            errs.append("crash-after-commit client unexpectedly returned normally")
        if _row_status(status_b_trigger) != ("acked", result):
            errs.append("host B did not observe committed ACK after lost response")
        if _json(status_b_succ).get("row", {}).get("status") != "pending":
            errs.append("host B did not observe successor after lost response")
        if _json(replay).get("committed") is not True:
            errs.append("idempotent replay after lost response failed")
        if _json(conflict).get("rejected") is not True or _json(conflict).get(
            "error_type"
        ) != "ContractConflict":
            errs.append("conflicting replay after lost response not rejected")
        if _json(status_b_succ_after).get("row", {}).get("status") != "pending":
            errs.append("successor state changed after replay conflict")
        if errs:
            errors.append(f"round {r}: {errs}")
        records.append(
            {
                "round": r,
                "ok": not errs,
                "errors": errs,
                "claim": claim,
                "crash_after_commit": crash_res,
                "status_b_trigger": status_b_trigger,
                "status_b_successor": status_b_succ,
                "replay": replay,
                "conflict_replay": conflict,
                "status_b_successor_after": status_b_succ_after,
            }
        )
    return {"name": "uncertain_commit_ack_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_timeout_before_commit(
    *,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"add-to-{runid}-r{r}"
        succ = f"add-to-succ-{runid}-r{r}"
        rec = f"add-to-rec-{runid}-r{r}"
        value = f"timeout-row-{runid}-r{r}"
        result = f"timeout-result-r{r}"
        additive_client(
            host_a, work_root_a,
            ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        receipt_a = f"{work_root_a}/receipts/{msg}-a.json"
        receipt_b = f"{work_root_b}/receipts/{msg}-b.json"
        claim = additive_client(
            host_a, work_root_a,
            ["claim", "--message-id", msg, "--recipient", rec, "--owner", "timeout-A",
             "--lease-ms", "1200", "--receipt-file", receipt_a],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        try:
            holder, marker = start_holder(
                host_a, work_root_a,
                ["fenced-insert", "--receipt-file", receipt_a, "--value", value,
                 "--mode", "hold-terminate"],
                password, pg_ip=pg_ip, pg_port=pg_port,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"round {r}: holder start failed: {exc}")
            records.append({"round": r, "ok": False, "error": str(exc)})
            continue
        journal_before = _journal_count(
            host_b, work_root_b, value, password, pg_ip=pg_ip, pg_port=pg_port
        )
        terminate = additive_client(
            host_b, work_root_b,
            ["terminate-backend", "--backend-pid", str(marker.get("backend_pid"))],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        holder_exit = wait_proc(holder, timeout=10.0)
        journal_after = _journal_count(
            host_b, work_root_b, value, password, pg_ip=pg_ip, pg_port=pg_port
        )
        reclaim = additive_client(
            host_b, work_root_b,
            ["reclaim-claim", "--message-id", msg, "--recipient", rec,
             "--owner", "reclaim-B", "--lease-ms", "5000", "--timeout-s", "10",
             "--receipt-file", receipt_b],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        drafts = _successors_json([(rec, f"timeout-successor-r{r}", succ)])
        stale = additive_client(
            host_a, work_root_a,
            ["stale-additive", "--receipt-file", receipt_a, "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        ack = additive_client(
            host_b, work_root_b,
            ["ack-successors", "--receipt-file", receipt_b, "--result", result,
             "--successors-json", drafts],
            password, pg_ip=pg_ip, pg_port=pg_port,
        )
        final_a = _status(host_a, work_root_a, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        final_b = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        successor_a = _status(host_a, work_root_a, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        successor_b = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_timeout_flow(
            marker=marker,
            journal_before=journal_before,
            terminate=terminate,
            holder_exit=holder_exit,
            journal_after=journal_after,
            reclaim=reclaim,
            stale=stale,
            ack=ack,
            final_a=final_a,
            final_b=final_b,
            successor_a=successor_a,
            successor_b=successor_b,
            expected_result=result,
            value=value,
            successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"round {r}: {validation['errors']}")
        records.append(
            {
                "round": r,
                "ok": validation["ok"],
                "validation": validation,
                "claim": claim,
                "marker": marker,
                "journal_before": journal_before,
                "terminate": terminate,
                "holder_exit": holder_exit,
                "journal_after": journal_after,
                "reclaim": reclaim,
                "stale": stale,
                "ack": ack,
                "final_a": final_a,
                "final_b": final_b,
            }
        )
    return {"name": "timeout_before_commit_cross_host", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(HERE / "results" / "additive_study.json"))
    parser.add_argument("--host-a", default="oaklight.monolith")
    parser.add_argument("--host-a-ip", default="192.168.99.1")
    parser.add_argument("--host-b", default="oaklight.buttercup")
    parser.add_argument("--host-b-ip", default="192.168.99.2")
    parser.add_argument("--pg-host-ip", default="")
    parser.add_argument("--pg-port", type=int, default=55433)
    parser.add_argument("--image", default="postgres:16-alpine")
    parser.add_argument("--repo-url", default="https://github.com/Oaklight/mansio.git")
    parser.add_argument("--commit", default="")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--allow-dirty", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    commit = args.commit or git("rev-parse", "HEAD")
    dirty = source_dirty_for_study()
    if dirty and not args.allow_dirty:
        raise SystemExit("research/backend_contract source is dirty; commit first")
    pg_host_ip = args.pg_host_ip or args.host_a_ip
    runid = (
        dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ").lower()
        + "-"
        + secrets.token_hex(3)
    )
    work_root_a = f"/tmp/mansio-rq3-additive-{runid}-a"
    work_root_b = f"/tmp/mansio-rq3-additive-{runid}-b"
    container = f"mansio-add-pg-{runid}"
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
                    scenarios["sqlite_additive_monolith"] = _run_suite(
                        args.host_a, "sqlite", work_root_a, password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                    )
                    scenarios["sqlite_additive_buttercup"] = _run_suite(
                        args.host_b, "sqlite", work_root_b, password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                    )
                    scenarios["postgres_additive_monolith"] = _run_suite(
                        args.host_a, "postgres", work_root_a, password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                    )
                    scenarios["postgres_additive_buttercup"] = _run_suite(
                        args.host_b, "postgres", work_root_b, password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                    )
                    scenarios["ack_successors_cross_host"] = scenario_ack_successors(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_a=work_root_a, work_root_b=work_root_b,
                        password=password, pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, rounds=args.rounds,
                    )
                    scenarios["release_stale_cross_host"] = scenario_release_stale(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_a=work_root_a, work_root_b=work_root_b,
                        password=password, pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, rounds=args.rounds,
                    )
                    scenarios["fenced_transaction_cross_host"] = scenario_fenced_transaction(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_a=work_root_a, work_root_b=work_root_b,
                        password=password, pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, rounds=args.rounds,
                    )
                    scenarios["uncertain_commit_ack_cross_host"] = scenario_uncertain_ack(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_a=work_root_a, work_root_b=work_root_b,
                        password=password, pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, rounds=args.rounds,
                    )
                    scenarios["timeout_before_commit_cross_host"] = scenario_timeout_before_commit(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_a=work_root_a, work_root_b=work_root_b,
                        password=password, pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, rounds=args.rounds,
                    )
    finally:
        cleanup = cleanup_remote(
            args.host_a, args.host_b,
            container=container, work_root_a=work_root_a, work_root_b=work_root_b,
        )
    scenario_ok = {name: bool(sc.get("ok")) for name, sc in scenarios.items()}
    all_ok = bool(scenario_ok) and all(scenario_ok.values()) and not errors
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq3_additive_l1_cross_host_study",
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
        "topology": {
            "backend": "PostgreSQL 16 shared container on host A over LAN TCP",
            "host_a": {
                "ssh": args.host_a, "ip": args.host_a_ip,
                "role": "PostgreSQL server + contract client",
                "meta": setup.get("prepare_host_a", {}).get("remote_meta"),
                "remote_commit": setup.get("prepare_host_a", {}).get("remote_commit"),
                "remote_dirty": setup.get("prepare_host_a", {}).get("remote_dirty"),
            },
            "host_b": {
                "ssh": args.host_b, "ip": args.host_b_ip,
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
                "Additive L1 subset: atomic ack_with_messages with rollback and "
                "idempotent replay, release fencing, and fenced_transaction "
                "validation/commit/rollback, on top of core claim/lease/ack."
            ),
            "failure_injection": (
                "SIGKILL of an open fenced-transaction holder, SIGKILL of a "
                "client immediately after committed ack_with_messages/fenced "
                "write (simulated lost commit response), and "
                "pg_terminate_backend session loss while a fenced transaction is "
                "open (timeout/abort before commit)."
            ),
            "uncertain_commit": (
                "Two possible outcomes are explicitly tested: (a) commit "
                "succeeded but response was lost by SIGKILL before client output; "
                "other host observes commit and retry is idempotent; (b) session "
                "was terminated before commit, transaction rolled back, lease "
                "expired, and reclaim/new fence completed. No claim is made about "
                "every possible asynchronous commit timing."
            ),
            "not_claimed": [
                "network partitions, failover, replication, split-brain, or leader election",
                "NFS or network-filesystem SQLite WAL sharing",
                "full additive parity beyond these tested methods or L2/L3/CAS/effect-journal multi-host support",
                "clock-skew injection, sustained load, or production readiness",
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
            "rounds_per_failure_scenario": args.rounds,
            "sigkill_injections": sum(
                len(scenarios.get(name, {}).get("rounds", [])) * multiplier
                for name, multiplier in (
                    ("fenced_transaction_cross_host", 2),
                    ("uncertain_commit_ack_cross_host", 1),
                )
            ),
            "pg_terminate_backend_injections": len(
                scenarios.get("timeout_before_commit_cross_host", {}).get("rounds", [])
            ),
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
