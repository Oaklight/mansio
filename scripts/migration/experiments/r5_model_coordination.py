#!/usr/bin/env python3
"""R5: bounded inkling-2-small assisted coordination trials on lambda10.

For each trial, the cheap model proposes a load-balanced assignment of fixed
tasks to consumer queues; the real SQLite WAL mailbox on node-local ext4 then
executes the assignment with synchronized workers. Token usage, model latency,
plan validity, fairness, mailbox latency, lock waits, duplicates, redelivery,
CPU and memory are recorded. Model calls are sequential and bounded. The API
key is read from an environment variable and is never written to results.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import scaling_runtime as rt  # noqa: E402


class StopLadder(Exception):
    """Raised when a safety stop condition is reached."""


class ModelInfrastructureError(Exception):
    """Raised when the model API cannot be reached after bounded retries."""


def _parse_cells(text: str) -> list[tuple[int, int]]:
    cells: list[tuple[int, int]] = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        match = re.fullmatch(r"(\d+)\s*:\s*(\d+)", item)
        if not match:
            raise argparse.ArgumentTypeError(f"invalid cell spec: {item!r}")
        messages, consumers = int(match.group(1)), int(match.group(2))
        if messages <= 0 or consumers <= 0:
            raise argparse.ArgumentTypeError(f"cell must be positive: {item!r}")
        cells.append((messages, consumers))
    if not cells:
        raise argparse.ArgumentTypeError("at least one cell is required")
    return cells


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--mailbox-src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", default="")
    parser.add_argument("--model", default="inkling-2-small")
    parser.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
    parser.add_argument(
        "--connect-to",
        default=os.environ.get("MANSIO_R5_CONNECT_TO", ""),
        help="curl-style HOST:PORT:DEST_HOST:DEST_PORT TLS tunnel override",
    )
    parser.add_argument("--api-key-env", default="MANSIO_ROSETTA_API_KEY")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--model-timeout-s", type=float, default=30.0)
    parser.add_argument(
        "--cells",
        type=_parse_cells,
        default=_parse_cells(
            "24:2,24:4,24:8,24:16,24:32,100:2,100:4,100:8,100:16,100:32"
        ),
    )
    parser.add_argument("--warmup-cell", type=_parse_cells, default=_parse_cells("8:2"))
    parser.add_argument("--work-ms", type=float, default=1.0)
    parser.add_argument("--lease-ms", type=int, default=30_000)
    parser.add_argument("--busy-timeout-ms", type=int, default=10_000)
    parser.add_argument("--cell-timeout-s", type=float, default=30.0)
    parser.add_argument("--ready-timeout-s", type=float, default=15.0)
    parser.add_argument("--total-budget-s", type=float, default=180.0)
    parser.add_argument("--max-load1", type=float, default=4.0)
    parser.add_argument("--min-avail-mb", type=float, default=32768.0)
    parser.add_argument("--max-total-rss-mb", type=float, default=2048.0)
    return parser.parse_args()


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _model_prompt(messages: int, consumers: int) -> str:
    return (
        f"Assign exactly {messages} tasks with ids 0..{messages - 1} to "
        f"{consumers} workers with ids 0..{consumers - 1} so each worker gets "
        "a balanced number of tasks. Output only a JSON object with exactly "
        f"{consumers} arrays: "
        '{"assignments": [[...], ...]}. '
        "Every task id must appear exactly once. Do not include markdown, "
        "prose, or explanations. Keep the JSON compact."
    )


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that dials a local tunnel while keeping target SNI."""

    def __init__(
        self,
        host: str,
        port: int,
        dest_host: str,
        dest_port: int,
        timeout_s: float,
    ) -> None:
        super().__init__(
            host, port, timeout=timeout_s, context=ssl.create_default_context()
        )
        self._dest = (dest_host, dest_port)

    def connect(self) -> None:
        raw = socket.create_connection(self._dest, self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _resolve_connect_to(
    api_base: str, connect_to: str
) -> tuple[str, int, int, int] | None:
    parsed = urlsplit(api_base)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not connect_to:
        return None
    parts = connect_to.split(":")
    if len(parts) != 4:
        raise ValueError(f"invalid connect_to {connect_to!r}")
    target_host, target_port, dest_host, dest_port = parts
    if target_host != host or int(target_port) != port:
        return None
    return dest_host, int(dest_port), port, port


def _call_model(
    *,
    api_base: str,
    connect_to: str,
    api_key: str,
    model: str,
    prompt: str,
    max_tokens: int,
    temperature: float,
    timeout_s: float,
) -> dict:
    parsed = urlsplit(api_base.rstrip("/"))
    if parsed.scheme != "https" or not parsed.hostname:
        return {
            "ok": False,
            "http_status": None,
            "latency_ms": 0.0,
            "error_type": "ValueError",
            "error": f"unsupported api base: {api_base!r}",
        }
    host = parsed.hostname
    port = parsed.port or 443
    path = parsed.path.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a load-balancing coordinator for a SQLite mailbox. "
                    "Reply with JSON only."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Content-Length": str(len(body_bytes)),
    }
    started = time.perf_counter_ns()
    try:
        tunnel = _resolve_connect_to(api_base, connect_to)
        if tunnel is None:
            conn: http.client.HTTPSConnection = http.client.HTTPSConnection(
                host, port, timeout=timeout_s, context=ssl.create_default_context()
            )
        else:
            dest_host, dest_port, _t_port, _dummy = tunnel
            conn = _TunnelHTTPSConnection(host, port, dest_host, dest_port, timeout_s)
        try:
            conn.request("POST", path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            http_status = int(resp.status)
            body = resp.read().decode("utf-8", errors="replace")
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
        return {
            "ok": False,
            "http_status": None,
            "latency_ms": elapsed_ms,
            "error_type": type(exc).__name__,
            "error": str(exc)[:300],
        }
    elapsed_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
    if http_status < 200 or http_status >= 300:
        return {
            "ok": False,
            "http_status": http_status,
            "latency_ms": elapsed_ms,
            "error_type": "HTTPStatus",
            "error": body[:300],
        }
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "http_status": http_status,
            "latency_ms": elapsed_ms,
            "error_type": "JSONDecodeError",
            "error": f"{exc}: {body[:200]}",
        }
    choices = data.get("choices") or []
    content = ""
    finish_reason = None
    if choices:
        first = choices[0] or {}
        finish_reason = first.get("finish_reason")
        message = first.get("message") or {}
        raw_content = message.get("content")
        if isinstance(raw_content, str):
            content = raw_content
        elif isinstance(raw_content, list):
            content = "".join(
                str(part.get("text", ""))
                for part in raw_content
                if isinstance(part, dict)
            )
        elif raw_content is not None:
            content = str(raw_content)
    usage_raw = data.get("usage") or {}
    details = usage_raw.get("completion_tokens_details") or {}
    prompt_tokens = usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0))
    completion_tokens = usage_raw.get(
        "completion_tokens", usage_raw.get("output_tokens", 0)
    )
    total_tokens = usage_raw.get(
        "total_tokens", int(prompt_tokens or 0) + int(completion_tokens or 0)
    )
    reasoning_tokens = details.get("reasoning_tokens", 0)
    return {
        "ok": True,
        "http_status": http_status,
        "latency_ms": elapsed_ms,
        "request_id": data.get("id"),
        "response_model": data.get("model"),
        "finish_reason": finish_reason,
        "content": content,
        "usage": {
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "total_tokens": int(total_tokens or 0),
            "reasoning_tokens": int(reasoning_tokens or 0),
        },
        "cost_usd": None,
    }


