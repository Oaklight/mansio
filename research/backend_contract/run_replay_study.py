#!/usr/bin/env python3
"""Bounded replay, fencing-race, and TCP-cut contract study with separated hosts.

PostgreSQL 16 runs on monolith; all PostgreSQL client processes run on buttercup
over LAN TCP; controller runs on pding-x1. SQLite reference suites run as local
independent baselines on each host. Injects lost-response ACK/fenced-commit
replays and a single loopback-proxy TCP cut during an open fenced transaction.
No partition/failover/replication/sustained-load or full distributed claim.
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
    wait_proc,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REFERENCE_SOURCE_FILES = ["src/mansio_v1/mailbox.py"]
SCRIPT_FILES = [
    "contract_core.py",
    "sqlite_backend.py",
    "pg_backend.py",
    "test_replay_fencing_contract.py",
    "multihost_client.py",
    "run_multihost_study.py",
    "replay_client.py",
    "run_replay_study.py",
    "tests/test_replay_helpers.py",
]
DEFAULT_SEEDS = "20261230,20261231,20270101"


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
            "research/backend_contract/tests/test_replay_helpers.py",
            "research/backend_contract/results",
            *REFERENCE_SOURCE_FILES,
        ]
    )
    out = git("status", "--porcelain", "--", *paths)
    return bool(out and out != "unknown")


def replay_shell(
    work_root: str,
    client_args: list[str],
    *,
    pg_ip: str,
    pg_port: int,
    pg_host_override: str | None = None,
    pg_port_override: int | None = None,
) -> str:
    repo = shlex.quote(f"{work_root}/repo")
    py = shlex.quote(f"{work_root}/venv/bin/python")
    host = pg_host_override or pg_ip
    port = pg_port_override if pg_port_override is not None else pg_port
    return (
        "set -e\n"
        "IFS= read -r pgpw\n"
        'export MANSIO_PG_PASSWORD="$pgpw"\n'
        f"export MANSIO_PG_HOST={shlex.quote(str(host))}\n"
        f"export MANSIO_PG_PORT={shlex.quote(str(port))}\n"
        "export MANSIO_PG_DB=mansio_mh\n"
        "export MANSIO_PG_USER=mansio\n"
        f"cd {repo}\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        "export PYTHONPATH=src:.\n"
        f"exec {py} -m research.backend_contract.replay_client {shlex.join(client_args)}"
    )


def replay_client(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    pg_host_override: str | None = None,
    pg_port_override: int | None = None,
    timeout: float = 45.0,
) -> dict[str, Any]:
    cmd = replay_shell(
        work_root,
        client_args,
        pg_ip=pg_ip,
        pg_port=pg_port,
        pg_host_override=pg_host_override,
        pg_port_override=pg_port_override,
    )
    res = ssh_run(host, cmd, stdin_text=password + "\n", timeout=timeout)
    data = parse_last_json(res["stdout"])
    res["json"] = data
    res["ok"] = res["returncode"] == 0 and data is not None and data.get("ok") is not False
    return res


def _json(res: dict[str, Any] | None) -> dict[str, Any]:
    if not res:
        return {}
    value = res.get("json")
    return value if isinstance(value, dict) else {}


def _row(res: dict[str, Any] | None) -> dict[str, Any]:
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
    return replay_client(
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


def _start_process(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    pg_host_override: str | None = None,
    pg_port_override: int | None = None,
    timeout: float = 15.0,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    cmd = replay_shell(
        work_root,
        client_args,
        pg_ip=pg_ip,
        pg_port=pg_port,
        pg_host_override=pg_host_override,
        pg_port_override=pg_port_override,
    )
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


def _kill_remote(host: str, pid: int) -> dict[str, Any]:
    kill = ssh_run(host, f"kill -9 {int(pid)}", timeout=10.0)
    return {"kill_ok": kill["returncode"] == 0, "kill_returncode": kill["returncode"]}


def wait_pg_ready_client(
    host_b: str,
    work_root_b: str,
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    started = time.monotonic()
    attempts = 0
    last: dict[str, Any] = {}
    while time.monotonic() - started < timeout_s:
        attempts += 1
        res = replay_client(
            host_b,
            work_root_b,
            ["server-now"],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
            timeout=10.0,
        )
        last = {
            "server_now": res["json"],
            "error": None if res["ok"] else (res["stdout"] or res["stderr"]),
        }
        if res["ok"]:
            return {
                "ok": True,
                "attempts": attempts,
                "wait_ms": round((time.monotonic() - started) * 1000.0, 3),
                "last": last,
            }
        time.sleep(0.5)
    return {
        "ok": False,
        "attempts": attempts,
        "wait_ms": round((time.monotonic() - started) * 1000.0, 3),
        "last": last,
    }


def validate_contract_suite(
    data: dict[str, Any] | None, kind: str
) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["missing suite JSON"]}
    if data.get("ok") is not True or data.get("returncode") != 0:
        errors.append(f"suite failed ok={data.get('ok')!r} rc={data.get('returncode')!r}")
    stdout = str(data.get("stdout", ""))
    passed_match = re.search(r"(\d+) passed", stdout)
    skipped_match = re.search(r"(\d+) skipped", stdout)
    passed = int(passed_match.group(1)) if passed_match else 0
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    if (passed, skipped) != (4, 0):
        errors.append(f"expected passed/skipped=(4, 0), got {(passed, skipped)}")
    return {"ok": not errors, "errors": errors, "passed": passed, "skipped": skipped}


def validate_ack_replay_flow(
    *,
    claim: dict[str, Any],
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    status_after_crash: dict[str, Any],
    replay: dict[str, Any],
    conflicting_replay: dict[str, Any],
    missing_replay: dict[str, Any],
    stale_release: dict[str, Any],
    stale_renew: dict[str, Any],
    status_after_replay: dict[str, Any],
    successor_after_replay: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    initial = _json(claim).get("receipt") or {}
    lease_until = initial.get("lease_until_ms")
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("lost-response ACK client was not SIGKILLed")
    if not marker or marker.get("event") != "ack_with_messages_committed_before_kill":
        errors.append("ACK commit marker missing")
    after_crash = _row(status_after_crash)
    if (
        after_crash.get("status"),
        after_crash.get("result"),
        after_crash.get("fence"),
        after_crash.get("attempt"),
        after_crash.get("revision"),
    ) != ("acked", expected_result, 1, 1, 3):
        errors.append(f"after-crash row mismatch: {after_crash}")
    replay_json = _json(replay)
    if (
        replay_json.get("ok") is not True
        or replay_json.get("committed") is not True
        or replay_json.get("rejected") is not False
    ):
        errors.append(f"post-expiry replay was not idempotent success: {replay_json}")
    server_now = replay_json.get("server_now_ms")
    if not isinstance(lease_until, int) or not isinstance(server_now, int) or server_now <= lease_until:
        errors.append("post-expiry replay did not occur after original lease expiry")
    replay_row = replay_json.get("row") or {}
    if (
        replay_row.get("status"),
        replay_row.get("result"),
        replay_row.get("revision"),
        replay_row.get("fence"),
        replay_row.get("attempt"),
    ) != ("acked", expected_result, 3, 1, 1):
        errors.append(f"post-expiry replay row mismatch: {replay_row}")
    replay_succ = replay_json.get("successor_rows") or []
    if (
        len(replay_succ) != 1
        or not isinstance(replay_succ[0], dict)
        or replay_succ[0].get("id") != successor_id
        or replay_succ[0].get("status") != "pending"
    ):
        errors.append(f"post-expiry replay successor mismatch: {replay_succ}")
    conflict = _json(conflicting_replay)
    if (
        conflict.get("committed") is not False
        or conflict.get("rejected") is not True
        or conflict.get("error_type") != "ContractConflict"
    ):
        errors.append(f"conflicting replay not rejected ContractConflict: {conflict}")
    missing = _json(missing_replay)
    if (
        missing.get("committed") is not False
        or missing.get("rejected") is not True
        or missing.get("error_type") != "ContractInvalid"
    ):
        errors.append(f"missing-successor replay not rejected ContractInvalid: {missing}")
    if missing.get("successor_rows") != [None]:
        errors.append("missing-successor replay inserted a successor")
    for label, res in (("release", stale_release), ("renew", stale_renew)):
        data = _json(res)
        key = "released" if label == "release" else "renewed"
        if data.get(key) is not False or data.get("rejected") is not True:
            errors.append(f"stale {label} after acked replay was not rejected")
        if data.get("error_type") != "ContractInvalid":
            errors.append(f"stale {label} class {data.get('error_type')!r}")
    final_row = _row(status_after_replay)
    if (
        final_row.get("status"),
        final_row.get("result"),
        final_row.get("revision"),
        final_row.get("fence"),
        final_row.get("attempt"),
    ) != ("acked", expected_result, 3, 1, 1):
        errors.append(f"row changed after replay/conflict checks: {final_row}")
    succ_row = _row(successor_after_replay)
    if (
        succ_row.get("id"),
        succ_row.get("status"),
        succ_row.get("body"),
        succ_row.get("fence"),
        succ_row.get("attempt"),
        succ_row.get("revision"),
    ) != (successor_id, "pending", "next", 0, 0, 1):
        errors.append(f"successor state changed after replay checks: {succ_row}")
    return {"ok": not errors, "errors": errors}


def validate_fenced_replay_flow(
    *,
    claim: dict[str, Any],
    crash: dict[str, Any],
    marker: dict[str, Any] | None,
    journal_after_crash: dict[str, Any],
    upsert_replay: dict[str, Any],
    plain_replay: dict[str, Any],
    journal_after_replay: dict[str, Any],
    ack: dict[str, Any],
    final_row: dict[str, Any],
    successor_row: dict[str, Any],
    expected_result: str,
    successor_id: str,
    key: str,
    value: str,
) -> dict[str, Any]:
    errors: list[str] = []
    initial = _json(claim).get("receipt") or {}
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if crash.get("returncode") == 0 or crash.get("timeout") is True:
        errors.append("lost-response fenced writer was not SIGKILLed")
    if not marker or marker.get("event") != "fenced_committed_before_kill":
        errors.append("fenced commit marker missing")
    expected_rows = [{"key": key, "value": value}]
    if (_json(journal_after_crash).get("rows") or []) != expected_rows:
        errors.append("journal row not visible once after lost fenced commit")
    upsert = _json(upsert_replay)
    if upsert.get("committed") is not True or upsert.get("rows") != expected_rows:
        errors.append(f"idempotent fenced upsert replay mismatch: {upsert}")
    plain = _json(plain_replay)
    if (
        plain.get("committed") is not False
        or plain.get("rejected") is not True
        or plain.get("error_type") not in {"UniqueViolation", "IntegrityError"}
    ):
        errors.append(f"plain duplicate-key replay was not rejected: {plain}")
    if plain.get("rows") != expected_rows:
        errors.append(f"plain duplicate-key replay changed journal rows: {plain.get('rows')}")
    if (_json(journal_after_replay).get("rows") or []) != expected_rows:
        errors.append("journal rows changed after replay checks")
    if _json(ack).get("committed") is not True:
        errors.append("ack after fenced replay failed")
    if (
        final_row.get("status"),
        final_row.get("result"),
        final_row.get("fence"),
        final_row.get("attempt"),
        final_row.get("revision"),
    ) != ("acked", expected_result, 1, 1, 3):
        errors.append(f"final row after fenced replay mismatch: {final_row}")
    if successor_row.get("id") != successor_id or successor_row.get("status") != "pending":
        errors.append(f"successor after fenced replay not pending: {successor_row}")
    return {"ok": not errors, "errors": errors}


def validate_renew_ack_race(
    *,
    renew_res: dict[str, Any],
    ack_res: dict[str, Any],
    status_after_race: dict[str, Any],
    successor_before_recovery: dict[str, Any],
    recovered_ack: dict[str, Any] | None,
    final_row: dict[str, Any],
    final_successor: dict[str, Any],
    expected_result: str,
    successor_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    renew = _json(renew_res)
    ack = _json(ack_res)
    if renew.get("ok") is not True or ack.get("ok") is not True:
        errors.append("race client response missing ok=true JSON")
    renew_won = renew.get("renewed") is True
    ack_won = ack.get("committed") is True
    if renew_won == ack_won:
        errors.append(f"race not exactly one winner: renew={renew_won} ack={ack_won}")
    winner = "renew" if renew_won else ("ack_with_messages" if ack_won else "none")
    row = _row(status_after_race)
    succ = _row(successor_before_recovery)
    if renew_won:
        if ack.get("committed") is not False or ack.get("rejected") is not True or ack.get("error_type") != "ContractStale":
            errors.append(f"renew-wins ACK loser not ContractStale: {ack}")
        renewed_receipt = renew.get("receipt") or {}
        if (
            row.get("status"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
            row.get("lease_until_ms"),
        ) != ("claimed", 1, 1, 3, renewed_receipt.get("lease_until_ms")):
            errors.append(f"renew-wins row mismatch: {row}")
        if succ != {}:
            errors.append(f"renew-wins unexpectedly created successor: {succ}")
        if _json(recovered_ack).get("committed") is not True:
            errors.append("recovery ACK after renew-wins failed")
        if (
            final_row.get("status"),
            final_row.get("result"),
            final_row.get("fence"),
            final_row.get("attempt"),
            final_row.get("revision"),
        ) != ("acked", expected_result, 1, 1, 4):
            errors.append(f"final renew-wins row mismatch: {final_row}")
        if final_successor.get("id") != successor_id or final_successor.get("status") != "pending":
            errors.append(f"final renew-wins successor mismatch: {final_successor}")
    elif ack_won:
        if renew.get("committed") is not None and renew.get("renewed") is False and renew.get("rejected") is not True:
            errors.append(f"ack-wins renew loser malformed: {renew}")
        if renew.get("rejected") is not True or renew.get("error_type") != "ContractInvalid":
            errors.append(f"ack-wins renew loser not ContractInvalid: {renew}")
        if (
            row.get("status"),
            row.get("result"),
            row.get("fence"),
            row.get("attempt"),
            row.get("revision"),
        ) != ("acked", expected_result, 1, 1, 3):
            errors.append(f"ack-wins row mismatch: {row}")
        if succ.get("id") != successor_id or succ.get("status") != "pending":
            errors.append(f"ack-wins successor mismatch: {succ}")
        if recovered_ack is not None:
            errors.append("ack-wins should not run recovery ACK")
        if (
            final_row.get("status"),
            final_row.get("result"),
            final_row.get("revision"),
        ) != ("acked", expected_result, 3):
            errors.append(f"final ack-wins row mismatch: {final_row}")
        if final_successor.get("id") != successor_id or final_successor.get("status") != "pending":
            errors.append(f"final ack-wins successor mismatch: {final_successor}")
    return {"ok": not errors, "errors": errors, "winner": winner}


def validate_tcp_cut_flow(
    *,
    claim: dict[str, Any],
    proxy_marker: dict[str, Any] | None,
    fenced_marker: dict[str, Any] | None,
    proxy_kill: dict[str, Any],
    proxy_exit: dict[str, Any],
    holder_exit: dict[str, Any],
    journal_after_cut: dict[str, Any],
    status_after_cut: dict[str, Any],
    wait_expired: dict[str, Any],
    stale_ops: dict[str, Any],
    reclaim: dict[str, Any],
    ack_recover: dict[str, Any],
    final_row: dict[str, Any],
    final_successor: dict[str, Any],
    expected_result: str,
    successor_id: str,
    key: str,
    value: str,
) -> dict[str, Any]:
    errors: list[str] = []
    initial = _json(claim).get("receipt") or {}
    if _json(claim).get("ok") is not True or initial.get("revision") != 2:
        errors.append("initial claim receipt mismatch")
    if not proxy_marker or proxy_marker.get("event") != "proxy_ready":
        errors.append("TCP proxy ready marker missing")
    if not isinstance(proxy_marker.get("pid") if proxy_marker else None, int):
        errors.append("TCP proxy pid missing")
    if not fenced_marker or fenced_marker.get("event") != "fenced_open":
        errors.append("fenced-open marker missing")
    if not isinstance(fenced_marker.get("backend_pid") if fenced_marker else None, int):
        errors.append("fenced-open backend_pid missing")
    if proxy_kill.get("kill_ok") is not True:
        errors.append("proxy kill failed")
    if proxy_exit.get("timeout") is True or proxy_exit.get("exit_code") in (0, None):
        errors.append(f"proxy did not terminate by fault kill: {proxy_exit}")
    events = parse_json_lines(str(holder_exit.get("stdout", "")))
    if not any(e.get("event") == "connection_lost" for e in events):
        errors.append(f"holder did not report connection_lost: {events}")
    if (_json(journal_after_cut).get("rows") or []) != []:
        errors.append("rolled-back journal row remained after TCP cut")
    cut_row = _row(status_after_cut)
    if (
        cut_row.get("status"),
        cut_row.get("fence"),
        cut_row.get("attempt"),
        cut_row.get("revision"),
    ) != ("claimed", 1, 1, 2):
        errors.append(f"trigger row changed after TCP cut: {cut_row}")
    waited = _json(wait_expired)
    lease_until = initial.get("lease_until_ms")
    if (
        waited.get("ok") is not True
        or not isinstance(waited.get("server_now_ms"), int)
        or not isinstance(lease_until, int)
        or waited["server_now_ms"] <= lease_until
    ):
        errors.append(f"stale ops were not performed after lease expiry: {waited}")
    stale = _json(stale_ops)
    for op in ("renew", "ack", "release", "ack_with_messages"):
        if stale.get(f"{op}_rejected") is not True:
            errors.append(f"stale {op} after TCP cut not rejected")
        if stale.get(f"{op}_error_type") != "ContractStale":
            errors.append(f"stale {op} class {stale.get(f'{op}_error_type')!r}")
    if stale.get("successor_rows") != [None]:
        errors.append("stale ack_with_messages after TCP cut inserted successor")
    stale_row = stale.get("row") or {}
    if (
        stale_row.get("status"),
        stale_row.get("fence"),
        stale_row.get("attempt"),
        stale_row.get("revision"),
    ) != ("claimed", 1, 1, 2):
        errors.append(f"stale ops mutated row after TCP cut: {stale_row}")
    rec = _json(reclaim)
    rec_receipt = rec.get("receipt") or {}
    if rec.get("ok") is not True or not rec_receipt:
        errors.append("reclaim after TCP cut failed")
    if (
        rec_receipt.get("owner"),
        rec_receipt.get("fence"),
        rec_receipt.get("attempt"),
        rec_receipt.get("revision"),
    ) != ("reclaim-B", 2, 2, 4):
        errors.append("reclaim receipt mismatch after TCP cut")
    rec_row = rec.get("row") or {}
    if (
        rec_row.get("status"),
        rec_row.get("body"),
        rec_row.get("claim_owner"),
    ) != ("claimed", "payload", "reclaim-B"):
        errors.append(f"reclaim row mismatch after TCP cut: {rec_row}")
    if _json(ack_recover).get("committed") is not True:
        errors.append("ACK with reclaim receipt after TCP cut failed")
    if (
        final_row.get("status"),
        final_row.get("result"),
        final_row.get("fence"),
        final_row.get("attempt"),
        final_row.get("revision"),
    ) != ("acked", expected_result, 2, 2, 5):
        errors.append(f"final row after TCP cut mismatch: {final_row}")
    if final_successor.get("id") != successor_id or final_successor.get("status") != "pending":
        errors.append(f"final successor after TCP cut mismatch: {final_successor}")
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
    res = replay_client(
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


def scenario_ack_replay(
    *, host_a, host_b, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"rep-ack-{runid}-{seed}"
        succ = f"rep-ack-succ-{runid}-{seed}"
        rec = f"rep-ack-rec-{runid}-{seed}"
        result = f"ack-replay-res-{seed}"
        replay_client(host_b, work_root_b, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = replay_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", "replay-B", "--lease-ms", "1200", "--receipt-file", f"{work_root_b}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        drafts = _successors_json([(rec, "next", succ)])
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        crash = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", drafts, "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port)
        marker = _read_marker(host_b, marker_path)
        status_after_crash = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        replay = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", drafts, "--wait-lease-expired"], password, pg_ip=pg_ip, pg_port=pg_port)
        conflict_drafts = _successors_json([(rec, "different", succ)])
        conflict = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", conflict_drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        missing_drafts = _successors_json([(rec, "missing", f"rep-missing-{runid}-{seed}")])
        missing = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", missing_drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        stale_release = replay_client(host_b, work_root_b, ["release", *_receipt_arg(receipt)], password, pg_ip=pg_ip, pg_port=pg_port)
        stale_renew = replay_client(host_b, work_root_b, ["renew", *_receipt_arg(receipt), "--lease-ms", "2000"], password, pg_ip=pg_ip, pg_port=pg_port)
        status_after_replay = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_after = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        validation = validate_ack_replay_flow(
            claim=claim, crash=crash, marker=marker,
            status_after_crash=status_after_crash, replay=replay,
            conflicting_replay=conflict, missing_replay=missing,
            stale_release=stale_release, stale_renew=stale_renew,
            status_after_replay=status_after_replay,
            successor_after_replay=succ_after, expected_result=result,
            successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "crash": crash, "marker": marker,
            "status_after_crash": status_after_crash, "replay": replay,
            "conflicting_replay": conflict, "missing_replay": missing,
            "stale_release": stale_release, "stale_renew": stale_renew,
            "status_after_replay": status_after_replay,
            "successor_after_replay": succ_after,
        })
    return {"name": "ack_lost_response_replay_after_expiry", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_fenced_replay(
    *, host_a, host_b, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"rep-ft-{runid}-{seed}"
        succ = f"rep-ft-succ-{runid}-{seed}"
        rec = f"rep-ft-rec-{runid}-{seed}"
        key = f"replay-key-{runid}-{seed}"
        value = f"v1-{seed}"
        result = f"fenced-replay-res-{seed}"
        replay_client(host_b, work_root_b, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = replay_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", "ft-owner", "--lease-ms", "15000", "--receipt-file", f"{work_root_b}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        marker_path = f"{work_root_b}/receipts/{msg}.marker.json"
        crash = replay_client(host_b, work_root_b, ["fenced-replay", *_receipt_arg(receipt), "--key", key, "--value", value, "--mode", "upsert", "--crash-after-commit", "--marker-file", marker_path], password, pg_ip=pg_ip, pg_port=pg_port)
        marker = _read_marker(host_b, marker_path)
        journal_after_crash = replay_client(host_b, work_root_b, ["journal-rows", "--key", key], password, pg_ip=pg_ip, pg_port=pg_port)
        upsert = replay_client(host_b, work_root_b, ["fenced-replay", *_receipt_arg(receipt), "--key", key, "--value", value, "--mode", "upsert"], password, pg_ip=pg_ip, pg_port=pg_port)
        plain = replay_client(host_b, work_root_b, ["fenced-replay", *_receipt_arg(receipt), "--key", key, "--value", f"v2-{seed}", "--mode", "plain"], password, pg_ip=pg_ip, pg_port=pg_port)
        journal_after_replay = replay_client(host_b, work_root_b, ["journal-rows", "--key", key], password, pg_ip=pg_ip, pg_port=pg_port)
        drafts = _successors_json([(rec, "next", succ)])
        ack = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_row = _row(_status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port))
        succ_row = _row(_status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port))
        validation = validate_fenced_replay_flow(
            claim=claim, crash=crash, marker=marker,
            journal_after_crash=journal_after_crash, upsert_replay=upsert,
            plain_replay=plain, journal_after_replay=journal_after_replay,
            ack=ack, final_row=final_row, successor_row=succ_row,
            expected_result=result, successor_id=succ, key=key, value=value,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "crash": crash, "marker": marker,
            "journal_after_crash": journal_after_crash,
            "upsert_replay": upsert, "plain_replay": plain,
            "journal_after_replay": journal_after_replay, "ack": ack,
            "final_row": final_row, "successor_row": succ_row,
        })
    return {"name": "fenced_transaction_lost_commit_replay", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_renew_ack_race(
    *, host_a, host_b, work_root_b, password, pg_ip, pg_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"rep-race-{runid}-{seed}"
        succ = f"rep-race-succ-{runid}-{seed}"
        rec = f"rep-race-rec-{runid}-{seed}"
        result = f"race-result-{seed}"
        replay_client(host_b, work_root_b, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "trigger"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = replay_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", "race-owner", "--lease-ms", "8000", "--receipt-file", f"{work_root_b}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        now_res = replay_client(host_b, work_root_b, ["server-now"], password, pg_ip=pg_ip, pg_port=pg_port)
        now_ms = _json(now_res).get("server_now_ms")
        if not isinstance(now_ms, int):
            errors.append(f"seed {seed}: server-now unavailable")
            records.append({"seed": seed, "ok": False, "error": "server-now unavailable"})
            continue
        start_at = now_ms + 4000
        drafts = _successors_json([(rec, "next", succ)])
        renew_args = ["renew", *_receipt_arg(receipt), "--lease-ms", "8000", "--start-at-ms", str(start_at)]
        ack_args = ["ack-successors", *_receipt_arg(receipt), "--result", result, "--successors-json", drafts, "--start-at-ms", str(start_at)]
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_renew = pool.submit(replay_client, host_b, work_root_b, renew_args, password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
            fut_ack = pool.submit(replay_client, host_b, work_root_b, ack_args, password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
            renew_res = fut_renew.result()
            ack_res = fut_ack.result()
        status_after_race = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        succ_before = _status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port)
        row = _row(status_after_race)
        renew_won = _json(renew_res).get("renewed") is True
        ack_won = _json(ack_res).get("committed") is True
        recovered_ack = None
        if renew_won and not ack_won:
            recovered = {
                "message_id": msg,
                "recipient": rec,
                "owner": row.get("claim_owner"),
                "fence": row.get("fence"),
                "revision": row.get("revision"),
                "attempt": row.get("attempt"),
                "lease_until_ms": row.get("lease_until_ms"),
            }
            recovered_ack = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(recovered), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
            final_row = _row(_status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port))
            final_succ = _row(_status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port))
        else:
            final_row = row
            final_succ = _row(succ_before)
        validation = validate_renew_ack_race(
            renew_res=renew_res, ack_res=ack_res,
            status_after_race=status_after_race,
            successor_before_recovery=succ_before,
            recovered_ack=recovered_ack, final_row=final_row,
            final_successor=final_succ, expected_result=result,
            successor_id=succ,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "start_at_ms": start_at,
            "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
            "claim": claim, "renew": renew_res, "ack": ack_res,
            "status_after_race": status_after_race,
            "successor_before_recovery": succ_before,
            "recovered_ack": recovered_ack, "final_row": final_row,
            "final_successor": final_succ,
        })
    return {"name": "renew_vs_ack_with_messages_race", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def scenario_tcp_cut(
    *, host_a, host_b, work_root_b, password, pg_ip, pg_port, proxy_port, runid, seeds
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for seed in seeds:
        msg = f"rep-tcp-{runid}-{seed}"
        succ = f"rep-tcp-succ-{runid}-{seed}"
        rec = f"rep-tcp-rec-{runid}-{seed}"
        key = f"cut-key-{runid}-{seed}"
        value = f"cut-v-{seed}"
        result = f"tcp-cut-res-{seed}"
        replay_client(host_b, work_root_b, ["enqueue", "--message-id", msg, "--recipient", rec, "--body", "payload"], password, pg_ip=pg_ip, pg_port=pg_port)
        claim = replay_client(host_b, work_root_b, ["claim", "--recipient", rec, "--owner", "tcp-owner", "--lease-ms", "4000", "--receipt-file", f"{work_root_b}/receipts/{msg}.json"], password, pg_ip=pg_ip, pg_port=pg_port)
        receipt = _json(claim).get("receipt") or {}
        proxy_marker_path = f"{work_root_b}/receipts/{msg}.proxy.json"
        fenced_marker_path = f"{work_root_b}/receipts/{msg}.fenced.json"
        proxy_proc = None
        holder_proc = None
        proxy_pid = None
        proxy_marker: dict[str, Any] | None = None
        fenced_marker: dict[str, Any] | None = None
        proxy_kill: dict[str, Any] = {}
        proxy_exit: dict[str, Any] = {}
        holder_exit: dict[str, Any] = {}
        try:
            proxy_proc, proxy_marker = _start_process(
                host_b, work_root_b,
                ["tcp-proxy", "--listen-port", str(proxy_port),
                 "--connect-host", pg_ip, "--connect-port", str(pg_port),
                 "--marker-file", proxy_marker_path],
                password, pg_ip=pg_ip, pg_port=pg_port,
            )
            proxy_pid = proxy_marker.get("pid")
            holder_proc, fenced_marker = _start_process(
                host_b, work_root_b,
                ["hold-fenced", *_receipt_arg(receipt), "--key", key,
                 "--value", value, "--marker-file", fenced_marker_path],
                password, pg_ip=pg_ip, pg_port=pg_port,
                pg_host_override="127.0.0.1", pg_port_override=proxy_port,
                timeout=20.0,
            )
            proxy_kill = _kill_remote(host_b, int(proxy_pid))
            proxy_exit = wait_proc(proxy_proc, timeout=10.0)
            holder_exit = wait_proc(holder_proc, timeout=10.0)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"seed {seed}: TCP cut setup failed: {type(exc).__name__}: {exc}")
        finally:
            if proxy_pid is not None:
                try:
                    _kill_remote(host_b, int(proxy_pid))
                except Exception:  # noqa: BLE001
                    pass
            if proxy_proc is not None and proxy_proc.poll() is None:
                proxy_proc.kill()
                wait_proc(proxy_proc, timeout=5.0)
            if holder_proc is not None and holder_proc.poll() is None:
                holder_pid = fenced_marker.get("pid") if isinstance(fenced_marker, dict) else None
                if isinstance(holder_pid, int):
                    try:
                        _kill_remote(host_b, holder_pid)
                    except Exception:  # noqa: BLE001
                        pass
                holder_proc.kill()
                wait_proc(holder_proc, timeout=5.0)
        if errors and errors[-1].startswith(f"seed {seed}:"):
            records.append({"seed": seed, "ok": False, "error": errors[-1]})
            continue
        journal_after_cut = replay_client(host_b, work_root_b, ["journal-rows", "--key", key], password, pg_ip=pg_ip, pg_port=pg_port)
        status_after_cut = _status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port)
        wait_expired = replay_client(host_b, work_root_b, ["wait-lease-expired", *_receipt_arg(receipt), "--margin-ms", "100"], password, pg_ip=pg_ip, pg_port=pg_port)
        drafts = _successors_json([(rec, "next", succ)])
        stale_ops = replay_client(host_b, work_root_b, ["stale-lease-ops", *_receipt_arg(receipt), "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        reclaim = replay_client(host_b, work_root_b, ["reclaim-specific", "--message-id", msg, "--recipient", rec, "--owner", "reclaim-B", "--lease-ms", "6000", "--timeout-s", "10", "--receipt-file", f"{work_root_b}/receipts/{msg}-reclaim.json"], password, pg_ip=pg_ip, pg_port=pg_port, timeout=45.0)
        receipt1 = _json(reclaim).get("receipt") or {}
        ack_recover = replay_client(host_b, work_root_b, ["ack-successors", *_receipt_arg(receipt1), "--result", result, "--successors-json", drafts], password, pg_ip=pg_ip, pg_port=pg_port)
        final_row = _row(_status(host_b, work_root_b, msg, password, pg_ip=pg_ip, pg_port=pg_port))
        final_succ = _row(_status(host_b, work_root_b, succ, password, pg_ip=pg_ip, pg_port=pg_port))
        validation = validate_tcp_cut_flow(
            claim=claim, proxy_marker=proxy_marker, fenced_marker=fenced_marker,
            proxy_kill=proxy_kill, proxy_exit=proxy_exit, holder_exit=holder_exit,
            journal_after_cut=journal_after_cut, status_after_cut=status_after_cut,
            wait_expired=wait_expired, stale_ops=stale_ops, reclaim=reclaim,
            ack_recover=ack_recover,
            final_row=final_row, final_successor=final_succ,
            expected_result=result, successor_id=succ, key=key, value=value,
        )
        if not validation["ok"]:
            errors.append(f"seed {seed}: {validation['errors']}")
        records.append({
            "seed": seed, "ok": validation["ok"], "validation": validation,
            "claim": claim, "proxy_marker": proxy_marker,
            "fenced_marker": fenced_marker, "proxy_kill": proxy_kill,
            "proxy_exit": proxy_exit, "holder_exit": holder_exit,
            "journal_after_cut": journal_after_cut,
            "status_after_cut": status_after_cut,
            "wait_expired": wait_expired, "stale_ops": stale_ops,
            "reclaim": reclaim, "ack_recover": ack_recover,
            "final_row": final_row, "final_successor": final_succ,
        })
    return {"name": "tcp_proxy_cut_fenced_transaction", "ok": not errors and all(r["ok"] for r in records), "errors": errors, "rounds": records}


def _parse_seeds(text: str) -> list[int]:
    seeds = [int(part.strip()) for part in text.split(",") if part.strip()]
    if not seeds:
        raise ValueError("at least one seed is required")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique")
    return seeds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(HERE / "results" / "replay_fault_study.json"))
    parser.add_argument("--host-a", default="oaklight.monolith")
    parser.add_argument("--host-a-ip", default="192.168.99.1")
    parser.add_argument("--host-b", default="oaklight.buttercup")
    parser.add_argument("--host-b-ip", default="192.168.99.2")
    parser.add_argument("--pg-host-ip", default="")
    parser.add_argument("--pg-port", type=int, default=55433)
    parser.add_argument("--proxy-port", type=int, default=55440)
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
    work_root_a = f"/tmp/mansio-rq3-replay-{runid}-a"
    work_root_b = f"/tmp/mansio-rq3-replay-{runid}-b"
    container = f"mansio-rep-pg-{runid}"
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
                pg_ready = wait_pg_ready_client(
                    args.host_b,
                    work_root_b,
                    password,
                    pg_ip=pg_host_ip,
                    pg_port=args.pg_port,
                )
                setup["pg_ready"] = pg_ready
                if not pg_ready["ok"]:
                    errors.append("PostgreSQL did not become ready from client host")
                else:
                    scenarios["sqlite_replay_monolith"] = _run_suite(args.host_a, "sqlite", work_root_a, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["sqlite_replay_buttercup"] = _run_suite(args.host_b, "sqlite", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["postgres_replay_buttercup"] = _run_suite(args.host_b, "postgres", work_root_b, password, pg_ip=pg_host_ip, pg_port=args.pg_port)
                    scenarios["ack_lost_response_replay_after_expiry"] = scenario_ack_replay(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_b=work_root_b, password=password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, seeds=seeds,
                    )
                    scenarios["fenced_transaction_lost_commit_replay"] = scenario_fenced_replay(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_b=work_root_b, password=password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, seeds=seeds,
                    )
                    scenarios["renew_vs_ack_with_messages_race"] = scenario_renew_ack_race(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_b=work_root_b, password=password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                        runid=runid, seeds=seeds,
                    )
                    scenarios["tcp_proxy_cut_fenced_transaction"] = scenario_tcp_cut(
                        host_a=args.host_a, host_b=args.host_b,
                        work_root_b=work_root_b, password=password,
                        pg_ip=pg_host_ip, pg_port=args.pg_port,
                        proxy_port=args.proxy_port, runid=runid, seeds=seeds,
                    )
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
        scenarios.get("ack_lost_response_replay_after_expiry", {}).get("rounds", [])
        + scenarios.get("fenced_transaction_lost_commit_replay", {}).get("rounds", [])
    )
    sigkill_markers_ok = sum(
        1
        for rec in sigkill_rounds
        if isinstance(rec.get("marker"), dict)
        and rec["marker"].get("event") in {
            "ack_with_messages_committed_before_kill",
            "fenced_committed_before_kill",
        }
    )
    tcp_cut_rounds = scenarios.get("tcp_proxy_cut_fenced_transaction", {}).get("rounds", [])
    race_winners = [
        rec.get("validation", {}).get("winner")
        for rec in scenarios.get("renew_vs_ack_with_messages_race", {}).get("rounds", [])
    ]
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq1_rq3_replay_fencing_tcp_cut_study",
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
            "lease_ms_range": [1200, 15000],
            "proxy_listen": f"127.0.0.1:{args.proxy_port} on client host",
            "pg_cpus": 1,
            "pg_memory": "256m",
            "model_calls": 0,
            "sustained_load": False,
        },
        "topology": {
            "backend": "PostgreSQL 16 shared container on host A over LAN TCP; all PG clients on host B",
            "host_a": {
                "ssh": args.host_a,
                "ip": args.host_a_ip,
                "role": "PostgreSQL server container + local SQLite baseline only; no PostgreSQL client process",
                "meta": setup.get("prepare_host_a", {}).get("remote_meta"),
                "remote_commit": setup.get("prepare_host_a", {}).get("remote_commit"),
                "remote_dirty": setup.get("prepare_host_a", {}).get("remote_dirty"),
            },
            "host_b": {
                "ssh": args.host_b,
                "ip": args.host_b_ip,
                "role": "all PostgreSQL client processes + local SQLite baseline + TCP proxy",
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
                "SQLite WAL runs as independent local single-host files for the "
                "semantic baseline only. PostgreSQL 16 is one shared external "
                "container on host A accessed over LAN TCP by client processes "
                "on host B. No network-filesystem SQLite WAL sharing was "
                "attempted or implied."
            ),
        },
        "scope": {
            "contract_subset": (
                "Ambiguous-commit replay for ACK+successor and fenced transaction, "
                "claim_specific dead-letter and renew-vs-ACK contention fencing, "
                "and a bounded loopback TCP cut during an open fenced transaction."
            ),
            "failure_injection": (
                "SIGKILL after committed ack_with_messages or fenced transaction "
                "before client output; killing a separate client-host TCP proxy "
                "process while an open fenced transaction holds a row lock/write."
            ),
            "network_fault_limits": [
                "only one abrupt loopback-proxy process kill closing one open client-server connection",
                "no packet loss, corruption, blackhole, timeout/retry, firewall/NAT mutation, or multiple concurrent cuts",
                "no network partition, split-brain, server crash, failover, replication, or clock-skew injection",
            ],
            "not_claimed": [
                "network partitions, failover, replication, split-brain, or leader election",
                "NFS or network-filesystem SQLite WAL sharing",
                "list/scan queries, explicit recovery scans, schema migrations, or L2/L3/CAS/effect-journal multi-host support",
                "sustained load, performance superiority, or production readiness",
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
            "tcp_cut_rounds": len(tcp_cut_rounds),
            "tcp_cut_success": sum(1 for r in tcp_cut_rounds if r.get("ok")),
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
