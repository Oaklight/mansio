#!/usr/bin/env python3
"""Bounded two-host storage-contract study over a shared PostgreSQL backend.

Starts one temporary PostgreSQL 16 container on host A bound to its LAN IP,
connects clients from host A (monolith) and host B (buttercup) over TCP, and
runs contract tests plus cross-host claim/fence/SIGKILL/session-termination
scenarios. No SQLite WAL over network filesystem, no failover/replication,
and no full distributed-systems claim are made.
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
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCRIPT_FILES = [
    "contract_core.py",
    "sqlite_backend.py",
    "pg_backend.py",
    "test_backend_contract.py",
    "run_study.py",
    "multihost_client.py",
    "run_multihost_study.py",
]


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
    pods = [f"research/backend_contract/{name}" for name in SCRIPT_FILES]
    pods.append("research/backend_contract/tests")
    out = git("status", "--porcelain", "--", *pods)
    return bool(out and out != "unknown")


def _ssh_base(host: str) -> list[str]:
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        host,
    ]


def ssh_run(
    host: str,
    command: str,
    *,
    stdin_text: str | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        cp = subprocess.run(
            [*_ssh_base(host), command],
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        return {
            "returncode": cp.returncode,
            "stdout": cp.stdout.strip(),
            "stderr": cp.stderr.strip()[-4000:],
            "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": None,
            "timeout": True,
            "stdout": (exc.stdout or "").strip() if isinstance(exc.stdout, str) else "",
            "stderr": (exc.stderr or "").strip()[-4000:] if isinstance(exc.stderr, str) else "",
            "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
        }


def popen_ssh(host: str, command: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [*_ssh_base(host), command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def read_line_timeout(proc: subprocess.Popen[str], timeout: float) -> str:
    holder: list[str] = []

    def read() -> None:
        if proc.stdout is not None:
            holder.append(proc.stdout.readline())

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    thread.join(timeout)
    if not holder or not holder[0]:
        raise TimeoutError("timed out waiting for holder marker line")
    return holder[0].strip()


def wait_proc(proc: subprocess.Popen[str], timeout: float = 10.0) -> dict[str, Any]:
    try:
        out, err = proc.communicate(timeout=timeout)
        return {
            "exit_code": proc.returncode,
            "stdout": (out or "").strip(),
            "stderr": (err or "").strip()[-2000:],
            "timeout": False,
        }
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return {
            "exit_code": proc.returncode,
            "stdout": (out or "").strip(),
            "stderr": (err or "").strip()[-2000:],
            "timeout": True,
        }


def parse_last_json(text: str) -> dict[str, Any] | None:
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def parse_json_lines(text: str) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            parsed.append(value)
    return parsed


def remote_client_shell(
    work_root: str,
    client_args: list[str],
    *,
    pg_ip: str,
    pg_port: int,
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
        f"exec {py} -m research.backend_contract.multihost_client {shlex.join(client_args)}"
    )


def remote_client(
    host: str,
    work_root: str,
    client_args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 30.0,
) -> dict[str, Any]:
    cmd = remote_client_shell(work_root, client_args, pg_ip=pg_ip, pg_port=pg_port)
    res = ssh_run(host, cmd, stdin_text=password + "\n", timeout=timeout)
    data = parse_last_json(res["stdout"])
    res["json"] = data
    res["ok"] = (
        res["returncode"] == 0
        and data is not None
        and data.get("ok") is not False
    )
    return res


def prepare_host(
    host: str, work_root: str, repo_url: str, commit: str
) -> dict[str, Any]:
    repo = f"{work_root}/repo"
    venv = f"{work_root}/venv"
    cmd = (
        "set -e\n"
        f"rm -rf {shlex.quote(work_root)}\n"
        f"mkdir -p {shlex.quote(work_root)}/repo {shlex.quote(work_root)}/receipts\n"
        f"git init -q {shlex.quote(repo)}\n"
        f"git -C {shlex.quote(repo)} fetch --depth=1 {shlex.quote(repo_url)} {shlex.quote(commit)} >/dev/null 2>&1\n"
        f"git -C {shlex.quote(repo)} checkout -q FETCH_HEAD\n"
        f"python3 -m venv {shlex.quote(venv)}\n"
        f"{shlex.quote(venv)}/bin/pip install -q 'psycopg[binary]==3.3.10' 'pytest==9.2.0'\n"
        f"{shlex.quote(venv)}/bin/python -c 'import json,platform,psycopg,socket,sys; "
        "print(\"META:\" + json.dumps({\"hostname\":socket.gethostname(),\"python\":sys.version.split()[0],"
        "\"psycopg\":psycopg.__version__,\"system\":platform.system(),"
        "\"release\":platform.release(),\"machine\":platform.machine()}))'\n"
        f"echo COMMIT:$(git -C {shlex.quote(repo)} rev-parse HEAD)\n"
        f"echo DIRTY_COUNT:$(git -C {shlex.quote(repo)} status --porcelain -- src research/backend_contract | wc -l)\n"
    )
    res = ssh_run(host, cmd, timeout=240.0)
    lines = [line for line in res["stdout"].splitlines() if line.strip()]
    meta = None
    remote_commit = None
    dirty_count = None
    for line in lines:
        if line.startswith("META:"):
            meta = json.loads(line[len("META:") :])
        elif line.startswith("COMMIT:"):
            remote_commit = line[len("COMMIT:") :].strip()
        elif line.startswith("DIRTY_COUNT:"):
            dirty_count = int(line[len("DIRTY_COUNT:") :].strip())
    res.update(
        {
            "ok": res["returncode"] == 0
            and meta is not None
            and remote_commit == commit
            and dirty_count == 0,
            "remote_meta": meta,
            "remote_commit": remote_commit,
            "remote_dirty": dirty_count != 0 if dirty_count is not None else None,
        }
    )
    return res


def start_pg(
    host_a: str,
    *,
    container: str,
    image: str,
    bind_ip: str,
    port: int,
    password: str,
) -> dict[str, Any]:
    script = (
        "set -e\n"
        "IFS= read -r pgpw\n"
        f"docker rm -f {shlex.quote(container)} >/dev/null 2>&1 || true\n"
        f"docker run -d --name {shlex.quote(container)} --rm "
        '-e POSTGRES_PASSWORD="$pgpw" -e POSTGRES_USER=mansio -e POSTGRES_DB=mansio_mh '
        f"-p {shlex.quote(f'{bind_ip}:{port}:5432')} "
        f"--cpus 1 --memory 256m {shlex.quote(image)}"
    )
    return ssh_run(host_a, script, stdin_text=password + "\n", timeout=60.0)


def wait_pg_ready(
    host_a: str,
    host_b: str,
    *,
    work_root_a: str,
    work_root_b: str,
    password: str,
    bind_ip: str,
    port: int,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    started = time.monotonic()
    attempts = 0
    last: dict[str, Any] = {}
    while time.monotonic() - started < timeout_s:
        attempts += 1
        a = remote_client(
            host_a,
            work_root_a,
            ["server-now"],
            password,
            pg_ip=bind_ip,
            pg_port=port,
            timeout=10.0,
        )
        b = remote_client(
            host_b,
            work_root_b,
            ["server-now"],
            password,
            pg_ip=bind_ip,
            pg_port=port,
            timeout=10.0,
        )
        last = {
            "host_a_server_now": a["json"],
            "host_b_server_now": b["json"],
            "host_a_error": None if a["ok"] else a["stdout"] or a["stderr"],
            "host_b_error": None if b["ok"] else b["stdout"] or b["stderr"],
        }
        if a["ok"] and b["ok"]:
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


def validate_contract_suite(data: dict[str, Any] | None, expected: int = 6) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["missing console suite JSON"]}
    if data.get("ok") is not True:
        errors.append(f"suite ok={data.get('ok')!r}")
    if data.get("returncode") != 0:
        errors.append(f"suite returncode={data.get('returncode')!r}")
    stdout = str(data.get("stdout", ""))
    match = re.search(r"(\d+) passed", stdout)
    passed = int(match.group(1)) if match else 0
    if passed != expected:
        errors.append(f"expected {expected} passed, got {passed}")
    if "passed" not in stdout:
        errors.append("pytest output did not report passed")
    return {"ok": not errors, "errors": errors, "passed": passed}


def validate_claim_race(
    host_a: dict[str, Any],
    host_b: dict[str, Any],
    *,
    final_status_a: dict[str, Any] | None = None,
    final_status_b: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    a = host_a.get("json") if isinstance(host_a, dict) else None
    b = host_b.get("json") if isinstance(host_b, dict) else None
    if not isinstance(a, dict) or a.get("ok") is not True:
        errors.append("host A claim-race failed")
    if not isinstance(b, dict) or b.get("ok") is not True:
        errors.append("host B claim-race failed")
    if errors:
        return {"ok": False, "errors": errors, "winners": []}
    assert isinstance(a, dict) and isinstance(b, dict)
    all_results: list[dict[str, Any]] = []
    for label, payload in (("A", a), ("B", b)):
        if payload.get("errors"):
            errors.append(f"host {label} errors: {payload['errors']}")
        results = payload.get("results") or []
        if len(results) != int(payload.get("claimers", 0)):
            errors.append(f"host {label} result count {len(results)}")
        for rec in results:
            if not isinstance(rec, dict):
                errors.append(f"host {label} malformed result")
                continue
            all_results.append(rec)
    winners = [r for r in all_results if r.get("claimed")]
    if len(winners) != 1:
        errors.append(f"expected 1 winner across hosts, got {len(winners)}")
    else:
        winner = winners[0]
        claim = winner.get("claim") or {}
        if winner.get("ack_ok") is not True:
            errors.append("winner ack_ok is not true")
        if claim.get("fence") != 1:
            errors.append(f"winner fence {claim.get('fence')} != 1")
        if claim.get("attempt") != 1:
            errors.append(f"winner attempt {claim.get('attempt')} != 1")
        expected_result = f"winner:{winner.get('owner')}"
        for label, payload, final in (
            ("A", a, final_status_a),
            ("B", b, final_status_b),
        ):
            if final is not None:
                final_json = final.get("json") or {}
                row = final_json.get("row") or {}
            else:
                row = payload.get("row") or {}
            if row.get("status") != "acked":
                errors.append(f"host {label} final status {row.get('status')!r} != acked")
            if row.get("result") != expected_result:
                errors.append(
                    f"host {label} final result {row.get('result')!r} != {expected_result!r}"
                )
    return {
        "ok": not errors,
        "errors": errors,
        "winners": winners,
        "total_claimers": len(all_results),
    }


def validate_reclaim_flow(
    *,
    holder_marker: dict[str, Any],
    holder_action: dict[str, Any],
    reclaim: dict[str, Any],
    pre_stale: dict[str, Any],
    ack: dict[str, Any],
    replay: dict[str, Any],
    post_stale: dict[str, Any],
    status: dict[str, Any],
    status_a: dict[str, Any],
    expected_result: str,
    expected_fence: int = 2,
    expected_attempt: int = 2,
) -> dict[str, Any]:
    errors: list[str] = []
    receipt0 = holder_marker.get("receipt") or {}
    if holder_marker.get("event") != "claimed":
        errors.append("holder marker is not a claim event")
    if receipt0.get("fence") != 1 or receipt0.get("attempt") != 1:
        errors.append("holder receipt is not fence=1 attempt=1")
    if not isinstance(holder_marker.get("pid"), int):
        errors.append("holder marker missing pid")
    if holder_action.get("kind") == "sigkill":
        if holder_action.get("kill_ok") is not True:
            errors.append("SIGKILL action failed")
        if holder_action.get("process_gone") is not True:
            errors.append("holder process still alive after SIGKILL")
    elif holder_action.get("kind") == "pg_terminate_backend":
        if holder_action.get("terminate_ok") is not True:
            errors.append("pg_terminate_backend action failed")
        if holder_action.get("connection_lost_event") is not True:
            errors.append("holder did not observe connection loss")
    else:
        errors.append(f"unknown holder_action kind {holder_action.get('kind')!r}")
    rec = reclaim.get("json") or {}
    if rec.get("ok") is not True:
        errors.append("reclaim-claim did not succeed")
    rcpt1 = rec.get("receipt") or {}
    if rcpt1.get("fence") != expected_fence or rcpt1.get("attempt") != expected_attempt:
        errors.append(
            f"reclaimed receipt fence/attempt {rcpt1.get('fence')}/{rcpt1.get('attempt')} "
            f"!= {expected_fence}/{expected_attempt}"
        )
    if rcpt1.get("owner") != "reclaim-B":
        errors.append(f"reclaimed owner {rcpt1.get('owner')!r} != reclaim-B")
    if rec.get("status") != "claimed":
        errors.append(f"reclaim status {rec.get('status')!r} != claimed")
    pre = pre_stale.get("json") or {}
    if pre.get("ok") is not True:
        errors.append("pre-ack stale-ops call failed")
    if pre.get("ack_rejected") is not True or pre.get("release_rejected") is not True:
        errors.append("stale receipt ack/release were not both rejected before ack")
    if pre.get("ack_error_type") != "ContractStale" or pre.get("release_error_type") != "ContractStale":
        errors.append(
            f"stale pre-ack error types {pre.get('ack_error_type')!r}/"
            f"{pre.get('release_error_type')!r} != ContractStale"
        )
    acknowledged = ack.get("json") or {}
    if acknowledged.get("ok") is not True:
        errors.append("ack-receipt did not succeed")
    ack_row = acknowledged.get("row") or {}
    if ack_row.get("status") != "acked" or ack_row.get("result") != expected_result:
        errors.append("ack-receipt final row mismatch")
    rep = replay.get("json") or {}
    if rep.get("ok") is not True:
        errors.append("replay-ack call failed")
    rep_row = rep.get("row") or {}
    if rep_row.get("status") != "acked" or rep_row.get("result") != expected_result:
        errors.append("idempotent replay changed stored result")
    post = post_stale.get("json") or {}
    if post.get("ok") is not True:
        errors.append("post-ack stale-ops call failed")
    if post.get("ack_rejected") is not True or post.get("release_rejected") is not True:
        errors.append("stale receipt ack/release were not both rejected after ack")
    allowed_post = {"ContractInvalid", "ContractStale"}
    if (
        post.get("ack_error_type") not in allowed_post
        or post.get("release_error_type") not in allowed_post
    ):
        errors.append(
            f"stale post-ack error types {post.get('ack_error_type')!r}/"
            f"{post.get('release_error_type')!r} not in {sorted(allowed_post)}"
        )
    for label, final in (("B", status.get("json") or {}), ("A", status_a.get("json") or {})):
        row = final.get("row") or {}
        if final.get("status") != "acked" or row.get("result") != expected_result:
            errors.append(f"final host {label} status/result mismatch")
    return {"ok": not errors, "errors": errors}


def _run_contract_suite(
    host: str, kind: str, work_root: str, password: str, *, pg_ip: str, pg_port: int
) -> dict[str, Any]:
    res = remote_client(
        host,
        work_root,
        ["contract-suite", "--kind", kind],
        password,
        pg_ip=pg_ip,
        pg_port=pg_port,
        timeout=150.0,
    )
    result = res["json"]
    validation = validate_contract_suite(result)
    return {
        "host": host,
        "kind": kind,
        "ok": validation["ok"],
        "validation": validation,
        "result": result,
        "ssh_returncode": res["returncode"],
        "stderr": res["stderr"],
        "duration_ms": res["duration_ms"],
    }


def run_claim_race(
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
    claimers: int,
) -> dict[str, Any]:
    round_records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"mh-race-{runid}-r{r}"
        recipient = f"worker-race-{runid}-r{r}"
        body = f"race-{r}"
        now_res = remote_client(
            host_a,
            work_root_a,
            ["server-now"],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        now_json = now_res["json"] or {}
        if now_json.get("ok") is not True:
            errors.append(f"round {r}: server-now failed")
            round_records.append({"round": r, "ok": False, "error": "server-now failed"})
            continue
        start_at = int(now_json["server_now_ms"]) + 5000
        common = [
            "claim-race",
            "--message-id",
            msg,
            "--recipient",
            recipient,
            "--body",
            body,
            "--claimers",
            str(claimers),
            "--start-at-ms",
            str(start_at),
            "--lease-ms",
            "5000",
        ]
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(
                remote_client,
                host_a,
                work_root_a,
                [*common, "--owner-prefix", "A"],
                password,
                pg_ip=pg_ip,
                pg_port=pg_port,
                timeout=40.0,
            )
            fut_b = pool.submit(
                remote_client,
                host_b,
                work_root_b,
                [*common, "--owner-prefix", "B"],
                password,
                pg_ip=pg_ip,
                pg_port=pg_port,
                timeout=40.0,
            )
            res_a = fut_a.result()
            res_b = fut_b.result()
        final_a = remote_client(
            host_a,
            work_root_a,
            ["status", "--message-id", msg],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        final_b = remote_client(
            host_b,
            work_root_b,
            ["status", "--message-id", msg],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        validation = validate_claim_race(
            res_a, res_b, final_status_a=final_a, final_status_b=final_b
        )
        if not validation["ok"]:
            errors.append(f"round {r}: {validation['errors']}")
        round_records.append(
            {
                "round": r,
                "message_id": msg,
                "recipient": recipient,
                "start_at_ms": start_at,
                "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
                "host_a": res_a,
                "host_b": res_b,
                "final_status_a": final_a,
                "final_status_b": final_b,
                "validation": validation,
                "ok": validation["ok"],
            }
        )
    return {
        "name": "cross_host_claim_race",
        "ok": not errors and all(r.get("ok") for r in round_records),
        "errors": errors,
        "rounds": round_records,
    }


def _start_holder(
    host: str,
    work_root: str,
    args: list[str],
    password: str,
    *,
    pg_ip: str,
    pg_port: int,
    timeout: float = 10.0,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    cmd = remote_client_shell(work_root, args, pg_ip=pg_ip, pg_port=pg_port)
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


def _terminate_holder_remote(host_a: str, pid: int) -> dict[str, Any]:
    kill = ssh_run(host_a, f"kill -9 {int(pid)}", timeout=10.0)
    check: dict[str, Any] = {}
    attempts = 0
    for _ in range(20):
        attempts += 1
        check = ssh_run(
            host_a,
            f"if kill -0 {int(pid)} 2>/dev/null; then echo alive; else echo gone; fi",
            timeout=10.0,
        )
        if check["stdout"].strip() == "gone":
            break
        time.sleep(0.05)
    return {
        "kind": "sigkill",
        "kill_ok": kill["returncode"] == 0,
        "kill_returncode": kill["returncode"],
        "process_gone": check.get("stdout", "").strip() == "gone",
        "process_check_attempts": attempts,
        "check": check,
    }


def _run_reclaim_scenario(
    *,
    name: str,
    host_a: str,
    host_b: str,
    work_root_a: str,
    work_root_b: str,
    password: str,
    pg_ip: str,
    pg_port: int,
    runid: str,
    rounds: int,
    mode: str,
) -> dict[str, Any]:
    round_records: list[dict[str, Any]] = []
    errors: list[str] = []
    for r in range(rounds):
        msg = f"mh-{mode}-{runid}-r{r}"
        recipient = f"worker-{mode}-{runid}-r{r}"
        expected_result = f"{mode}-result-r{r}"
        receipt_a = f"{work_root_a}/receipts/{msg}-holder.json"
        receipt_b = f"{work_root_b}/receipts/{msg}-reclaim.json"
        enq = remote_client(
            host_a,
            work_root_a,
            ["enqueue", "--message-id", msg, "--recipient", recipient, "--body", "job"],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        if not enq["ok"]:
            errors.append(f"round {r}: enqueue failed")
            round_records.append({"round": r, "ok": False, "error": "enqueue failed"})
            continue
        holder_args = [
            "claim",
            "--message-id",
            msg,
            "--recipient",
            recipient,
            "--owner",
            "holder-A",
            "--lease-ms",
            "1500",
            "--receipt-file",
            receipt_a,
            "--mode",
            "sleep" if mode == "sigkill" else "poll",
            "--timeout-s",
            "20",
        ]
        try:
            holder_proc, marker = _start_holder(
                host_a,
                work_root_a,
                holder_args,
                password,
                pg_ip=pg_ip,
                pg_port=pg_port,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"round {r}: holder start failed: {type(exc).__name__}: {exc}")
            round_records.append({"round": r, "ok": False, "error": "holder start failed"})
            continue
        if mode == "sigkill":
            action = _terminate_holder_remote(host_a, int(marker["pid"]))
            holder_exit = wait_proc(holder_proc, timeout=10.0)
            holder_action = {**action, "holder_exit": holder_exit}
        else:
            backend_pid = marker.get("backend_pid")
            term = remote_client(
                host_b,
                work_root_b,
                ["terminate-backend", "--backend-pid", str(backend_pid)],
                password,
                pg_ip=pg_ip,
                pg_port=pg_port,
            )
            holder_exit = wait_proc(holder_proc, timeout=10.0)
            events = parse_json_lines(holder_exit["stdout"])
            lost = any(e.get("event") == "connection_lost" for e in events)
            holder_action = {
                "kind": "pg_terminate_backend",
                "terminate_ok": term["ok"] and (term["json"] or {}).get("terminated") is True,
                "terminate": term,
                "connection_lost_event": lost,
                "holder_events": events,
                "holder_exit": holder_exit,
            }
        reclaim = remote_client(
            host_b,
            work_root_b,
            [
                "reclaim-claim",
                "--message-id",
                msg,
                "--recipient",
                recipient,
                "--owner",
                "reclaim-B",
                "--lease-ms",
                "5000",
                "--timeout-s",
                "10",
                "--receipt-file",
                receipt_b,
            ],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
            timeout=25.0,
        )
        pre_stale = remote_client(
            host_a,
            work_root_a,
            ["stale-ops", "--receipt-file", receipt_a],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        ack = remote_client(
            host_b,
            work_root_b,
            ["ack-receipt", "--receipt-file", receipt_b, "--result", expected_result],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        replay = remote_client(
            host_b,
            work_root_b,
            ["replay-ack", "--receipt-file", receipt_b, "--result", "replay-tampered"],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        post_stale = remote_client(
            host_a,
            work_root_a,
            ["stale-ops", "--receipt-file", receipt_a],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        status = remote_client(
            host_b,
            work_root_b,
            ["status", "--message-id", msg],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        status_a = remote_client(
            host_a,
            work_root_a,
            ["status", "--message-id", msg],
            password,
            pg_ip=pg_ip,
            pg_port=pg_port,
        )
        validation = validate_reclaim_flow(
            holder_marker=marker,
            holder_action=holder_action,
            reclaim=reclaim,
            pre_stale=pre_stale,
            ack=ack,
            replay=replay,
            post_stale=post_stale,
            status=status,
            status_a=status_a,
            expected_result=expected_result,
        )
        if not validation["ok"]:
            errors.append(f"round {r}: {validation['errors']}")
        round_records.append(
            {
                "round": r,
                "message_id": msg,
                "recipient": recipient,
                "holder_marker": marker,
                "holder_action": holder_action,
                "reclaim": reclaim,
                "pre_stale": pre_stale,
                "ack": ack,
                "replay": replay,
                "post_stale": post_stale,
                "status": status,
                "status_a": status_a,
                "validation": validation,
                "ok": validation["ok"],
            }
        )
    return {
        "name": name,
        "ok": not errors and all(r.get("ok") for r in round_records),
        "errors": errors,
        "rounds": round_records,
    }


def cleanup_remote(
    host_a: str,
    host_b: str,
    *,
    container: str,
    work_root_a: str,
    work_root_b: str,
) -> dict[str, Any]:
    rm_container = ssh_run(
        host_a, f"docker rm -f {shlex.quote(container)} >/dev/null 2>&1 || true"
    )
    check_container = ssh_run(
        host_a,
        f"if docker container inspect {shlex.quote(container)} >/dev/null 2>&1; "
        "then echo present; else echo absent; fi",
    )
    rm_a = ssh_run(host_a, f"rm -rf {shlex.quote(work_root_a)}")
    check_a = ssh_run(
        host_a,
        f"if [ -e {shlex.quote(work_root_a)} ]; then echo present; else echo absent; fi",
    )
    rm_b = ssh_run(host_b, f"rm -rf {shlex.quote(work_root_b)}")
    check_b = ssh_run(
        host_b,
        f"if [ -e {shlex.quote(work_root_b)} ]; then echo present; else echo absent; fi",
    )
    return {
        "container_removed_rc": rm_container["returncode"],
        "host_a_rm_rc": rm_a["returncode"],
        "host_b_rm_rc": rm_b["returncode"],
        "container_absent": check_container["stdout"].strip() == "absent",
        "host_a_work_root_absent": check_a["stdout"].strip() == "absent",
        "host_b_work_root_absent": check_b["stdout"].strip() == "absent",
        "checks": {
            "container": check_container,
            "host_a_work_root": check_a,
            "host_b_work_root": check_b,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--out", default=str(HERE / "results" / "multihost_study.json")
    )
    parser.add_argument("--host-a", default="oaklight.monolith")
    parser.add_argument("--host-a-ip", default="192.168.99.1")
    parser.add_argument("--host-b", default="oaklight.buttercup")
    parser.add_argument("--host-b-ip", default="192.168.99.2")
    parser.add_argument("--pg-host-ip", default="")
    parser.add_argument("--pg-port", type=int, default=55433)
    parser.add_argument("--image", default="postgres:16-alpine")
    parser.add_argument(
        "--repo-url", default="https://github.com/Oaklight/mansio.git"
    )
    parser.add_argument("--commit", default="")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--claimers-per-host", type=int, default=8)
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
    work_root_a = f"/tmp/mansio-rq3-multihost-{runid}-a"
    work_root_b = f"/tmp/mansio-rq3-multihost-{runid}-b"
    container = f"mansio-mh-pg-{runid}"
    password = secrets.token_urlsafe(24)
    started_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors: list[str] = []
    scenarios: dict[str, Any] = {}
    setup: dict[str, Any] = {}
    cleanup: dict[str, Any] = {}
    image_info: dict[str, Any] = {}
    container_start: dict[str, Any] = {}
    pg_ready: dict[str, Any] = {}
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
                    server_now = remote_client(
                        args.host_a,
                        work_root_a,
                        ["server-now"],
                        password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                    )
                    setup["postgres_version"] = server_now["json"]
                    scenarios["sqlite_reference_monolith"] = _run_contract_suite(
                        args.host_a,
                        "sqlite",
                        work_root_a,
                        password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                    )
                    scenarios["sqlite_reference_buttercup"] = _run_contract_suite(
                        args.host_b,
                        "sqlite",
                        work_root_b,
                        password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                    )
                    scenarios["postgres_contract_monolith"] = _run_contract_suite(
                        args.host_a,
                        "postgres",
                        work_root_a,
                        password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                    )
                    scenarios["postgres_contract_buttercup"] = _run_contract_suite(
                        args.host_b,
                        "postgres",
                        work_root_b,
                        password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                    )
                    scenarios["cross_host_claim_race"] = run_claim_race(
                        host_a=args.host_a,
                        host_b=args.host_b,
                        work_root_a=work_root_a,
                        work_root_b=work_root_b,
                        password=password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                        runid=runid,
                        rounds=args.rounds,
                        claimers=args.claimers_per_host,
                    )
                    scenarios["sigkill_holder_reclaim"] = _run_reclaim_scenario(
                        name="sigkill_holder_reclaim",
                        host_a=args.host_a,
                        host_b=args.host_b,
                        work_root_a=work_root_a,
                        work_root_b=work_root_b,
                        password=password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                        runid=runid,
                        rounds=args.rounds,
                        mode="sigkill",
                    )
                    scenarios["connection_termination_reclaim"] = _run_reclaim_scenario(
                        name="connection_termination_reclaim",
                        host_a=args.host_a,
                        host_b=args.host_b,
                        work_root_a=work_root_a,
                        work_root_b=work_root_b,
                        password=password,
                        pg_ip=pg_host_ip,
                        pg_port=args.pg_port,
                        runid=runid,
                        rounds=args.rounds,
                        mode="term",
                    )
    finally:
        cleanup = cleanup_remote(
            args.host_a,
            args.host_b,
            container=container,
            work_root_a=work_root_a,
            work_root_b=work_root_b,
        )
    scenario_ok = {name: bool(sc.get("ok")) for name, sc in scenarios.items()}
    all_scenarios_ok = bool(scenario_ok) and all(scenario_ok.values()) and not errors
    sigkill_events = len(
        scenarios.get("sigkill_holder_reclaim", {}).get("rounds", [])
    )
    term_events = len(
        scenarios.get("connection_termination_reclaim", {}).get("rounds", [])
    )
    claim_rounds = scenarios.get("cross_host_claim_race", {}).get("rounds", [])
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq3_multihost_contract_study",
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
        "script_sha256": {
            name: sha256_file(HERE / name) for name in SCRIPT_FILES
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
                "server_version_handshake": setup.get("postgres_version"),
            },
            "storage_scope": (
                "One shared PostgreSQL 16 container on host A accessed over real "
                "LAN TCP by host A and host B. SQLite WAL remains a local "
                "single-host reference file; no network-filesystem SQLite WAL "
                "sharing was attempted or implied."
            ),
        },
        "scope": {
            "contract_subset": (
                "Core claim/lease/fence/ack/release/replay/recovery contract only "
                "(existing test_backend_contract.py 6 tests, exercised from each "
                "host, plus cross-host race/fencing/SIGKILL/session-termination "
                "scenarios)."
            ),
            "not_claimed": [
                "NFS or network-filesystem SQLite WAL sharing",
                "full additive L1 API parity on PostgreSQL",
                "L2 scheduler/L3 worker/CAS/effect-journal multi-host migration",
                "network partition, failover, replication, split-brain, or sustained load",
                "production readiness or full distributed-systems guarantees",
            ],
            "clock_authority": (
                "PgBackend uses PostgreSQL server clock_timestamp() for lease "
                "expiry; client host clocks are not used for lease decisions. "
                "Clock-skew injection/failover were not tested."
            ),
            "failure_injection": (
                "SIGKILL of holder process on host A; pg_terminate_backend of "
                "holder session from host B; lease expiry and stale receipt "
                "ack/release attempts across hosts; idempotent ACK replay."
            ),
        },
        "setup": setup,
        "scenarios": scenarios,
        "cleanup": cleanup,
        "summary": {
            "all_ok": all_scenarios_ok,
            "errors": errors,
            "scenario_ok": scenario_ok,
            "claim_race_rounds": len(claim_rounds),
            "sigkill_injections": sigkill_events,
            "pg_terminate_backend_injections": term_events,
            "scenarios_total": len(scenarios),
            "scenarios_passed": sum(1 for v in scenario_ok.values() if v),
        },
    }
    text = json.dumps(raw, indent=2, sort_keys=True) + "\n"
    if password in text:
        raise RuntimeError("refusing to write result: secret appears in JSON")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0 if all_scenarios_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