def _extract_plan(
    content: str, messages: int, consumers: int
) -> tuple[list[list[int]] | None, str | None]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None, "no JSON object in model content"
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(data, dict) or "assignments" not in data:
        return None, "missing assignments key"
    raw = data["assignments"]
    assignments: list[list[int]] | None = None
    if isinstance(raw, list):
        if len(raw) != consumers:
            return None, f"expected {consumers} arrays, got {len(raw)}"
        assignments = []
        for item in raw:
            if not isinstance(item, list):
                return None, "assignment entry is not an array"
            if any(
                not isinstance(value, int) or isinstance(value, bool) for value in item
            ):
                return None, "assignment contains non-integer task id"
            assignments.append(list(item))
    elif isinstance(raw, dict):
        try:
            keys = sorted(raw.keys(), key=lambda key: int(key))
        except (TypeError, ValueError):
            return None, "assignment dict keys are not worker ids"
        if len(keys) != consumers:
            return None, f"expected {consumers} worker keys, got {len(keys)}"
        assignments = []
        for key in keys:
            item = raw[key]
            if not isinstance(item, list) or any(
                not isinstance(value, int) or isinstance(value, bool) for value in item
            ):
                return None, "assignment dict value is not an integer array"
            assignments.append(list(item))
    else:
        return None, "assignments is not a list or object"
    flat = [value for item in assignments for value in item]
    if len(flat) != len(set(flat)):
        return None, "duplicate task ids in assignments"
    if sorted(flat) != list(range(messages)):
        return None, "assignments do not cover exactly 0..messages-1"
    return assignments, None


