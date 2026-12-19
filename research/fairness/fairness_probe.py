#!/usr/bin/env python3
"""Bounded fairness/concurrency probe for the Mansio v1 SQLite WAL mailbox.

The parent prepares a fresh ext4 SQLite DB with fixed messages, spawns
consumer processes, releases them at a shared monotonic deadline, and records
phase-separated timings (spawn/ready, barrier wait, drain, exit tail) plus
per-worker claim/ack latency, transaction lock wait/hold time, CPU/RSS, and
per-message claim/ack events. The worker mode is selected by an internal flag.

This is a diagnostic experiment, not a throughput benchmark. Work per task is
explicit (`sleep`, `busy`, or a tiny `inkling-2-small` request through the
existing lambda10 rosetta tunnel) and bounded.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import resource
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import http.client
from contextlib import contextmanager
from pathlib import Path

MODEL = "inkling-2-small"
DEFAULT_MODEL_ENDPOINT = os.environ.get(
    "MANSIO_ROSETTA_ENDPOINT", "https://rosetta-gateway.invalid/v1/chat/completions"
)
TUNNEL_HOST = os.environ.get("MANSIO_ROSETTA_TUNNEL_HOST", "127.0.0.1")
TUNNEL_PORT = int(os.environ.get("MANSIO_ROSETTA_TUNNEL_PORT", "0"))
TUNNEL_SNI = os.environ.get("MANSIO_ROSETTA_TUNNEL_SNI", "rosetta-gateway.invalid")
DEFAULT_PROMPT_TOKENS = 64


def _load_mailbox(src: str):
    module_path = Path(src).resolve() / "mansio_v1" / "mailbox.py"
    spec = importlib.util.spec_from_file_location("mansio_v1_mailbox_probe", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_json_atomic(path: str, payload: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((p / 100.0) * len(ordered) + 0.999999))
    return round(ordered[min(rank, len(ordered)) - 1], 4)


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 4),
        "p50": _pct(values, 50),
        "p95": _pct(values, 95),
        "max": round(max(values), 4),
        "sum": round(sum(values), 4),
    }


def _git_head(src: str) -> str:
    root = Path(src).resolve().parent
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def _git_source_dirty(src: str) -> bool | None:
    root = Path(src).resolve().parent
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), "status", "--porcelain", "--", "src/mansio_v1/mailbox.py"],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return bool(out.strip())
    except Exception:
        return None


def _self_sha256() -> str:
    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


def _model_request(key: str, prompt: str, *, max_tokens: int, use_tunnel: bool, timeout: float) -> dict:
    body = json.dumps(
        {
            "model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0,
        }
    )
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    t0 = time.perf_counter()
    if use_tunnel:
        class _TunnelConn(http.client.HTTPSConnection):
            def connect(self) -> None:
                raw = socket.create_connection((TUNNEL_HOST, TUNNEL_PORT), timeout=timeout)
                self.sock = self._context.wrap_socket(raw, server_hostname=TUNNEL_SNI)

        conn = _TunnelConn(TUNNEL_SNI, 443, timeout=timeout, context=ssl.create_default_context())
        conn.request("POST", "/v1/chat/completions", body, headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
        conn.close()
    else:
        import urllib.request

        req = urllib.request.Request(DEFAULT_MODEL_ENDPOINT, data=body.encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    latency_ms = (time.perf_counter() - t0) * 1000.0
    result: dict = {"latency_ms": round(latency_ms, 3), "http_status": status}
    if status != 200:
        result["error"] = f"http_{status}:" + raw[:200].decode("utf-8", "replace")
        return result
    data = json.loads(raw)
    usage = data.get("usage") or {}
    choices = data.get("choices") or []
    choice = choices[0] if choices else {}
    msg = choice.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    result.update(
        {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            "finish_reason": choice.get("finish_reason"),
            "content_len": len(content or ""),
            "content_head": (content or "")[:40],
            "response_model": data.get("model"),
        }
    )
    return result


def _do_work(args, message_id: str, body: str) -> dict:
    t0 = time.perf_counter()
    if args.work_mode == "none":
        return {"mode": "none", "work_ms": 0.0}
    if args.work_mode == "sleep":
        time.sleep(args.work_ms / 1000.0)
        return {"mode": "sleep", "work_ms": round((time.perf_counter() - t0) * 1000.0, 3)}
    if args.work_mode == "busy":
        end = time.perf_counter_ns() + int(args.work_ms * 1_000_000)
        x = 0
        while time.perf_counter_ns() < end:
            x += 1
        return {"mode": "busy", "work_ms": round((time.perf_counter() - t0) * 1000.0, 3), "iters": x}
    if args.work_mode == "model":
        raise RuntimeError("model work is handled by caller")
    raise ValueError(f"unknown work mode {args.work_mode}")


def _expected_answer(body: str) -> str | None:
    match = re.search(r"Compute (\d+)\+(\d+)\.", body)
    if match is None:
        return None
    return str(int(match.group(1)) + int(match.group(2)))


def _worker_main(args) -> int:
    mailbox_mod = _load_mailbox(args.src)
    key = ""
    if args.work_mode == "model":
        key = Path(args.api_key_file).read_text(encoding="utf-8").strip()
    t_open0 = time.perf_counter_ns()
    box = mailbox_mod.Mailbox(args.db)
    open_ms = (time.perf_counter_ns() - t_open0) / 1e6

    tx_events: list[dict] = []
    op_events: list[dict] = []
    current_op: dict = {"name": "other"}

    class TimedConn:
        """Delegate to the real connection while timing lock wait and hold.

        BEGIN IMMEDIATE wait covers every implementation: SQLite's C busy
        handler (inside execute) and an explicit Python retry loop (between
        attempts), because it spans first attempt to successful acquire.
        """

        def __init__(self, conn):
            self._conn = conn
            self._active = None

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def execute(self, sql, *args, **kwargs):
            key = " ".join(str(sql).split()).upper()
            cur = current_op
            if key == "BEGIN IMMEDIATE":
                if self._active is None:
                    self._active = {
                        "op": cur["name"],
                        "first_attempt_ns": time.perf_counter_ns(),
                        "attempts": 0,
                    }
                self._active["attempts"] += 1
                try:
                    result = self._conn.execute(sql, *args, **kwargs)
                except BaseException:
                    raise
                acquired = time.perf_counter_ns()
                self._active["acquired_ns"] = acquired
                self._active["wait_ns"] = acquired - self._active["first_attempt_ns"]
                return result
            if key == "COMMIT" and self._active is not None:
                result = self._conn.execute(sql, *args, **kwargs)
                committed = time.perf_counter_ns()
                ev = dict(self._active)
                ev["committed_ns"] = committed
                ev["hold_ns"] = committed - ev["acquired_ns"]
                ev["event_seq"] = len(tx_events)
                tx_events.append(ev)
                self._active = None
                return result
            if key == "ROLLBACK" and self._active is not None:
                result = self._conn.execute(sql, *args, **kwargs)
                ended = time.perf_counter_ns()
                ev = dict(self._active)
                ev["ended_ns"] = ended
                ev["rollback"] = True
                ev["event_seq"] = len(tx_events)
                tx_events.append(ev)
                self._active = None
                return result
            return self._conn.execute(sql, *args, **kwargs)

    box._conn = TimedConn(box._conn)

    # Ready marker (before barrier wait).
    ready_ns = time.monotonic_ns()
    cpu0 = os.times()
    _write_json_atomic(
        args.marker,
        {
            "pid": os.getpid(),
            "owner": args.owner,
            "ready": True,
            "ready_mono_ns": ready_ns,
            "open_ms": round(open_ms, 3),
        },
    )
    # Wait for shared monotonic release deadline in start file.
    deadline_ns = None
    while deadline_ns is None:
        try:
            text = Path(args.start_file).read_text(encoding="utf-8").strip()
            if text:
                deadline_ns = int(text)
        except (FileNotFoundError, ValueError):
            pass
        if deadline_ns is None:
            time.sleep(0.0002)
    while True:
        now = time.monotonic_ns()
        if now >= deadline_ns:
            break
        remaining = deadline_ns - now
        if remaining > 1_500_000:
            time.sleep((remaining - 1_000_000) / 1e9)
    release_ns = time.monotonic_ns()

    claimed_events: list[dict] = []
    acked_events: list[dict] = []
    model_results: list[dict] = []
    errors: list[str] = []
    claim_attempts = 0
    empty_polls = 0
    claimed = 0
    acked = 0
    first_claim_ns = None
    last_ack_ns = None

    while len(acked_events) < args.count:
        claim_attempts += 1
        current_op["name"] = "claim"
        t0 = time.perf_counter_ns()
        try:
            claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"claim:{type(exc).__name__}:{str(exc)[:160]}")
            break
        t1 = time.perf_counter_ns()
        op_events.append({"op": "claim", "start_ns": t0, "end_ns": t1, "latency_ms": (t1 - t0) / 1e6})
        if claim is None:
            empty_polls += 1
            break
        claimed += 1
        if first_claim_ns is None:
            first_claim_ns = t1
        claim_tx = next(
            (e for e in reversed(tx_events) if e.get("op") == "claim" and "error" not in e and "begin_error" not in e),
            None,
        )
        claimed_events.append(
            {
                "message_id": claim.message_id,
                "attempt": claim.attempt,
                "fence": claim.fence,
                "revision": claim.revision,
                "claim_done_ns": t1,
                "tx_acquired_ns": claim_tx.get("acquired_ns") if claim_tx else None,
                "tx_committed_ns": claim_tx.get("committed_ns") if claim_tx else None,
                "body": claim.body,
            }
        )
        # Nontrivial per-task work happens outside the SQLite transaction.
        w0 = time.perf_counter_ns()
        model_result = None
        try:
            if args.work_mode == "model":
                model_result = _model_request(
                    key,
                    claim.body,
                    max_tokens=args.model_max_tokens,
                    use_tunnel=args.model_tunnel,
                    timeout=args.model_timeout,
                )
                model_result["message_id"] = claim.message_id
                model_result["worker"] = args.owner
                model_results.append(model_result)
                work_ms = model_result.get("latency_ms", round((time.perf_counter_ns() - w0) / 1e6, 3))
            else:
                work_info = _do_work(args, claim.message_id, claim.body)
                work_ms = work_info["work_ms"]
        except Exception as exc:  # noqa: BLE001
            work_ms = round((time.perf_counter_ns() - w0) / 1e6, 3)
            if args.work_mode == "model":
                model_results.append(
                    {
                        "message_id": claim.message_id,
                        "worker": args.owner,
                        "latency_ms": work_ms,
                        "error": type(exc).__name__ + ":" + str(exc)[:160],
                    }
                )
            else:
                errors.append(f"work:{type(exc).__name__}:{str(exc)[:160]}")

        current_op["name"] = "ack"
        a0 = time.perf_counter_ns()
        result_text = "ok"
        if args.work_mode == "model" and model_results and model_results[-1].get("message_id") == claim.message_id:
            mr = model_results[-1]
            result_text = "model_error" if mr.get("error") else "model:" + str(mr.get("content_head", ""))[:20]
        try:
            box.ack(claim, result=result_text)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"ack:{type(exc).__name__}:{str(exc)[:160]}")
            break
        a1 = time.perf_counter_ns()
        acked += 1
        last_ack_ns = a1
        op_events.append({"op": "ack", "start_ns": a0, "end_ns": a1, "latency_ms": (a1 - a0) / 1e6})
        acked_events.append(
            {
                "message_id": claim.message_id,
                "ack_done_ns": a1,
                "work_ms": round(work_ms, 3),
                "attempt": claim.attempt,
                "fence": claim.fence,
            }
        )

    cpu1 = os.times()
    end_ns = time.monotonic_ns()
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    tx_waits = [e["wait_ns"] / 1e6 for e in tx_events if "wait_ns" in e]
    tx_holds = [e["hold_ns"] / 1e6 for e in tx_events if "hold_ns" in e]
    tx_attempts = [e["attempts"] for e in tx_events if "attempts" in e]
    claim_lat = [e["latency_ms"] for e in op_events if e["op"] == "claim"]
    ack_lat = [e["latency_ms"] for e in op_events if e["op"] == "ack"]
    payload = {
        "pid": os.getpid(),
        "owner": args.owner,
        "ready_mono_ns": ready_ns,
        "release_mono_ns": release_ns,
        "first_claim_mono_ns": first_claim_ns,
        "last_ack_mono_ns": last_ack_ns,
        "end_mono_ns": end_ns,
        "open_ms": round(open_ms, 3),
        "claimed": claimed,
        "acked": acked,
        "claim_attempts": claim_attempts,
        "empty_polls": empty_polls,
        "errors": errors,
        "claimed_events": claimed_events,
        "acked_events": acked_events,
        "model_results": model_results,
        "tx_events": tx_events,
        "tx_lock_wait_ms": _stats(tx_waits),
        "tx_hold_ms": _stats(tx_holds),
        "tx_begin_attempts": _stats([float(v) for v in tx_attempts]),
        "tx_begin_attempts_over_1": sum(1 for v in tx_attempts if v > 1),
        "tx_lock_wait_over_0_5ms": sum(1 for v in tx_waits if v > 0.5),
        "tx_lock_wait_over_2ms": sum(1 for v in tx_waits if v > 2.0),
        "claim_latency_ms": _stats(claim_lat),
        "ack_latency_ms": _stats(ack_lat),
        "cpu_user_s": round(cpu1.user - cpu0.user, 4),
        "cpu_system_s": round(cpu1.system - cpu0.system, 4),
        "maxrss_kb": rss_kb,
        "work_mode": args.work_mode,
        "work_ms": args.work_ms,
        "lease_ms": args.lease_ms,
    }
    _write_json_atomic(args.marker, payload)
    try:
        box.close()
    except Exception:
        pass
    return 0


def _spawn_workers(args, db: Path, work: Path, consumers: int, count: int) -> tuple[list[subprocess.Popen], list[Path]]:
    procs = []
    markers = []
    start_file = work / "start"
    for i in range(consumers):
        marker = work / f"worker-{i}.json"
        markers.append(marker)
        argv = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "--worker",
            "--src",
            args.src,
            "--db",
            str(db),
            "--recipient",
            args.recipient,
            "--owner",
            f"w-{i}",
            "--lease-ms",
            str(args.lease_ms),
            "--count",
            str(count),
            "--marker",
            str(marker),
            "--start-file",
            str(start_file),
            "--work-mode",
            args.work_mode,
            "--work-ms",
            str(args.work_ms),
            "--model-max-tokens",
            str(args.model_max_tokens),
            "--model-timeout",
            str(args.model_timeout),
        ]
        if args.model_tunnel:
            argv.append("--model-tunnel")
        if args.work_mode == "model":
            argv.extend(["--api-key-file", args.api_key_file])
        procs.append(subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    return procs, markers


def _wait_for_markers(markers: list[Path], procs: list[subprocess.Popen], timeout_s: float) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if all(p.exists() for p in markers):
            return
        for proc in procs:
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise RuntimeError(f"worker exited early rc={proc.returncode} out={out!r} err={err!r}")
        time.sleep(0.005)
    raise TimeoutError(f"workers not ready: {[str(p) for p in markers if not p.exists()]}")


def _run_trial(args, mailbox_mod, consumers: int, count: int, repeat: int) -> dict:
    trial_dir = Path(args.workdir) / f"{args.work_mode}-{consumers}c-{repeat}"
    trial_dir.mkdir(parents=True, exist_ok=True)
    db = trial_dir / "mailbox.db"
    if db.exists():
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
    with mailbox_mod.Mailbox(db) as box:
        for i in range(count):
            a = 2 + (i % 5)
            b = 3 + (i % 7)
            body = (
                f"Compute {a}+{b}. Answer with the integer only."
                if args.work_mode == "model"
                else f"task-{i}"
            )
            box.enqueue(args.recipient, body, message_id=f"m-{i}")
    start_file = trial_dir / "start"
    start_file.unlink(missing_ok=True)
    t_spawn0 = time.monotonic_ns()
    procs, markers = _spawn_workers(args, db, trial_dir, consumers, count)
    try:
        _wait_for_markers(markers, procs, timeout_s=60.0)
        ready_payloads = [_read_json(str(m)) for m in markers]
        all_ready_ns = time.monotonic_ns()
        target_ns = all_ready_ns + 250_000_000  # 250 ms synchronized window
        tmp = trial_dir / "start.tmp"
        tmp.write_text(str(target_ns), encoding="utf-8")
        os.replace(tmp, start_file)
        # Wait until release deadline has passed before waiting for process exit.
        while time.monotonic_ns() < target_ns:
            time.sleep(0.0005)
        outputs = []
        stderr = []
        for proc in procs:
            out, err = proc.communicate(timeout=args.worker_timeout)
            outputs.append(out)
            stderr.append(err)
        all_exit_ns = time.monotonic_ns()
        rcs = [proc.returncode for proc in procs]
        if any(rc != 0 for rc in rcs):
            raise RuntimeError(f"worker rc={rcs} stderr={stderr!r} stdout={outputs!r}")
    except BaseException:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        raise

    workers = [_read_json(str(m)) for m in markers]
    # Verify mailbox state.
    with mailbox_mod.Mailbox(db) as box:
        rows = box.list_messages()
        statuses = {}
        for row in rows:
            statuses.setdefault((row.status, row.attempt), 0)
            statuses[(row.status, row.attempt)] += 1
    expected_ids = [f"m-{i}" for i in range(count)]
    claimed_flat = [e["message_id"] for w in workers for e in w["claimed_events"]]
    acked_flat = [e["message_id"] for w in workers for e in w["acked_events"]]
    duplicates = len(acked_flat) - len(set(acked_flat))
    # FIFO verification from tx serialization order (acquire timestamp is unique per tx).
    claim_events = []
    for w in workers:
        for e in w["claimed_events"]:
            claim_events.append({"owner": w["owner"], **e})
    ordered = sorted(
        claim_events, key=lambda e: (e.get("tx_acquired_ns") is None, e.get("tx_acquired_ns") or 0)
    )
    claim_order_ids = [e["message_id"] for e in ordered]
    redispatched = sum(1 for e in claim_events if e["attempt"] != 1)

    def _mk_worker_summary(w: dict) -> dict:
        mr = w.get("model_results", [])
        mr_ok = [m for m in mr if not m.get("error")]
        usage = {
            "calls": len(mr),
            "errors": sum(1 for m in mr if m.get("error")),
            "prompt_tokens": sum(int(m.get("prompt_tokens") or 0) for m in mr_ok),
            "completion_tokens": sum(int(m.get("completion_tokens") or 0) for m in mr_ok),
            "total_tokens": sum(int(m.get("total_tokens") or 0) for m in mr_ok),
            "reasoning_tokens": sum(int(m.get("reasoning_tokens") or 0) for m in mr_ok),
            "latency_ms": _stats([m["latency_ms"] for m in mr]),
        }
        return {
            "owner": w["owner"],
            "claimed": w["claimed"],
            "acked": w["acked"],
            "claim_attempts": w["claim_attempts"],
            "empty_polls": w["empty_polls"],
            "errors": w["errors"],
            "open_ms": w["open_ms"],
            "tx_lock_wait_ms": w["tx_lock_wait_ms"],
            "tx_hold_ms": w["tx_hold_ms"],
            "tx_begin_attempts_over_1": w["tx_begin_attempts_over_1"],
            "tx_lock_wait_over_0_5ms": w["tx_lock_wait_over_0_5ms"],
            "tx_lock_wait_over_2ms": w["tx_lock_wait_over_2ms"],
            "claim_latency_ms": w["claim_latency_ms"],
            "ack_latency_ms": w["ack_latency_ms"],
            "work_ms_total": round(sum(e["work_ms"] for e in w["acked_events"]), 4),
            "cpu_user_s": w["cpu_user_s"],
            "cpu_system_s": w["cpu_system_s"],
            "maxrss_kb": w["maxrss_kb"],
            "ready_delay_ms": round((w["ready_mono_ns"] - t_spawn0) / 1e6, 3),
            "release_delay_ms": round((w["release_mono_ns"] - target_ns) / 1e6, 3),
            "first_claim_from_release_ms": (
                None
                if w["first_claim_mono_ns"] is None
                else round((w["first_claim_mono_ns"] - target_ns) / 1e6, 3)
            ),
            "model": usage if mr else None,
        }

    worker_summaries = [_mk_worker_summary(w) for w in workers]
    last_ack_ns_candidates = [
        e["ack_done_ns"] for w in workers for e in w["acked_events"]
    ]
    last_ack_ns = max(last_ack_ns_candidates) if last_ack_ns_candidates else None
    all_ready_actual = max(w["ready_mono_ns"] for w in workers)
    model_calls = [m for w in workers for m in w["model_results"]]
    model_ok = [m for m in model_calls if not m.get("error")]
    model_summary = None
    if model_calls:
        model_summary = {
            "model": MODEL,
            "request_params": {
                "max_tokens": args.model_max_tokens,
                "temperature": 0,
                "transport": "local tunnel to Rosetta gateway"
                if args.model_tunnel
                else DEFAULT_MODEL_ENDPOINT,
            },
            "calls": len(model_calls),
            "errors": len(model_calls) - len(model_ok),
            "prompt_tokens": sum(int(m.get("prompt_tokens") or 0) for m in model_ok),
            "completion_tokens": sum(int(m.get("completion_tokens") or 0) for m in model_ok),
            "total_tokens": sum(int(m.get("total_tokens") or 0) for m in model_ok),
            "reasoning_tokens": sum(int(m.get("reasoning_tokens") or 0) for m in model_ok),
            "latency_ms": _stats([m["latency_ms"] for m in model_ok]),
            "http_statuses": sorted({m.get("http_status") for m in model_calls}),
            "finish_reasons": sorted({str(m.get("finish_reason")) for m in model_ok}),
            "answer_checked": sum(
                1
                for w in workers
                for m in w.get("model_results", [])
                if not m.get("error")
                and _expected_answer(
                    next(
                        (
                            e["body"]
                            for e in w.get("claimed_events", [])
                            if e["message_id"] == m.get("message_id")
                        ),
                        "",
                    )
                )
                is not None
            ),
            "answer_matches_expected": sum(
                1
                for w in workers
                for m in w.get("model_results", [])
                if not m.get("error")
                and _expected_answer(
                    next(
                        (
                            e["body"]
                            for e in w.get("claimed_events", [])
                            if e["message_id"] == m.get("message_id")
                        ),
                        "",
                    )
                )
                == str(m.get("content_head", "")).strip()
            ),
            "cost": {
                "usd": None,
                "status": "not_available",
                "note": "rosetta gateway /v1/models publishes no price and reports no cost field; token usage is recorded instead. upstream provider ids omitted.",
            },
        }

    summary = {
        "scenario": args.work_mode,
        "consumers": consumers,
        "messages": count,
        "repeat": repeat,
        "duplicates": duplicates,
        "acked_total": len(acked_flat),
        "acked_all_messages_once": (
            duplicates == 0
            and len(acked_flat) == len(expected_ids)
            and set(acked_flat) == set(expected_ids)
        ),
        "claimed_total": len(claimed_flat),
        "redelivered_claims": redispatched,
        "fifo_claim_order_ok": claim_order_ids == expected_ids,
        "claim_order_ids": claim_order_ids,
        "status_counts": {f"{k[0]}:att{k[1]}": v for k, v in sorted(statuses.items())},
        "phase_ms": {
            "enqueue_and_setup": None,
            "spawn_ready": round((all_ready_actual - t_spawn0) / 1e6, 3),
            "barrier_window": round((target_ns - all_ready_actual) / 1e6, 3),
            "release_to_last_ack": None
            if last_ack_ns is None
            else round((last_ack_ns - target_ns) / 1e6, 3),
            "release_to_all_exit": round((all_exit_ns - target_ns) / 1e6, 3),
            "tail_after_last_ack": None
            if last_ack_ns is None
            else round((all_exit_ns - last_ack_ns) / 1e6, 3),
            "wall_total_spawn_to_exit": round((all_exit_ns - t_spawn0) / 1e6, 3),
        },
        "per_worker": worker_summaries,
        "model": model_summary,
        "work_mode": args.work_mode,
        "work_ms": args.work_ms,
    }
    _write_json_atomic(str(trial_dir / "summary.json"), summary)
    return summary


def _parent_main(args) -> int:
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    mailbox_mod = _load_mailbox(args.src)
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    active_root = Path(args.active_root).resolve()
    if active_root not in workdir.parents and workdir != active_root:
        raise SystemExit(f"workdir {workdir} must be under active root {active_root}")
    scenarios = []
    if args.scenario in ("repro", "all"):
        scenarios.append(("none", 0.0, args.consumers, args.messages, args.repro_repeats))
    if args.scenario in ("work", "all"):
        scenarios.append(("sleep", args.work_ms, args.consumers, args.messages, args.work_repeats))
    if args.scenario in ("model", "all"):
        scenarios.append(
            ("model", 0.0, args.model_consumers, args.model_messages, args.model_repeats)
        )
    results = []
    for mode, work_ms, consumers_list, messages, repeats in scenarios:
        args.work_mode = mode
        args.work_ms = work_ms
        for consumers in consumers_list:
            for repeat in range(repeats):
                # warmup only for repeat index -1? We do a warmup trial for the
                # first consumers cell per scenario, discarded from results.
                summary = _run_trial(args, mailbox_mod, consumers, messages, repeat)
                results.append(summary)
                print(
                    "TRIAL",
                    json.dumps(
                        {
                            "scenario": mode,
                            "consumers": consumers,
                            "repeat": repeat,
                            "phase_ms": summary["phase_ms"],
                            "acked": [w["acked"] for w in summary["per_worker"]],
                            "fifo_ok": summary["fifo_claim_order_ok"],
                            "duplicates": summary["duplicates"],
                        }
                    ),
                    flush=True,
                )
    payload = {
        "experiment": "fairness_probe",
        "mailbox_src": args.src,
        "active_root": str(active_root),
        "workdir": str(workdir),
        "python": sys.version.split()[0],
        "sqlite": __import__("sqlite3").sqlite_version,
        "source_commit": _git_head(args.src),
        "source_dirty": _git_source_dirty(args.src),
        "script_sha256": {"fairness_probe.py": _self_sha256()},
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "messages": args.messages,
        "consumer_counts": args.consumers,
        "work_ms": args.work_ms,
        "repro_repeats": args.repro_repeats,
        "work_repeats": args.work_repeats,
        "model_consumers": args.model_consumers,
        "model_messages": args.model_messages,
        "model_repeats": args.model_repeats,
        "trials": results,
        "model_pricing_note": "rosetta gateway exposes no price/cost field; token usage recorded per trial.",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(str(out), payload)
    print(f"WROTE {out}", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--worker", action="store_true")
    p.add_argument("--src", required=True)
    p.add_argument("--db")
    p.add_argument("--recipient", default="alice")
    p.add_argument("--owner", default="w-0")
    p.add_argument("--lease-ms", type=int, default=30_000)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--marker")
    p.add_argument("--start-file")
    p.add_argument("--work-mode", default="none", choices=["none", "sleep", "busy", "model"])
    p.add_argument("--work-ms", type=float, default=5.0)
    p.add_argument("--model-max-tokens", type=int, default=DEFAULT_PROMPT_TOKENS)
    p.add_argument("--model-timeout", type=float, default=60.0)
    p.add_argument("--model-tunnel", action="store_true")
    p.add_argument("--api-key-file")
    p.add_argument("--workdir")
    p.add_argument(
        "--active-root",
        default=os.environ.get("MANSIO_LOCAL_ACTIVE", "/var/tmp/mansio-v1/active"),
    )
    p.add_argument("--out")
    p.add_argument("--scenario", default="all", choices=["repro", "work", "model", "all"])
    p.add_argument("--consumers", type=lambda s: [int(x) for x in s.split(",") if x], default=[1, 2, 4, 8])
    p.add_argument("--messages", type=int, default=24)
    p.add_argument("--repro-repeats", type=int, default=3)
    p.add_argument("--work-repeats", type=int, default=3)
    p.add_argument("--model-consumers", type=lambda s: [int(x) for x in s.split(",") if x], default=[1, 4])
    p.add_argument("--model-messages", type=int, default=12)
    p.add_argument("--model-repeats", type=int, default=1)
    p.add_argument("--worker-timeout", type=float, default=240.0)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.worker:
        return _worker_main(args)
    return _parent_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