def _fallback_plan(messages: int, consumers: int) -> list[list[int]]:
    return [list(range(index, messages, consumers)) for index in range(consumers)]


def _ids_sha256(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()


def _model_plan_call(
    *,
    api_base: str,
    connect_to: str,
    api_key: str,
    model: str,
    messages: int,
    consumers: int,
    max_tokens: int,
    temperature: float,
    timeout_s: float,
    max_retries: int,
) -> dict:
    prompt = _model_prompt(messages, consumers)
    attempts: list[dict] = []
    final_response: dict | None = None
    plan: list[list[int]] | None = None
    validation_error: str | None = None
    total_prompt = total_completion = total_reasoning = total_all = 0
    for attempt_index in range(max_retries + 1):
        response = _call_model(
            api_base=api_base,
            connect_to=connect_to,
            api_key=api_key,
            model=model,
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_s=timeout_s,
        )
        usage = response.get("usage") or {}
        total_prompt += int(usage.get("prompt_tokens", 0))
        total_completion += int(usage.get("completion_tokens", 0))
        total_reasoning += int(usage.get("reasoning_tokens", 0))
        total_all += int(usage.get("total_tokens", 0))
        attempt_record = {
            "attempt": attempt_index + 1,
            "ok": response.get("ok"),
            "http_status": response.get("http_status"),
            "latency_ms": response.get("latency_ms"),
            "finish_reason": response.get("finish_reason"),
            "error_type": response.get("error_type"),
            "error": response.get("error"),
            "usage": usage,
        }
        attempts.append(attempt_record)
        if not response.get("ok"):
            final_response = response
            validation_error = response.get("error") or "model call failed"
            if attempt_index < max_retries:
                continue
            break
        candidate, error = _extract_plan(
            response.get("content", ""), messages, consumers
        )
        if candidate is not None and error is None:
            plan = candidate
            validation_error = None
            final_response = response
            break
        validation_error = error
        final_response = response
        if attempt_index < max_retries:
            continue
    return {
        "prompt": prompt,
        "attempts": attempts,
        "response": final_response,
        "plan": plan,
        "validation_error": validation_error,
        "usage_totals": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "reasoning_tokens": total_reasoning,
            "total_tokens": total_all,
            "calls": len(attempts),
        },
        "calls": len(attempts),
    }


def _run_model_trial(
    *,
    mailbox_mod,
    mailbox_src: Path,
    active_root: Path,
    work_root: Path,
    trial_name: str,
    messages: int,
    consumers: int,
    args: argparse.Namespace,
    api_key: str,
) -> dict:
    plan_call = _model_plan_call(
        api_base=args.api_base,
        connect_to=args.connect_to,
        api_key=api_key,
        model=args.model,
        messages=messages,
        consumers=consumers,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        timeout_s=args.model_timeout_s,
        max_retries=args.max_retries,
    )
    response = plan_call["response"] or {}
    if plan_call["plan"] is not None:
        assignments = plan_call["plan"]
        plan_valid = True
        fallback_used = False
    else:
        assignments = _fallback_plan(messages, consumers)
        plan_valid = False
        fallback_used = True
    plan_counts = [len(item) for item in assignments]
    plan_gini = rt.gini(plan_counts)
    queues = {
        f"worker-{worker}": [f"m-{task:05d}" for task in assignments[worker]]
        for worker in range(consumers)
    }
    workers = [
        {
            "owner": f"model-w-{worker}",
            "recipient": f"worker-{worker}",
            "max_acks": len(assignments[worker]),
        }
        for worker in range(consumers)
    ]
    started_trial = time.time()
    execution = rt.execute_trial(
        mailbox_mod=mailbox_mod,
        mailbox_src=mailbox_src,
        active_root=active_root,
        work_root=work_root,
        trial_name=trial_name,
        queues=queues,
        workers=workers,
        work_ms=args.work_ms,
        lease_ms=args.lease_ms,
        busy_timeout_ms=args.busy_timeout_ms,
        timeout_s=args.cell_timeout_s,
        ready_timeout_s=args.ready_timeout_s,
    )
    per_worker = execution["metrics"].get("per_worker", [])
    assignment_matches = True
    for worker, item in enumerate(per_worker):
        expected_ids = [f"m-{task:05d}" for task in assignments[worker]]
        if item.get("acked_ids_sha256") != _ids_sha256(expected_ids):
            assignment_matches = False
    model_ok = bool(response.get("ok"))
    execution_ok = bool(execution["ok"])
    summary = {
        "trial": trial_name,
        "messages": messages,
        "consumers": consumers,
        "ok": model_ok and execution_ok and plan_valid and assignment_matches,
        "model_ok": model_ok,
        "execution_ok": execution_ok,
        "plan_valid": plan_valid,
        "fallback_used": fallback_used,
        "assignment_matches_execution": assignment_matches,
        "validation_error": plan_call["validation_error"],
        "model": {
            "name": args.model,
            "response_model": response.get("response_model"),
            "request_id": response.get("request_id"),
            "finish_reason": response.get("finish_reason"),
            "http_status": response.get("http_status"),
            "latency_ms": response.get("latency_ms"),
            "raw_content": (response.get("content") or "")[:4000],
            "usage": plan_call["usage_totals"],
            "attempt_usage": [
                attempt.get("usage") for attempt in plan_call["attempts"]
            ],
            "attempts": plan_call["attempts"],
            "cost_usd": None,
            "content_sha256": hashlib.sha256(
                (response.get("content") or "").encode("utf-8")
            ).hexdigest(),
        },
        "plan": {
            "assignments": assignments,
            "per_worker_counts": plan_counts,
            "gini": plan_gini,
            "min": min(plan_counts) if plan_counts else 0,
            "max": max(plan_counts) if plan_counts else 0,
        },
        "mailbox": execution["metrics"],
        "execution_errors": execution["errors"][:8],
        "elapsed_ms": round((time.time() - started_trial) * 1000.0, 3),
    }
    if not model_ok and response.get("error"):
        raise ModelInfrastructureError(
            f"model call failed at {trial_name}: {response.get('error_type')}: "
            f"{response.get('error')}"
        )
    return summary


def _aggregate_model_trials(trials: list[dict]) -> dict:
    return {
        "trials": len(trials),
        "all_ok": all(bool(trial["ok"]) for trial in trials),
        "plan_valid_count": sum(1 for trial in trials if trial["plan_valid"]),
        "fallback_count": sum(1 for trial in trials if trial["fallback_used"]),
        "model_latency_ms": rt.ms_stats(
            [
                float(trial["model"]["latency_ms"])
                for trial in trials
                if isinstance(trial["model"].get("latency_ms"), (int, float))
            ]
        ),
        "model_calls": sum(
            int(trial["model"]["usage"].get("calls", 0)) for trial in trials
        ),
        "prompt_tokens": sum(
            int(trial["model"]["usage"].get("prompt_tokens", 0)) for trial in trials
        ),
        "completion_tokens": sum(
            int(trial["model"]["usage"].get("completion_tokens", 0)) for trial in trials
        ),
        "reasoning_tokens": sum(
            int(trial["model"]["usage"].get("reasoning_tokens", 0)) for trial in trials
        ),
        "total_tokens": sum(
            int(trial["model"]["usage"].get("total_tokens", 0)) for trial in trials
        ),
        "cost_usd": None,
        "cost_status": "unavailable",
        "cost_note": (
            "Rosetta /v1/models metadata exposes no pricing fields; token usage "
            "and latency are recorded and no cost estimate is invented"
        ),
        "wall_ms": rt.scalar_aggregate(trials, "mailbox.wall_ms"),
        "throughput_msg_s": rt.scalar_aggregate(trials, "mailbox.throughput_msg_s"),
        "gini_acked": rt.scalar_aggregate(trials, "mailbox.fairness.gini_acked"),
        "plan_gini": rt.scalar_aggregate(trials, "plan.gini"),
        "queue_p50_ms": rt.scalar_aggregate(trials, "mailbox.latency_ms.queue.p50"),
        "queue_p95_ms": rt.scalar_aggregate(trials, "mailbox.latency_ms.queue.p95"),
        "queue_p99_ms": rt.scalar_aggregate(trials, "mailbox.latency_ms.queue.p99"),
        "lock_wait_total_ms": rt.scalar_aggregate(
            trials, "mailbox.lock_wait_ms.total_ms"
        ),
        "lock_wait_p95_ms": rt.scalar_aggregate(trials, "mailbox.lock_wait_ms.all.p95"),
        "duplicates": rt.scalar_aggregate(trials, "mailbox.correctness.duplicates"),
        "redelivered": rt.scalar_aggregate(
            trials, "mailbox.correctness.redelivered_attempt_gt_1"
        ),
    }


def main() -> int:
    args = _parse_args()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    started_monotonic = time.monotonic()
    active_root = Path(args.active_root).resolve()
    shared_root = Path(args.shared_root).resolve()
    mailbox_src = Path(args.mailbox_src).resolve()
    out_path = Path(args.out)

    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        print(
            f"ERROR: missing API key environment variable {args.api_key_env}",
            file=sys.stderr,
        )
        return 1
    shared_fs = rt.fs_type(shared_root)
    active_fs = rt.fs_type(active_root)
    if shared_fs not in ("nfs", "nfs4"):
        print(
            f"ERROR: shared root {shared_root} is not NFS ({shared_fs})",
            file=sys.stderr,
        )
        return 1
    if active_fs != "ext4":
        print(
            f"ERROR: active root {active_root} is not ext4 ({active_fs})",
            file=sys.stderr,
        )
        return 1
    if not mailbox_src.joinpath("mansio_v1", "mailbox.py").is_file():
        print(f"ERROR: mailbox source missing under {mailbox_src}", file=sys.stderr)
        return 1
    if not active_root.is_dir():
        print(f"ERROR: active root missing: {active_root}", file=sys.stderr)
        return 1
    shared_sqlite = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite:
        print(
            f"ERROR: SQLite files under shared root before run: {shared_sqlite[:5]}",
            file=sys.stderr,
        )
        return 1

    common.configure_sources(cas_src=None, mailbox_src=mailbox_src)
    mailbox_mod = common.import_mailbox()
    host = rt.host_snapshot()
    work_root = Path(tempfile.mkdtemp(prefix="r5-work-", dir=active_root))
    os.chmod(work_root, 0o700)

    policy = {
        "checked": True,
        "sources": rt.POLICY_SOURCES,
        "lambda10_classification": (
            "CELS managed compute environment (LAMBDA) listed under managed compute "
            "for the 240 data center; CELS policy directs CPU-heavy jobs to compute "
            "nodes and prohibits them on home/login nodes"
        ),
        "site_owner_specific_approval": (
            "unconfirmed: no local permission/quota file or ticket found; "
            "user explicitly confirmed lambda10 + inkling-2-small for Mansio "
            "research within site policy and bounded resource safety"
        ),
        "decision": (
            "bounded sequential model-assisted coordination trials with 1-CPU "
            "affinity, nice 19, ulimits, per-cell timeout, total budget, and "
            "load/memory stop conditions"
        ),
    }
    safety = {
        "cpu_affinity": host["cpu_affinity"],
        "nice": host["nice"],
        "max_load1": args.max_load1,
        "contention_stop_metric": "other_user_runnable_tasks",
        "max_other_user_runnable": args.max_load1,
        "min_avail_mb": args.min_avail_mb,
        "total_budget_s": args.total_budget_s,
        "cell_timeout_s": args.cell_timeout_s,
        "model_timeout_s": args.model_timeout_s,
        "max_retries": args.max_retries,
        "model_concurrency_requests": 1,
        "max_total_rss_mb": args.max_total_rss_mb,
        "worker_rlimits": {
            "RLIMIT_AS_mib": 512,
            "RLIMIT_CPU_s": 20,
            "RLIMIT_NOFILE": 128,
            "RLIMIT_FSIZE_mib": 64,
        },
        "outer_runner_ulimits": {
            "cpu_s": 120,
            "virtual_memory_kib": 2097152,
            "open_files": 256,
            "file_size_kib": 65536,
        },
    }

    warmup: dict | None = None
    trials: list[dict] = []
    failures: list[dict] = []
    stopped: dict | None = None
    status = "running"
    model_calls_total = 0
    model_calls_ok = 0
    try:
        warmup_messages, warmup_consumers = args.warmup_cell[0]
        reason = rt.check_safety(
            max_load1=args.max_load1,
            min_avail_mb=args.min_avail_mb,
            total_budget_s=args.total_budget_s,
            started_monotonic=started_monotonic,
            where="warmup",
        )
        if reason:
            raise StopLadder(reason)
        try:
            warmup = _run_model_trial(
                mailbox_mod=mailbox_mod,
                mailbox_src=mailbox_src,
                active_root=active_root,
                work_root=work_root,
                trial_name=f"warmup-m{warmup_messages}-c{warmup_consumers}",
                messages=warmup_messages,
                consumers=warmup_consumers,
                args=args,
                api_key=api_key,
            )
            model_calls_total += int(warmup["model"]["usage"].get("calls", 0))
            model_calls_ok += sum(
                1 for attempt in warmup["model"]["attempts"] if attempt.get("ok")
            )
            print(
                f"MODEL warmup m{warmup_messages}-c{warmup_consumers}: "
                f"latency={warmup['model']['latency_ms']}ms "
                f"tokens={warmup['model']['usage']['total_tokens']} "
                f"plan_valid={warmup['plan_valid']} "
                f"wall={warmup['mailbox']['wall_ms']}ms",
                flush=True,
            )
        except ModelInfrastructureError as exc:
            failures.append({"trial": "warmup", "phase": "model", "errors": [str(exc)]})
            status = "failed"

        if status == "running":
            for messages, consumers in args.cells:
                cell_name = f"m{messages}-c{consumers}"
                reason = rt.check_safety(
                    max_load1=args.max_load1,
                    min_avail_mb=args.min_avail_mb,
                    total_budget_s=args.total_budget_s,
                    started_monotonic=started_monotonic,
                    where=cell_name,
                )
                if reason:
                    raise StopLadder(reason)
                try:
                    trial = _run_model_trial(
                        mailbox_mod=mailbox_mod,
                        mailbox_src=mailbox_src,
                        active_root=active_root,
                        work_root=work_root,
                        trial_name=cell_name,
                        messages=messages,
                        consumers=consumers,
                        args=args,
                        api_key=api_key,
                    )
                except ModelInfrastructureError as exc:
                    failures.append(
                        {"trial": cell_name, "phase": "model", "errors": [str(exc)]}
                    )
                    status = "failed"
                    break
                model_calls_total += int(trial["model"]["usage"].get("calls", 0))
                model_calls_ok += sum(
                    1 for attempt in trial["model"]["attempts"] if attempt.get("ok")
                )
                trials.append(trial)
                if not trial["ok"]:
                    failures.append(
                        {
                            "trial": cell_name,
                            "phase": "validation_or_execution",
                            "errors": trial["execution_errors"][:8]
                            + (
                                [trial["validation_error"]]
                                if trial["validation_error"]
                                else []
                            ),
                        }
                    )
                print(
                    f"MODEL trial {cell_name}: "
                    f"latency={trial['model']['latency_ms']}ms "
                    f"tokens={trial['model']['usage']['total_tokens']} "
                    f"plan_valid={trial['plan_valid']} "
                    f"plan_gini={trial['plan']['gini']} "
                    f"wall={trial['mailbox']['wall_ms']}ms "
                    f"tput={trial['mailbox']['throughput_msg_s']}/s "
                    f"gini={trial['mailbox']['fairness']['gini_acked']} "
                    f"dup={trial['mailbox']['correctness']['duplicates']} "
                    f"redel={trial['mailbox']['correctness']['redelivered_attempt_gt_1']}",
                    flush=True,
                )
                rss_limit_kb = args.max_total_rss_mb * 1024
                if (
                    trial["mailbox"]["cpu_memory"]["workers_sum_maxrss_kb"]
                    > rss_limit_kb
                ):
                    raise StopLadder(
                        f"worker RSS sum "
                        f"{trial['mailbox']['cpu_memory']['workers_sum_maxrss_kb']} KiB > "
                        f"{args.max_total_rss_mb} MiB at {cell_name}"
                    )
            if status == "running":
                status = "complete"
    except StopLadder as exc:
        stopped = {
            "reason": str(exc),
            "elapsed_s": round(time.monotonic() - started_monotonic, 3),
        }
        status = "stopped"
        print(f"STOP {exc}", flush=True)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    shared_sqlite_after = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite_after:
        failures.append(
            {
                "trial": "post_run",
                "phase": "shared_root_check",
                "errors": [str(shared_sqlite_after[:10])],
            }
        )
        status = "failed"
    if failures and status == "complete":
        status = "failed"

    result_payload = {
        "experiment": "r5_model_coordination",
        "label": args.label,
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": status,
        "stopped": stopped,
        "failures": failures,
        "trials_requested": len(args.cells),
        "trials_completed": len(trials),
        "trials_ok": sum(1 for trial in trials if trial["ok"]),
        "trials_failed": sum(1 for trial in trials if not trial["ok"]),
        "model_calls_total": model_calls_total,
        "parameters": {
            "cells": [f"{messages}:{consumers}" for messages, consumers in args.cells],
            "warmup_cell": f"{args.warmup_cell[0][0]}:{args.warmup_cell[0][1]}",
            "work_ms": args.work_ms,
            "lease_ms": args.lease_ms,
            "busy_timeout_ms": args.busy_timeout_ms,
            "cell_timeout_s": args.cell_timeout_s,
            "ready_timeout_s": args.ready_timeout_s,
            "total_budget_s": args.total_budget_s,
            "model": args.model,
            "api_base": args.api_base,
            "connect_to": args.connect_to,
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "max_retries": args.max_retries,
            "model_timeout_s": args.model_timeout_s,
        },
        "model_settings": {
            "name": args.model,
            "api_base": args.api_base,
            "api_key_env": args.api_key_env,
            "api_key_recorded": False,
            "api_key_present": True,
            "cost_usd": None,
            "cost_status": "unavailable",
            "cost_note": (
                "Rosetta /v1/models metadata exposes no pricing fields; token "
                "usage and latency are recorded; no cost estimate is invented"
            ),
            "pricing_metadata_checked": True,
        },
        "policy": policy,
        "safety": safety,
        "host_snapshot": host,
        "source_commits": common.source_commits(
            mailbox_src=mailbox_src, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [
                __file__,
                Path(__file__).parent / "common.py",
                Path(__file__).parent / "scaling_runtime.py",
                Path(__file__).parent / "scaling_worker.py",
            ]
        ),
        "paths": {
            "active_root": str(active_root),
            "shared_root": str(shared_root),
            "shared_fs": shared_fs,
            "active_fs": active_fs,
            "mailbox_src": str(mailbox_src),
        },
        "shared_sqlite_artifacts_after": shared_sqlite_after,
        "warmup": warmup,
        "trials": trials,
        "aggregate": _aggregate_model_trials(trials) if trials else {"trials": 0},
    }
    _write_json(out_path, result_payload)
    print(
        f"RESULT r5 status={status} trials={result_payload['trials_ok']}/"
        f"{result_payload['trials_requested']} calls={model_calls_ok}/{model_calls_total}",
        flush=True,
    )
    if status == "complete":
        return 0
    if status == "stopped":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
