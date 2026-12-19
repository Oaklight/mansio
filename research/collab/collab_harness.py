#!/usr/bin/env python3
"""Bounded dependent multi-agent collaboration experiments for Mansio v1.

Suites
  core    : protocols x agent counts (2/4/8/16) x seeds, real inkling-2-small agents
  models  : homogeneous and mixed-role model pipelines at fixed agents=4
  fault521: synthetic HTTP 521 injection on selected logical calls, both protocols
  crash   : real subprocess agents with one SIGKILL after claim/before ack
  stale   : deterministic lease-takeover stale-completion check, no model calls

Live SQLite files live only under ``--active-root`` (node-local ext4). Results
are written only to ``--out`` (durable NFS on lambda10). API keys are read from
an env var or key file and never serialized; logs and results exclude them.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import random
import re
import resource
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model_client as mc  # noqa: E402
import protocols as proto_mod  # noqa: E402
import workload as wl  # noqa: E402

MODELS = [
    "inkling-2-small",
    "muse-spark-open",
    "ergo",
    "nemochonk-flash",
    "nemochonk-nano",
]
SHORT = {
    "inkling-2-small": "inkling",
    "muse-spark-open": "muse",
    "ergo": "ergo",
    "nemochonk-flash": "flash",
    "nemochonk-nano": "nano",
}
SCRIPT_FILES = [
    "model_client.py",
    "protocols.py",
    "workload.py",
    "collab_harness.py",
    "analyze_collab.py",
    "run_collab.sh",
]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_info(path: Path) -> dict[str, Any]:
    def run(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(path), *args], text=True, timeout=10, stderr=subprocess.DEVNULL
            ).strip()
        except Exception:
            return "unknown"

    status = run("status", "--porcelain")
    return {
        "commit": run("rev-parse", "--short=12", "HEAD"),
        "dirty": bool(status.strip()) if status != "unknown" else None,
    }


def fs_info(path: Path) -> str:
    try:
        out = subprocess.check_output(
            ["findmnt", "-no", "FSTYPE,SOURCE", "-T", str(path.resolve())],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def other_user_runnable() -> int:
    my_uid = os.getuid()
    count = 0
    try:
        entries = os.listdir("/proc")
    except OSError:
        return 0
    for entry in entries:
        if not entry.isdigit():
            continue
        path = f"/proc/{entry}"
        try:
            uid = os.stat(path).st_uid
            if uid == my_uid or uid < 1000:
                continue
            stat = Path(path, "stat").read_text(encoding="utf-8", errors="replace")
            tail = stat.rsplit(")", 1)[1].strip().split()
            if tail and tail[0] == "R":
                count += 1
        except (OSError, IndexError):
            continue
    return count


def mem_available_kb() -> int:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def host_snapshot() -> dict[str, Any]:
    limits = {}
    for name in ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_NOFILE", "RLIMIT_FSIZE", "RLIMIT_NPROC"):
        kind = getattr(resource, name, None)
        if kind is not None:
            limits[name] = list(resource.getrlimit(kind))
    try:
        affinity = sorted(os.sched_getaffinity(0))
    except Exception:
        affinity = []
    load1, load5, load15 = os.getloadavg()
    return {
        "hostname": platform.node(),
        "kernel": platform.release(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "cpu_count": os.cpu_count(),
        "cpu_affinity": affinity,
        "nice": os.nice(0),
        "loadavg": [round(load1, 3), round(load5, 3), round(load15, 3)],
        "other_user_runnable": other_user_runnable(),
        "mem_available_kb": mem_available_kb(),
        "rlimits": limits,
        "captured_at": now_iso(),
    }


def safety_stop_reason(args: argparse.Namespace) -> str | None:
    other = other_user_runnable()
    if other > args.max_load1:
        return f"other_user_runnable {other} > {args.max_load1}"
    avail = mem_available_kb()
    if avail and avail < args.min_avail_mb * 1024:
        return f"available memory {avail / 1024:.1f} MiB < {args.min_avail_mb} MiB"
    return None


def find_sqlite_artifacts_under(root: Path) -> list[str]:
    hits: list[str] = []
    if not root.exists():
        return hits
    for path in root.rglob("*"):
        if path.is_file() and (
            path.name.endswith((".db", "-wal", "-shm", "-journal"))
        ):
            hits.append(str(path))
    return sorted(hits)


def host_environment_valid(active_root: Path, shared_root: Path) -> dict[str, Any]:
    active_fs = fs_info(active_root)
    shared_fs = fs_info(shared_root)
    active_real = active_root.resolve()
    shared_real = shared_root.resolve()
    if active_real == shared_real or shared_real in active_real.parents:
        raise SystemExit("ERROR: active_root must not be inside shared_root")
    if not active_fs.startswith("ext4"):
        raise SystemExit(f"ERROR: active_root {active_real} is not ext4 ({active_fs})")
    if not (shared_fs.startswith("nfs")):
        raise SystemExit(f"ERROR: shared_root {shared_real} is not NFS ({shared_fs})")
    return {"active_fs": active_fs, "shared_fs": shared_fs}


def resolve_api_key(args: argparse.Namespace) -> str:
    key = ""
    if getattr(args, "api_key_file", ""):
        key = Path(args.api_key_file).read_text(encoding="utf-8").strip()
    else:
        key = os.environ.get(args.api_key_env, "").strip()
    if not key:
        raise SystemExit(f"ERROR: API key not found in env {args.api_key_env} or --api-key-file")
    return key


def model_configs() -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    for model in MODELS:
        configs.append(
            {
                "name": f"homogeneous_{SHORT[model]}",
                "type": "homogeneous",
                "stage_models": [model, model, model],
            }
        )
    configs.extend(
        [
            {
                "name": "mixed_flash_inkling_ergo",
                "type": "mixed_role",
                "stage_models": ["nemochonk-flash", "inkling-2-small", "ergo"],
            },
            {
                "name": "mixed_nano_inkling_flash",
                "type": "mixed_role",
                "stage_models": ["nemochonk-nano", "inkling-2-small", "nemochonk-flash"],
            },
            {
                "name": "mixed_inkling_muse_flash",
                "type": "mixed_role",
                "stage_models": ["inkling-2-small", "muse-spark-open", "nemochonk-flash"],
            },
        ]
    )
    return configs


def parse_common(args: argparse.Namespace) -> None:
    args.protocols = [p.strip() for p in args.protocols.split(",") if p.strip()]
    args.seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    args.agent_counts = [int(s.strip()) for s in args.agent_counts.split(",") if s.strip()]
    for p in args.protocols:
        if p not in proto_mod.PROTOCOL_CLASSES:
            raise SystemExit(f"ERROR: unknown protocol {p!r}")


def provenance(args: argparse.Namespace) -> dict[str, Any]:
    repo_root = HERE.parent.parent
    mailbox_path = Path(args.mailbox_src) / "mansio_v1" / "mailbox.py"
    return {
        "scripts": {
            name: sha256_file(HERE / name) for name in SCRIPT_FILES if (HERE / name).is_file()
        },
        "repo": git_info(repo_root),
        "mailbox_src": str(Path(args.mailbox_src).resolve()),
        "mailbox_py_sha256": sha256_file(mailbox_path) if mailbox_path.is_file() else None,
        "mailbox_git": git_info(Path(args.mailbox_src).resolve().parent.parent),
    }


def gateway_metadata(client: mc.GatewayClient) -> dict[str, Any]:
    health = client.health()
    models_resp = client.list_models()
    model_ids: list[str] = []
    if isinstance(models_resp.get("parsed"), dict):
        for item in models_resp["parsed"].get("data", []):
            if isinstance(item, dict) and item.get("id"):
                model_ids.append(str(item["id"]))
    legacy_aliases = ["nemohonk-flash", "nemohonk-nano"]
    model_ids_sorted = sorted(model_ids)
    return {
        "api_base": client.host,
        "tunnel": f"{client._tunnel[0]}:{client._tunnel[1]}" if client._tunnel else None,
        "api_key_recorded": False,
        "health": {
            "ok": health.get("ok"),
            "http_status": health.get("http_status"),
            "body": health.get("parsed") if isinstance(health.get("parsed"), dict) else health.get("raw_head"),
            "elapsed_ms": health.get("latency_ms"),
        },
        "models_api": {
            "ok": models_resp.get("ok"),
            "http_status": models_resp.get("http_status"),
            "count": len(model_ids),
            "model_ids": model_ids_sorted,
            "requested_presence": {m: (m in model_ids) for m in MODELS},
            "legacy_alias_presence": {m: (m in model_ids) for m in legacy_aliases},
            "missing_requested": [m for m in MODELS if m not in model_ids],
            "id_mapping_note": (
                "User-facing requested IDs nemohonk-flash/nano are not configured by "
                "Rosetta; exact API IDs nemochonk-flash/nano are used and labeled."
            ),
        },
        "captured_at": now_iso(),
    }


def base_parameters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "suite": args.suite,
        "protocols": args.protocols,
        "seeds": args.seeds,
        "agent_counts": args.agent_counts,
        "jobs": args.jobs,
        "stages": wl.STAGES,
        "lease_ms": args.lease_ms,
        "poll_sleep_ms": args.poll_sleep_ms,
        "max_tokens": args.max_tokens,
        "temperature": args.temperature,
        "reasoning_effort": args.reasoning_effort,
        "call_timeout_s": args.call_timeout_s,
        "max_model_attempts": args.max_model_attempts,
        "retry_backoff_s": args.retry_backoff_s,
        "max_retry_after_s": args.max_retry_after_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
        "trial_timeout_s": args.trial_timeout_s,
        "trial_max_calls": args.trial_max_calls,
        "trial_max_tokens": args.trial_max_tokens,
        "suite_budget_s": args.suite_budget_s,
        "crash_timeout_s": args.crash_timeout_s,
        "crash_agent": "agent-0",
        "model_configs": model_configs() if args.suite == "models" else None,
    }


def make_agent_stats(agent_id: str) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "claims": 0,
        "completions": 0,
        "empty_polls": 0,
        "model_calls": 0,
        "model_failures": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
        "stale_completions": 0,
        "protocol_errors": 0,
        "thread_errors": [],
    }


def trim_attempt(item: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: v
        for k, v in item.items()
        if k
        in {
            "attempt",
            "synthetic_fault",
            "ok",
            "http_status",
            "error_type",
            "error",
            "latency_ms",
            "queue_wait_ms",
            "interval_wait_ms",
            "concurrency_wait_ms",
            "finish_reason",
            "response_model",
            "usage",
            "retry_sleep_s",
        }
    }
    if "content" in item:
        out["content"] = str(item["content"])[:160]
    return out


def build_call_record(
    *,
    agent_id: str,
    job: str,
    stage: int,
    model: str,
    prompt: str,
    input_value: int | None,
    call_wall_ms: float,
    result: dict[str, Any],
    parsed: int | None,
    error: str | None,
) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "job": job,
        "stage": stage,
        "model": model,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "input_value": input_value,
        "call_wall_ms": round(call_wall_ms, 4),
        "logical_index": result.get("logical_index"),
        "ok": bool(result.get("ok")),
        "parsed_value": parsed,
        "parse_error": error,
        "retries": int(result.get("retries", 0)),
        "content_head": (str(result.get("content"))[:160] if result.get("content") is not None else None),
        "finish_reason": result.get("finish_reason"),
        "response_model": result.get("response_model"),
        "error": result.get("error"),
        "usage": result.get("usage", {}),
        "attempts": [trim_attempt(a) for a in result.get("attempts", [])],
    }


class InProcessTrial:
    def __init__(
        self,
        *,
        args: argparse.Namespace,
        client: mc.GatewayClient,
        seed: int,
        protocol_name: str,
        agent_count: int,
        jobs_count: int,
        stage_models: list[str],
        model_config_name: str,
        inject_521_calls: frozenset[int] = frozenset(),
        trial_id: str,
        trial_dir: Path,
    ) -> None:
        self.args = args
        self.client = client
        self.seed = seed
        self.protocol_name = protocol_name
        self.agent_count = agent_count
        self.jobs_count = jobs_count
        self.stage_models = stage_models
        self.model_config_name = model_config_name
        self.inject_521_calls = inject_521_calls
        self.trial_id = trial_id
        self.trial_dir = trial_dir
        self.db_path = trial_dir / "collab.db"
        self.jobs = wl.build_jobs(jobs_count, seed)
        self.job_by_id = {j["job_id"]: j for j in self.jobs}
        self.start_mono: float | None = None
        self.done_mono: float | None = None
        self.stop_mono: float | None = None
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.done_event = threading.Event()
        self.abort_event = threading.Event()
        self.cancel_event = threading.Event()
        self.start_event = threading.Event()
        self.threads_alive_after_join = 0
        self.join_wait_ms = 0.0
        self.in_flight_at_timeout = 0
        self.abort_reason: str | None = None
        self.call_records: list[dict[str, Any]] = []
        self.stage_events: list[dict[str, Any]] = []
        self.claim_events: list[dict[str, Any]] = []
        self.protocol_error_events: list[dict[str, Any]] = []
        self.agent_stats: dict[str, dict[str, Any]] = {}
        self.finished_jobs: set[str] = set()

    def abort(self, reason: str) -> None:
        with self.lock:
            if self.abort_reason is None:
                self.abort_reason = reason
        self.abort_event.set()
        self.stop_event.set()
        self.cancel_event.set()

    def agent_loop(self, agent_id: str, barrier: threading.Barrier) -> None:
        stats = make_agent_stats(agent_id)
        stats["in_flight_calls"] = 0
        with self.lock:
            self.agent_stats[agent_id] = stats
        proto = None
        try:
            proto = proto_mod.make_protocol(
                self.protocol_name,
                self.db_path,
                mailbox_src=self.args.mailbox_src,
                lease_ms=self.args.lease_ms,
                max_attempts=3,
                agent_id=agent_id,
                init_schema=False,
            )
        except Exception as exc:  # noqa: BLE001
            stats["thread_errors"].append(f"open: {type(exc).__name__}: {exc}")
        barrier.wait()
        self.start_event.wait(timeout=30.0)
        if proto is None:
            self.abort("agent_open_failed")
            return
        caller = self.caller
        try:
            while not self.stop_event.is_set():
                try:
                    item = proto.claim(agent_id)
                except Exception as exc:  # noqa: BLE001
                    stats["protocol_errors"] += 1
                    with self.lock:
                        self.protocol_error_events.append(
                            {"agent_id": agent_id, "phase": "claim", "error": f"{type(exc).__name__}: {exc}"}
                        )
                    self.stop_event.wait(self.args.poll_sleep_ms / 1000.0)
                    continue
                if item is None:
                    stats["empty_polls"] += 1
                    if self.done_event.is_set():
                        break
                    self.stop_event.wait(self.args.poll_sleep_ms / 1000.0)
                    continue
                stats["claims"] += 1
                with self.lock:
                    self.claim_events.append(
                        {
                            "agent_id": agent_id,
                            "job": item.job,
                            "stage": item.stage,
                            "attempt": item.attempt,
                            "fence": item.fence,
                            "at_ms": round((time.monotonic() - (self.start_mono or time.monotonic())) * 1000, 3),
                        }
                    )
                model = self.stage_models[item.stage]
                prompt = str(item.payload["prompt"])
                input_value = wl.input_from_prompt(prompt)
                call_started = time.monotonic()
                stats["in_flight_calls"] += 1
                try:
                    result = caller.generate(
                        model=model,
                        prompt=prompt,
                        seed=self.seed,
                        max_tokens=self.args.max_tokens,
                        temperature=self.args.temperature,
                        reasoning_effort=self.args.reasoning_effort,
                        timeout_s=self.args.call_timeout_s,
                    )
                except mc.BudgetExceeded as exc:
                    stats["in_flight_calls"] -= 1
                    self.abort(f"budget: {exc}")
                    break
                call_wall_ms = (time.monotonic() - call_started) * 1000.0
                stats["in_flight_calls"] -= 1
                parsed = wl.parse_int_answer(result.get("content")) if result.get("ok") else None
                stats["model_calls"] += 1
                usage = result.get("usage", {})
                for k in stats["tokens"]:
                    stats["tokens"][k] += int(usage.get(k, 0))
                error_reason = None
                if not result.get("ok"):
                    error_reason = f"model_call_failed: {result.get('error')}"
                elif parsed is None:
                    error_reason = (
                        f"invalid_integer content={str(result.get('content'))[:80]!r} "
                        f"finish_reason={result.get('finish_reason')}"
                    )
                if error_reason:
                    stats["model_failures"] += 1
                result_text = str(parsed) if parsed is not None else "ERROR"
                with self.lock:
                    self.call_records.append(
                        build_call_record(
                            agent_id=agent_id,
                            job=item.job,
                            stage=item.stage,
                            model=model,
                            prompt=prompt,
                            input_value=input_value,
                            call_wall_ms=call_wall_ms,
                            result=result,
                            parsed=parsed,
                            error=error_reason if parsed is None else None,
                        )
                    )
                if self.stop_event.is_set():
                    break
                next_payload = wl.next_payload(item.payload, result_text)
                try:
                    proto.complete(item, agent_id, result_text, next_payload)
                except proto_mod.StaleCompletion:
                    stats["stale_completions"] += 1
                    continue
                except proto_mod.ProtocolError as exc:
                    stats["protocol_errors"] += 1
                    with self.lock:
                        self.protocol_error_events.append(
                            {"agent_id": agent_id, "phase": "complete", "error": f"{type(exc).__name__}: {exc}"}
                        )
                    continue
                except Exception as exc:  # noqa: BLE001
                    stats["protocol_errors"] += 1
                    with self.lock:
                        self.protocol_error_events.append(
                            {"agent_id": agent_id, "phase": "complete", "error": f"{type(exc).__name__}: {exc}"}
                        )
                    continue
                stats["completions"] += 1
                at_ms = round((time.monotonic() - (self.start_mono or time.monotonic())) * 1000, 3)
                with self.lock:
                    self.stage_events.append(
                        {
                            "job": item.job,
                            "stage": item.stage,
                            "agent_id": agent_id,
                            "result": result_text,
                            "input_value": input_value,
                            "attempt": item.attempt,
                            "fence": item.fence,
                            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                            "at_ms": at_ms,
                        }
                    )
                    if item.stage == wl.STAGES - 1:
                        self.finished_jobs.add(item.job)
                        if len(self.finished_jobs) == self.jobs_count and not self.done_event.is_set():
                            self.done_mono = time.monotonic()
                            self.done_event.set()
        except Exception as exc:  # noqa: BLE001
            stats["thread_errors"].append(f"loop: {type(exc).__name__}: {exc}")
            self.abort(f"agent_thread_error: {exc}")
        finally:
            if proto is not None:
                try:
                    proto.close()
                except Exception:
                    pass
            with self.lock:
                self.agent_stats[agent_id] = stats

    def run(self) -> dict[str, Any]:
        started_at = now_iso()
        parent = proto_mod.make_protocol(
            self.protocol_name,
            self.db_path,
            mailbox_src=self.args.mailbox_src,
            lease_ms=self.args.lease_ms,
            max_attempts=3,
            agent_id="parent",
            init_schema=True,
        )
        try:
            for job in self.jobs:
                parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
            limiter = mc.FairRateLimiter(
                global_concurrency=self.args.global_concurrency,
                per_model_concurrency=self.args.per_model_concurrency,
                min_start_interval_s=self.args.min_start_interval_s,
                max_requests_per_minute=self.args.max_rpm,
                max_tokens_per_minute=self.args.max_tpm,
            )
            self.caller = mc.ModelCaller(
                client=self.client,
                limiter=limiter,
                max_attempts=self.args.max_model_attempts,
                retry_backoff_s=self.args.retry_backoff_s,
                max_total_calls=self.args.trial_max_calls,
                max_total_tokens=self.args.trial_max_tokens,
                total_budget_s=getattr(
                    self,
                    "total_budget_s",
                    min(self.args.trial_timeout_s + 60.0, max(10.0, self.args.suite_budget_s)),
                ),
                inject_521_calls=self.inject_521_calls,
                max_retry_after_s=getattr(self.args, "max_retry_after_s", 25.0),
                cancel_event=self.cancel_event,
            )
            barrier = threading.Barrier(self.agent_count + 1)
            threads = []
            for idx in range(self.agent_count):
                agent_id = f"agent-{idx}"
                thread = threading.Thread(
                    target=self.agent_loop,
                    args=(agent_id, barrier),
                    name=agent_id,
                    daemon=True,
                )
                threads.append(thread)
            for thread in threads:
                thread.start()
            try:
                barrier.wait(timeout=30.0)
            except threading.BrokenBarrierError:
                self.abort("barrier_broken")
            self.start_mono = time.monotonic()
            self.start_event.set()
            deadline = time.monotonic() + self.args.trial_timeout_s
            while (
                not self.done_event.is_set()
                and not self.abort_event.is_set()
                and time.monotonic() < deadline
            ):
                self.done_event.wait(timeout=0.05)
            timed_out = not self.done_event.is_set() and not self.abort_event.is_set()
            if timed_out:
                self.abort("trial_timeout")
            self.stop_mono = time.monotonic()
            with self.lock:
                self.in_flight_at_timeout = sum(
                    int(stats.get("in_flight_calls", 0)) for stats in self.agent_stats.values()
                )
            self.stop_event.set()
            self.cancel_event.set()
            join_started = time.monotonic()
            join_deadline = join_started + max(5.0, self.args.call_timeout_s + 10.0)
            for thread in threads:
                thread.join(timeout=max(0.1, join_deadline - time.monotonic()))
            self.join_wait_ms = round((time.monotonic() - join_started) * 1000.0, 3)
            self.threads_alive_after_join = sum(1 for thread in threads if thread.is_alive())
            status = "complete" if self.done_event.is_set() else (
                "timeout" if self.abort_reason == "trial_timeout" else (self.abort_reason or "aborted")
            )
            finals = parent.final_results()
            snapshot = parent.snapshot_stats()
            result = self._build_result(
                started_at=started_at,
                status=status,
                finals=finals,
                protocol_snapshot=snapshot,
                caller=self.caller,
            )
            return result
        finally:
            try:
                parent.close()
            except Exception:
                pass

    def _build_result(
        self,
        *,
        started_at: str,
        status: str,
        finals: dict[str, str],
        protocol_snapshot: dict[str, Any],
        caller: mc.ModelCaller,
    ) -> dict[str, Any]:
        start = self.start_mono if self.start_mono is not None else time.monotonic()
        end = self.done_mono if self.done_mono is not None else (self.stop_mono or time.monotonic())
        wall_ms = round((end - start) * 1000.0, 3)
        events_by_stage: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for event in self.stage_events:
            events_by_stage.setdefault((event["job"], event["stage"]), []).append(event)
        jobs_detail = []
        oracle_success = 0
        completed_jobs = 0
        dup_stage_events = 0
        task_walls: list[float] = []
        for job in self.jobs:
            jid = job["job_id"]
            evs = []
            for stage in range(wl.STAGES):
                entries = sorted(events_by_stage.get((jid, stage), []), key=lambda e: e["at_ms"])
                if len(entries) > 1:
                    dup_stage_events += len(entries) - 1
                if entries:
                    evs.append(entries[0])
            actual = finals.get(jid)
            oracle_ok = actual is not None and wl.parse_int_answer(actual) == int(job["expected_final"])
            if oracle_ok:
                oracle_success += 1
            if len(evs) == wl.STAGES:
                completed_jobs += 1
            dep_checks = []
            for idx, ev in enumerate(evs):
                if idx == 0:
                    dep_checks.append(
                        {
                            "stage": 0,
                            "input_value": ev.get("input_value"),
                            "previous_stage_result": None,
                            "consistent": str(ev.get("input_value")) == str(job["base"]),
                        }
                    )
                else:
                    prev = evs[idx - 1]
                    wanted = str(prev["result"])
                    actual_input = str(ev.get("input_value"))
                    dep_checks.append(
                        {
                            "stage": idx,
                            "input_value": ev.get("input_value"),
                            "previous_stage_result": prev["result"],
                            "consistent": actual_input == wanted,
                        }
                    )
            job_wall_ms = round(evs[-1]["at_ms"], 3) if evs else None
            if job_wall_ms is not None:
                task_walls.append(job_wall_ms)
            jobs_detail.append(
                {
                    "job_id": jid,
                    "base": job["base"],
                    "expected_final": job["expected_final"],
                    "actual_final": actual,
                    "oracle_ok": oracle_ok,
                    "completed": len(evs) == wl.STAGES,
                    "stage_results": [ev["result"] for ev in evs],
                    "stage_agents": [ev["agent_id"] for ev in evs],
                    "stage_attempts": [ev["attempt"] for ev in evs],
                    "dependency_checks": dep_checks,
                    "all_dependencies_consistent": all(c["consistent"] for c in dep_checks) and len(evs) == wl.STAGES,
                    "job_wall_ms": job_wall_ms,
                }
            )
        real_attempts = [
            a
            for call in self.call_records
            for a in call["attempts"]
            if not a.get("synthetic_fault")
        ]
        synth_attempts = [
            a for call in self.call_records for a in call["attempts"] if a.get("synthetic_fault")
        ]
        usage_total = {
            "prompt_tokens": sum(int(c["usage"].get("prompt_tokens", 0)) for c in self.call_records),
            "completion_tokens": sum(int(c["usage"].get("completion_tokens", 0)) for c in self.call_records),
            "reasoning_tokens": sum(int(c["usage"].get("reasoning_tokens", 0)) for c in self.call_records),
            "total_tokens": sum(int(c["usage"].get("total_tokens", 0)) for c in self.call_records),
        }
        by_model: dict[str, dict[str, Any]] = {}
        for call in self.call_records:
            m = by_model.setdefault(
                call["model"],
                {
                    "logical_calls": 0,
                    "ok_calls": 0,
                    "failed_calls": 0,
                    "retries": 0,
                    "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
                    "attempt_latency_ms": [],
                },
            )
            m["logical_calls"] += 1
            m["ok_calls"] += 1 if call["ok"] else 0
            m["failed_calls"] += 0 if call["ok"] else 1
            m["retries"] += int(call["retries"])
            for k in m["tokens"]:
                m["tokens"][k] += int(call["usage"].get(k, 0))
            for a in call["attempts"]:
                if not a.get("synthetic_fault") and a.get("latency_ms") is not None:
                    m["attempt_latency_ms"].append(float(a["latency_ms"]))
        for m in by_model.values():
            m["attempt_latency_stats"] = wl.ms_stats(m.pop("attempt_latency_ms"))
        agent_ids = [f"agent-{i}" for i in range(self.agent_count)]
        agents = [self.agent_stats.get(aid, make_agent_stats(aid)) for aid in agent_ids]
        completions = [a["completions"] for a in agents]
        claims = [a["claims"] for a in agents]
        tokens_per_success = (
            round(usage_total["total_tokens"] / oracle_success, 4) if oracle_success else None
        )
        http_status_counts: dict[str, int] = {}
        error_type_counts: dict[str, int] = {}
        for a in real_attempts:
            key = str(a.get("http_status"))
            http_status_counts[key] = http_status_counts.get(key, 0) + 1
            if a.get("error_type"):
                error_type_counts[str(a["error_type"])] = error_type_counts.get(str(a["error_type"]), 0) + 1
        metrics = {
            "jobs": self.jobs_count,
            "completed_jobs": completed_jobs,
            "completion_rate": round(completed_jobs / self.jobs_count, 6),
            "oracle_success": oracle_success,
            "oracle_success_rate": round(oracle_success / self.jobs_count, 6),
            "tokens_per_oracle_success": tokens_per_success,
            "wall_ms": wall_ms,
            "join_wait_ms": self.join_wait_ms,
            "threads_alive_after_join": self.threads_alive_after_join,
            "in_flight_calls_at_timeout": self.in_flight_at_timeout,
            "task_wall_ms_stats": wl.ms_stats(task_walls),
            "logical_calls": len(self.call_records),
            "real_attempts": len(real_attempts),
            "synthetic_521_attempts": len(synth_attempts),
            "retries": sum(int(c["retries"]) for c in self.call_records),
            "timeouts": caller.timeouts,
            "observed_http_521": caller.observed_http_521,
            "http_status_counts": http_status_counts,
            "error_type_counts": error_type_counts,
            "model_failures": sum(int(a["model_failures"]) for a in agents),
            "tokens_total": usage_total,
            "attempt_latency_ms_stats": wl.ms_stats(
                [float(a["latency_ms"]) for a in real_attempts if a.get("latency_ms") is not None]
            ),
            "call_wall_ms_stats": wl.ms_stats([float(c["call_wall_ms"]) for c in self.call_records]),
            "queue_wait_ms_stats": wl.ms_stats(
                [float(a["queue_wait_ms"]) for a in real_attempts if a.get("queue_wait_ms") is not None]
            ),
            "interval_wait_ms_stats": wl.ms_stats(
                [float(a["interval_wait_ms"]) for a in real_attempts if a.get("interval_wait_ms") is not None]
            ),
            "concurrency_wait_ms_stats": wl.ms_stats(
                [float(a["concurrency_wait_ms"]) for a in real_attempts if a.get("concurrency_wait_ms") is not None]
            ),
            "fairness": {
                "completions_per_agent": {a["agent_id"]: a["completions"] for a in agents},
                "claims_per_agent": {a["agent_id"]: a["claims"] for a in agents},
                "completion_gini": wl.gini([float(x) for x in completions]),
                "claim_gini": wl.gini([float(x) for x in claims]),
                "zero_completion_agents": [a["agent_id"] for a in agents if a["completions"] == 0],
                "zero_claim_agents": [a["agent_id"] for a in agents if a["claims"] == 0],
                "max_completions": max(completions) if completions else 0,
                "min_completions": min(completions) if completions else 0,
            },
            "duplicate_stage_completions": dup_stage_events,
            "stale_completions": sum(int(a["stale_completions"]) for a in agents),
            "protocol_errors": sum(int(a["protocol_errors"]) for a in agents),
            "redelivered_claims": sum(1 for c in self.claim_events if int(c["attempt"]) > 1),
            "max_claim_attempt": max([int(c["attempt"]) for c in self.claim_events], default=0),
            "by_model": by_model,
            "cost_usd": None,
            "cost_per_oracle_success_usd": None,
            "cost_status": "unavailable",
            "cost_note": "Rosetta /v1/models exposes no pricing fields; tokens are the cost proxy.",
        }
        return {
            "trial_id": self.trial_id,
            "started_at": started_at,
            "finished_at": now_iso(),
            "seed": self.seed,
            "protocol": self.protocol_name,
            "agent_count": self.agent_count,
            "jobs": self.jobs_count,
            "stage_models": self.stage_models,
            "model_config_name": self.model_config_name,
            "status": status,
            "abort_reason": self.abort_reason,
            "metrics": metrics,
            "protocol_snapshot": protocol_snapshot,
            "jobs_detail": jobs_detail,
            "agents": agents,
            "call_records": self.call_records,
            "stage_events": self.stage_events,
            "claim_events": self.claim_events,
            "protocol_error_events": self.protocol_error_events,
        }


# -- subprocess worker (crash suite) ----------------------------------------


@contextlib.contextmanager
def _file_slot(slot_dir: str, slot_count: int):
    """Cross-process concurrency cap using flock slot files.

    A crashed worker releases its flock automatically when its process exits,
    so the crash suite exercises real multi-process model concurrency limits
    without a daemon or a stale slot file.
    """
    if not slot_dir or slot_count < 1:
        yield 0.0
        return
    directory = Path(slot_dir)
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    fd = -1
    while True:
        for index in range(slot_count):
            candidate = directory / f"slot-{index}.lock"
            try:
                candidate_fd = os.open(candidate, os.O_CREAT | os.O_RDWR, 0o600)
            except OSError:
                continue
            try:
                fcntl.flock(candidate_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(candidate_fd)
                continue
            fd = candidate_fd
            break
        if fd >= 0:
            break
        time.sleep(0.02)
    try:
        yield round((time.monotonic() - started) * 1000.0, 3)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def run_worker(args: argparse.Namespace) -> int:
    stop_flag = {"stop": False}

    def _handle(signum: int, frame: Any) -> None:  # noqa: ARG001
        stop_flag["stop"] = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    metrics: dict[str, Any] = {
        "agent_id": args.agent_id,
        "claims": 0,
        "completions": 0,
        "empty_polls": 0,
        "model_calls": 0,
        "model_failures": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
        "stale_completions": 0,
        "protocol_errors": 0,
        "stage_events": [],
        "call_records": [],
        "slot_wait_ms_total": 0.0,
        "started_at": now_iso(),
    }
    metrics_path = Path(args.metrics_out)

    def persist() -> None:
        try:
            atomic_write_json(metrics_path, metrics)
        except Exception:
            pass

    key = os.environ.get(args.api_key_env, "").strip()
    if not key:
        metrics["fatal"] = f"missing key env {args.api_key_env}"
        persist()
        return 2
    deadline = time.monotonic() + args.max_child_seconds
    client = mc.GatewayClient(
        api_base=args.api_base, tunnel=args.tunnel, api_key=key, default_timeout_s=args.call_timeout_s
    )
    limiter = mc.FairRateLimiter(
        global_concurrency=1,
        per_model_concurrency=1,
        min_start_interval_s=0.0,
        max_requests_per_minute=0,
        max_tokens_per_minute=0,
    )
    caller = mc.ModelCaller(
        client=client,
        limiter=limiter,
        max_attempts=args.max_model_attempts,
        retry_backoff_s=args.retry_backoff_s,
        max_total_calls=200,
        max_total_tokens=200_000,
        total_budget_s=args.max_child_seconds,
        max_retry_after_s=getattr(args, "max_retry_after_s", 25.0),
    )
    proto = proto_mod.make_protocol(
        args.protocol,
        args.db,
        mailbox_src=args.mailbox_src,
        lease_ms=args.lease_ms,
        max_attempts=args.max_attempts,
        agent_id=args.agent_id,
        init_schema=False,
    )
    try:
        while not stop_flag["stop"] and time.monotonic() < deadline:
            try:
                item = proto.claim(args.agent_id)
            except Exception as exc:  # noqa: BLE001
                metrics["protocol_errors"] += 1
                metrics.setdefault("protocol_errors_detail", []).append(f"{type(exc).__name__}: {exc}")
                time.sleep(0.05)
                continue
            if item is None:
                metrics["empty_polls"] += 1
                time.sleep(0.02)
                continue
            metrics["claims"] += 1
            metrics["last_claim"] = {"job": item.job, "stage": item.stage, "attempt": item.attempt, "fence": item.fence}
            persist()
            should_crash = bool(args.crash_first_claim and metrics["claims"] == 1)
            if should_crash and args.crash_point == "before_model":
                atomic_write_json(
                    Path(args.crash_marker),
                    {
                        "agent_id": args.agent_id,
                        "crash_point": "before_model",
                        "job": item.job,
                        "stage": item.stage,
                        "attempt": item.attempt,
                        "fence": item.fence,
                        "at": now_iso(),
                        "model_calls_before_crash": metrics["model_calls"],
                        "tokens_before_crash": dict(metrics["tokens"]),
                    },
                )
                os.kill(os.getpid(), signal.SIGKILL)
                return 137
            prompt = str(item.payload["prompt"])
            input_value = wl.input_from_prompt(prompt)
            call_started = time.monotonic()
            try:
                with _file_slot(args.slot_dir, args.slot_count) as slot_wait_ms:
                    metrics["slot_wait_ms_total"] = round(
                        float(metrics.get("slot_wait_ms_total", 0.0)) + slot_wait_ms, 3
                    )
                    result = caller.generate(
                        model=args.model,
                        prompt=prompt,
                        seed=args.seed,
                        max_tokens=args.max_tokens,
                        temperature=args.temperature,
                        reasoning_effort=args.reasoning_effort,
                        timeout_s=args.call_timeout_s,
                    )
            except mc.BudgetExceeded as exc:
                metrics["abort_reason"] = str(exc)
                break
            call_wall_ms = (time.monotonic() - call_started) * 1000.0
            metrics["model_calls"] += 1
            usage = result.get("usage", {})
            for k in metrics["tokens"]:
                metrics["tokens"][k] += int(usage.get(k, 0))
            parsed = wl.parse_int_answer(result.get("content")) if result.get("ok") else None
            error_reason = None
            if not result.get("ok"):
                error_reason = f"model_call_failed: {result.get('error')}"
            elif parsed is None:
                error_reason = (
                    f"invalid_integer content={str(result.get('content'))[:80]!r} "
                    f"finish_reason={result.get('finish_reason')}"
                )
            if error_reason:
                metrics["model_failures"] += 1
            result_text = str(parsed) if parsed is not None else "ERROR"
            metrics["call_records"].append(
                build_call_record(
                    agent_id=args.agent_id,
                    job=item.job,
                    stage=item.stage,
                    model=args.model,
                    prompt=prompt,
                    input_value=input_value,
                    call_wall_ms=call_wall_ms,
                    result=result,
                    parsed=parsed,
                    error=error_reason if parsed is None else None,
                )
            )
            metrics["stage_events"].append(
                {
                    "job": item.job,
                    "stage": item.stage,
                    "agent_id": args.agent_id,
                    "result": result_text,
                    "input_value": input_value,
                    "attempt": item.attempt,
                    "fence": item.fence,
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    "at": now_iso(),
                    "acked": False,
                }
            )
            persist()
            if should_crash and args.crash_point == "after_model":
                atomic_write_json(
                    Path(args.crash_marker),
                    {
                        "agent_id": args.agent_id,
                        "crash_point": "after_model",
                        "job": item.job,
                        "stage": item.stage,
                        "attempt": item.attempt,
                        "fence": item.fence,
                        "at": now_iso(),
                        "model_calls_before_crash": metrics["model_calls"],
                        "tokens_before_crash": dict(metrics["tokens"]),
                        "result_computed_but_not_acked": result_text,
                    },
                )
                os.kill(os.getpid(), signal.SIGKILL)
                return 137
            next_payload = wl.next_payload(item.payload, result_text)
            try:
                proto.complete(item, args.agent_id, result_text, next_payload)
            except proto_mod.StaleCompletion:
                metrics["stale_completions"] += 1
                persist()
                continue
            except Exception as exc:  # noqa: BLE001
                metrics["protocol_errors"] += 1
                metrics.setdefault("protocol_errors_detail", []).append(f"complete: {type(exc).__name__}: {exc}")
                persist()
                continue
            metrics["completions"] += 1
            metrics["stage_events"][-1]["acked"] = True
            persist()
    finally:
        try:
            proto.close()
        except Exception:
            pass
        metrics["finished_at"] = now_iso()
        persist()
    return 0


def _child_env(key: str) -> dict[str, str]:
    env = os.environ.copy()
    env["COLLAB_CHILD_KEY"] = key
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _spawn_worker(
    *,
    args: argparse.Namespace,
    trial_dir: Path,
    db_path: Path,
    protocol: str,
    agent_id: str,
    model: str,
    seed: int,
    key: str,
    crash_point: str | None = None,
) -> tuple[subprocess.Popen, Path, Path, Path]:
    metrics_path = trial_dir / f"{agent_id}.metrics.json"
    marker_path = trial_dir / f"{agent_id}.crash.json"
    log_path = trial_dir / f"{agent_id}.child.log"
    cmd = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "worker",
        "--db", str(db_path),
        "--protocol", protocol,
        "--mailbox-src", str(Path(args.mailbox_src).resolve()),
        "--lease-ms", str(args.lease_ms),
        "--max-attempts", "3",
        "--agent-id", agent_id,
        "--model", model,
        "--seed", str(seed),
        "--api-base", args.api_base,
        "--tunnel", args.tunnel,
        "--api-key-env", "COLLAB_CHILD_KEY",
        "--max-tokens", str(args.max_tokens),
        "--temperature", str(args.temperature),
        "--reasoning-effort", args.reasoning_effort,
        "--call-timeout-s", str(args.call_timeout_s),
        "--max-model-attempts", str(args.max_model_attempts),
        "--retry-backoff-s", str(args.retry_backoff_s),
        "--max-retry-after-s", str(args.max_retry_after_s),
        "--metrics-out", str(metrics_path),
        "--max-child-seconds", str(args.crash_timeout_s + args.call_timeout_s),
        "--slot-dir", str(trial_dir / "slots"),
        "--slot-count", str(args.crash_model_concurrency),
    ]
    if crash_point is not None:
        cmd.extend(["--crash-first-claim", "--crash-point", crash_point, "--crash-marker", str(marker_path)])
    handle = log_path.open("wb")
    proc = subprocess.Popen(cmd, stdout=handle, stderr=subprocess.STDOUT, env=_child_env(key), cwd=str(trial_dir))
    proc._collab_log_handle = handle  # type: ignore[attr-defined]
    return proc, metrics_path, marker_path, log_path


def _terminate_children(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
    deadline = time.monotonic() + 5.0
    for proc in procs:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        handle = getattr(proc, "_collab_log_handle", None)
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


def run_crash_trial(
    *,
    args: argparse.Namespace,
    key: str,
    seed: int,
    seed_index: int,
    protocol_name: str,
    trial_id: str,
    trial_dir: Path,
    condition_index: int,
) -> dict[str, Any]:
    started_at = now_iso()
    jobs = wl.build_jobs(args.jobs, seed)
    job_by_id = {j["job_id"]: j for j in jobs}
    model = "inkling-2-small"
    crash_point = "before_model" if seed_index % 2 == 0 else "after_model"
    parent = proto_mod.make_protocol(
        protocol_name,
        trial_dir / "collab.db",
        mailbox_src=args.mailbox_src,
        lease_ms=args.lease_ms,
        max_attempts=3,
        agent_id="parent",
        init_schema=True,
    )
    procs: list[subprocess.Popen] = []
    crash_marker_data: dict[str, Any] | None = None
    crash_observed = False
    child_metrics: list[dict[str, Any]] = []
    try:
        for job in jobs:
            parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
        marker_path = trial_dir / "agent-0.crash.json"
        crash_started = time.monotonic()
        crash_proc, metrics0, marker0, log0 = _spawn_worker(
            args=args,
            trial_dir=trial_dir,
            db_path=trial_dir / "collab.db",
            protocol=protocol_name,
            agent_id="agent-0",
            model=model,
            seed=seed,
            key=key,
            crash_point=crash_point,
        )
        procs.append(crash_proc)
        marker_deadline = time.monotonic() + min(60.0, args.call_timeout_s * args.max_model_attempts + 15.0)
        while time.monotonic() < marker_deadline:
            if marker0.exists():
                try:
                    crash_marker_data = json.loads(marker0.read_text(encoding="utf-8"))
                    crash_observed = True
                except Exception:
                    pass
                break
            if crash_proc.poll() is not None:
                # Process exited before writing marker.
                if marker0.exists():
                    try:
                        crash_marker_data = json.loads(marker0.read_text(encoding="utf-8"))
                        crash_observed = True
                    except Exception:
                        pass
                break
            time.sleep(0.02)
        if crash_marker_data is not None:
            try:
                crash_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                crash_proc.kill()
                crash_proc.wait(timeout=2.0)
        else:
            # Crash agent did not produce the marker; stop it and treat as failure.
            try:
                crash_proc.kill()
                crash_proc.wait(timeout=2.0)
            except Exception:
                pass
        crash_elapsed_ms = round((time.monotonic() - crash_started) * 1000.0, 3)
        recovery_started = time.monotonic()
        for idx in range(1, args.agent_count):
            proc, _m, _mk, _l = _spawn_worker(
                args=args,
                trial_dir=trial_dir,
                db_path=trial_dir / "collab.db",
                protocol=protocol_name,
                agent_id=f"agent-{idx}",
                model=model,
                seed=seed,
                key=key,
            )
            procs.append(proc)
        deadline = time.monotonic() + args.crash_timeout_s
        finals: dict[str, str] = {}
        while time.monotonic() < deadline:
            finals = parent.final_results()
            if len(finals) >= len(jobs):
                break
            time.sleep(0.05)
        done_monotonic = time.monotonic()
        _terminate_children(procs)
        finals = parent.final_results()
        completed = len(finals) >= len(jobs)
        snapshot = parent.snapshot_stats()
        stage_events: list[dict[str, Any]] = []
        call_records: list[dict[str, Any]] = []
        agent_summaries: list[dict[str, Any]] = []
        for idx in range(args.agent_count):
            mp = trial_dir / f"agent-{idx}.metrics.json"
            if mp.exists():
                try:
                    data = json.loads(mp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                child_metrics.append(data)
                agent_summaries.append(
                    {
                        "agent_id": data.get("agent_id"),
                        "claims": data.get("claims", 0),
                        "completions": data.get("completions", 0),
                        "model_calls": data.get("model_calls", 0),
                        "model_failures": data.get("model_failures", 0),
                        "tokens": data.get("tokens", {}),
                        "stale_completions": data.get("stale_completions", 0),
                        "protocol_errors": data.get("protocol_errors", 0),
                    }
                )
                stage_events.extend(data.get("stage_events", []))
                call_records.extend(data.get("call_records", []))
        # Merge acked stage events per (job, stage); unacked entries written
        # just before an injected crash are not completed stages.
        acked_events = [ev for ev in stage_events if ev.get("acked")]
        merged: dict[tuple[str, int], dict[str, Any]] = {}
        for ev in acked_events:
            key_t = (str(ev.get("job")), int(ev.get("stage", -1)))
            if key_t not in merged:
                merged[key_t] = ev
        jobs_detail = []
        oracle_success = 0
        completed_jobs = 0
        for job in jobs:
            jid = job["job_id"]
            evs = [merged[(jid, s)] for s in range(wl.STAGES) if (jid, s) in merged]
            actual = finals.get(jid)
            ok = actual is not None and wl.parse_int_answer(actual) == int(job["expected_final"])
            oracle_success += 1 if ok else 0
            if len(evs) == wl.STAGES:
                completed_jobs += 1
            dep_checks = []
            for idx, ev in enumerate(evs):
                if idx == 0:
                    dep_checks.append(
                        {
                            "stage": 0,
                            "input_value": ev.get("input_value"),
                            "previous_stage_result": None,
                            "consistent": str(ev.get("input_value")) == str(job["base"]),
                        }
                    )
                else:
                    prev_ev = evs[idx - 1]
                    dep_checks.append(
                        {
                            "stage": idx,
                            "input_value": ev.get("input_value"),
                            "previous_stage_result": prev_ev.get("result"),
                            "consistent": str(ev.get("input_value")) == str(prev_ev.get("result")),
                        }
                    )
            jobs_detail.append(
                {
                    "job_id": jid,
                    "base": job["base"],
                    "expected_final": job["expected_final"],
                    "actual_final": actual,
                    "oracle_ok": ok,
                    "completed": len(evs) == wl.STAGES,
                    "stage_results": [e.get("result") for e in evs],
                    "stage_attempts": [e.get("attempt") for e in evs],
                    "dependency_checks": dep_checks,
                    "all_dependencies_consistent": len(evs) == wl.STAGES and all(c["consistent"] for c in dep_checks),
                }
            )
        usage_total = {
            "prompt_tokens": sum(int(c["usage"].get("prompt_tokens", 0)) for c in call_records),
            "completion_tokens": sum(int(c["usage"].get("completion_tokens", 0)) for c in call_records),
            "reasoning_tokens": sum(int(c["usage"].get("reasoning_tokens", 0)) for c in call_records),
            "total_tokens": sum(int(c["usage"].get("total_tokens", 0)) for c in call_records),
        }
        real_attempts = [
            a for c in call_records for a in c.get("attempts", []) if not a.get("synthetic_fault")
        ]
        crash_status_counts: dict[str, int] = {}
        crash_error_counts: dict[str, int] = {}
        for attempt_item in real_attempts:
            skey = str(attempt_item.get("http_status"))
            crash_status_counts[skey] = crash_status_counts.get(skey, 0) + 1
            if attempt_item.get("error_type"):
                ekey = str(attempt_item["error_type"])
                crash_error_counts[ekey] = crash_error_counts.get(ekey, 0) + 1
        metrics = {
            "jobs": len(jobs),
            "completed_jobs": completed_jobs,
            "completion_rate": round(completed_jobs / len(jobs), 6),
            "oracle_success": oracle_success,
            "oracle_success_rate": round(oracle_success / len(jobs), 6),
            "tokens_per_oracle_success": round(usage_total["total_tokens"] / oracle_success, 4) if oracle_success else None,
            "crash_point": crash_point,
            "crash_observed": crash_observed,
            "crash_elapsed_ms": crash_elapsed_ms,
            "recovery_wall_ms": round((done_monotonic - recovery_started) * 1000.0, 3),
            "wall_ms_from_recovery_spawn_to_finals": round((done_monotonic - recovery_started) * 1000.0, 3),
            "logical_calls": len(call_records),
            "real_attempts": len(real_attempts),
            "retries": sum(int(c.get("retries", 0)) for c in call_records),
            "timeouts": 0,
            "observed_http_521": sum(
                1 for a in real_attempts if a.get("http_status") == 521 and not a.get("synthetic_fault")
            ),
            "model_failures": sum(int(a.get("model_failures", 0)) for a in agent_summaries),
            "tokens_total": usage_total,
            "http_status_counts": crash_status_counts,
            "error_type_counts": crash_error_counts,
            "attempt_latency_ms_stats": wl.ms_stats(
                [float(a["latency_ms"]) for a in real_attempts if a.get("latency_ms") is not None]
            ),
            "duplicate_stage_completions": max(0, len(acked_events) - len(merged)),
            "pre_crash_unacked_stage_records": max(0, len(stage_events) - len(acked_events)),
            "wasted_model_calls_before_crash": (crash_marker_data or {}).get("model_calls_before_crash"),
            "stale_completions": sum(int(a.get("stale_completions", 0)) for a in agent_summaries),
            "protocol_errors": sum(int(a.get("protocol_errors", 0)) for a in agent_summaries),
            "fairness": {
                "completions_per_agent": {a["agent_id"]: a["completions"] for a in agent_summaries},
                "claims_per_agent": {a["agent_id"]: a["claims"] for a in agent_summaries},
                "completion_gini": wl.gini([float(a["completions"]) for a in agent_summaries]),
                "claim_gini": wl.gini([float(a["claims"]) for a in agent_summaries]),
                "zero_completion_agents": [a["agent_id"] for a in agent_summaries if not a["completions"]],
            },
            "cost_usd": None,
            "cost_per_oracle_success_usd": None,
            "cost_status": "unavailable",
            "cost_note": "Rosetta /v1/models exposes no pricing fields; tokens are the cost proxy.",
        }
        return {
            "trial_id": trial_id,
            "condition_order": condition_index,
            "started_at": started_at,
            "finished_at": now_iso(),
            "seed": seed,
            "protocol": protocol_name,
            "agent_count": args.agent_count,
            "jobs": len(jobs),
            "stage_models": [model, model, model],
            "status": "complete" if completed else "timeout",
            "crash_marker": crash_marker_data,
            "metrics": metrics,
            "protocol_snapshot": snapshot,
            "jobs_detail": jobs_detail,
            "agent_summaries": agent_summaries,
            "call_records": call_records,
            "stage_events": stage_events,
        }
    finally:
        _terminate_children(procs)
        try:
            parent.close()
        except Exception:
            pass


def run_stale_trial(
    *,
    args: argparse.Namespace,
    protocol_name: str,
    seed: int,
    trial_id: str,
    trial_dir: Path,
    condition_index: int,
) -> dict[str, Any]:
    started_at = now_iso()
    jobs = wl.build_jobs(1, seed)
    job = jobs[0]
    lease_ms = args.stale_lease_ms
    parent = proto_mod.make_protocol(
        protocol_name,
        trial_dir / "collab.db",
        mailbox_src=args.mailbox_src,
        lease_ms=lease_ms,
        max_attempts=3,
        agent_id="parent",
        init_schema=True,
    )
    client_a = client_b = client_c = None
    try:
        parent.enqueue_initial(job["job_id"], wl.initial_payload(job))
        client_a = proto_mod.make_protocol(
            protocol_name, trial_dir / "collab.db", mailbox_src=args.mailbox_src,
            lease_ms=lease_ms, max_attempts=3, agent_id="A", init_schema=False,
        )
        client_b = proto_mod.make_protocol(
            protocol_name, trial_dir / "collab.db", mailbox_src=args.mailbox_src,
            lease_ms=lease_ms, max_attempts=3, agent_id="B", init_schema=False,
        )
        client_c = proto_mod.make_protocol(
            protocol_name, trial_dir / "collab.db", mailbox_src=args.mailbox_src,
            lease_ms=lease_ms, max_attempts=3, agent_id="C", init_schema=False,
        )
        expected0 = job["expected_stages"][0]
        stale_result = str(int(expected0) + 1)
        item_a = client_a.claim("A")
        next_payload_correct = wl.next_payload(item_a.payload, expected0)
        next_payload_stale = wl.next_payload(item_a.payload, stale_result)
        time.sleep(lease_ms / 1000.0 + 0.15)
        item_b = client_b.claim("B")
        takeover = item_b is not None
        stale_rejected = None
        stale_error = None
        second_complete_ok = False
        naive_accepted = None
        premature_item = None
        stale_side_effect_prevented = None
        if item_b is not None:
            try:
                client_a.complete(item_a, "A", stale_result, next_payload_stale)
                stale_rejected = False
                stale_error = "old completion accepted"
            except proto_mod.StaleCompletion as exc:
                stale_rejected = True
                stale_error = f"StaleCompletion: {exc}"
            except Exception as exc:  # noqa: BLE001
                stale_rejected = False
                stale_error = f"{type(exc).__name__}: {exc}"
            # Before the new owner completes, the next stage must not have
            # become visible from the rejected stale completion.
            premature_item = client_c.claim("C")
            stale_side_effect_prevented = premature_item is None
            try:
                client_b.complete(item_b, "B", expected0, next_payload_correct)
                second_complete_ok = True
            except Exception as exc:  # noqa: BLE001
                second_complete_ok = False
                stale_error = (stale_error or "") + f"; B complete: {type(exc).__name__}: {exc}"
            next_item = premature_item if premature_item is not None else client_c.claim("C")
        else:
            try:
                client_a.complete(item_a, "A", stale_result, next_payload_stale)
                naive_accepted = True
            except Exception as exc:  # noqa: BLE001
                naive_accepted = False
                stale_error = f"{type(exc).__name__}: {exc}"
            next_item = client_c.claim("C")
        next_input = wl.input_from_prompt(str(next_item.payload.get("prompt", ""))) if next_item is not None else None
        return {
            "trial_id": trial_id,
            "condition_order": condition_index,
            "started_at": started_at,
            "finished_at": now_iso(),
            "seed": seed,
            "protocol": protocol_name,
            "lease_ms": lease_ms,
            "status": "complete",
            "stale_result_used": stale_result,
            "expected_result": expected0,
            "first_claim": {"job": item_a.job, "stage": item_a.stage, "attempt": item_a.attempt, "fence": item_a.fence},
            "takeover_observed": takeover,
            "second_claim": (
                {"job": item_b.job, "stage": item_b.stage, "attempt": item_b.attempt, "fence": item_b.fence}
                if item_b is not None
                else None
            ),
            "stale_completion_rejected": stale_rejected,
            "stale_side_effect_prevented": stale_side_effect_prevented,
            "premature_next_stage_claimed": premature_item is not None,
            "second_complete_ok": second_complete_ok,
            "naive_accepted_stale_completion": naive_accepted,
            "next_stage_claimed": next_item is not None,
            "next_stage_input": next_input,
            "next_stage_input_correct": (next_item is not None and next_item.stage == 1 and next_input == int(expected0)),
            "error": stale_error,
        }
    finally:
        for client in (client_a, client_b, client_c):
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        try:
            parent.close()
        except Exception:
            pass


# -- suite orchestration and aggregation ------------------------------------


def _aggregate_group(trials: list[dict[str, Any]]) -> dict[str, Any]:
    if not trials:
        return {"trials": 0}
    metrics = [t["metrics"] for t in trials]
    jobs = sum(int(m["jobs"]) for m in metrics)
    success = sum(int(m["oracle_success"]) for m in metrics)
    completed = sum(int(m["completed_jobs"]) for m in metrics)
    tokens = sum(int(m["tokens_total"]["total_tokens"]) for m in metrics)
    status_counts: dict[str, int] = {}
    error_counts: dict[str, int] = {}
    for trial in trials:
        for call in trial.get("call_records", []):
            for attempt in call.get("attempts", []):
                if attempt.get("synthetic_fault"):
                    key = "synthetic_521"
                else:
                    key = str(attempt.get("http_status")) if attempt.get("http_status") is not None else "network_error"
                    if attempt.get("error_type"):
                        ekey = str(attempt["error_type"])
                        error_counts[ekey] = error_counts.get(ekey, 0) + 1
                status_counts[key] = status_counts.get(key, 0) + 1
    return {
        "trials": len(trials),
        "jobs_total": jobs,
        "completed_jobs_total": completed,
        "oracle_success_total": success,
        "oracle_success_rate_pooled": round(success / jobs, 6) if jobs else None,
        "completion_rate_pooled": round(completed / jobs, 6) if jobs else None,
        "tokens_total": tokens,
        "tokens_per_oracle_success_pooled": round(tokens / success, 4) if success else None,
        "logical_calls": sum(int(m["logical_calls"]) for m in metrics),
        "real_attempts": sum(int(m["real_attempts"]) for m in metrics),
        "http_status_counts": dict(sorted(status_counts.items())),
        "error_type_counts": dict(sorted(error_counts.items())),
        "http_429_attempts": int(status_counts.get("429", 0)),
        "truncated_response_attempts": int(error_counts.get("TruncatedResponse", 0)),
        "empty_content_attempts": int(error_counts.get("EmptyContent", 0)),
        "retries": sum(int(m["retries"]) for m in metrics),
        "timeouts": sum(int(m.get("timeouts", 0)) for m in metrics),
        "observed_http_521": sum(int(m["observed_http_521"]) for m in metrics),
        "synthetic_521_attempts": sum(int(m.get("synthetic_521_attempts", 0)) for m in metrics),
        "model_failures": sum(int(m["model_failures"]) for m in metrics),
        "stale_completions": sum(int(m["stale_completions"]) for m in metrics),
        "protocol_errors": sum(int(m["protocol_errors"]) for m in metrics),
        "duplicate_stage_completions": sum(int(m["duplicate_stage_completions"]) for m in metrics),
        "redelivered_claims": sum(int(m.get("redelivered_claims", 0)) for m in metrics),
        "crash_observed_trials": sum(1 for m in metrics if m.get("crash_observed")),
        "wall_ms_stats": wl.ms_stats([float(m["wall_ms"]) for m in metrics if m.get("wall_ms") is not None]),
        "recovery_wall_ms_stats": wl.ms_stats(
            [float(m["recovery_wall_ms"]) for m in metrics if m.get("recovery_wall_ms") is not None]
        ),
        "attempt_latency_ms_stats": wl.ms_stats(_collect_attempt_latencies(trials)),
        "queue_wait_ms_stats": wl.ms_stats(_collect_queue_waits(trials)),
        "completion_gini_mean": round(
            sum(float(m["fairness"]["completion_gini"]) for m in metrics) / len(metrics), 6
        ),
        "zero_completion_agent_total": sum(
            len(m["fairness"].get("zero_completion_agents", [])) for m in metrics
        ),
        "cost_usd": None,
        "cost_status": "unavailable",
    }


def _collect_attempt_latencies(trials: list[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for trial in trials:
        for call in trial.get("call_records", []):
            for attempt in call.get("attempts", []):
                if not attempt.get("synthetic_fault") and attempt.get("latency_ms") is not None:
                    values.append(float(attempt["latency_ms"]))
    return values


def _collect_queue_waits(trials: list[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for trial in trials:
        for call in trial.get("call_records", []):
            for attempt in call.get("attempts", []):
                if not attempt.get("synthetic_fault") and attempt.get("queue_wait_ms") is not None:
                    values.append(float(attempt["queue_wait_ms"]))
    return values


def aggregate_suite(args: argparse.Namespace, trials: list[dict[str, Any]]) -> dict[str, Any]:
    if args.suite == "stale":
        return {
            "trials_total": len(trials),
            "groups": {},
            "stale_summary": {
                "takeover_trials": sum(1 for t in trials if t.get("takeover_observed")),
                "stale_rejected_trials": sum(1 for t in trials if t.get("stale_completion_rejected") is True),
                "second_complete_ok_trials": sum(1 for t in trials if t.get("second_complete_ok")),
                "stale_side_effect_prevented_trials": sum(1 for t in trials if t.get("stale_side_effect_prevented") is True),
                "next_stage_input_correct_trials": sum(1 for t in trials if t.get("next_stage_input_correct") is True),
                "naive_accepted_stale_trials": sum(1 for t in trials if t.get("naive_accepted_stale_completion") is True),
            },
        }
    groups: dict[str, list[dict[str, Any]]] = {}

    def add(label: str, trial: dict[str, Any]) -> None:
        groups.setdefault(label, []).append(trial)

    for trial in trials:
        if args.suite == "core":
            add(f"protocol={trial['protocol']}|agents={trial['agent_count']}", trial)
            add(f"protocol={trial['protocol']}", trial)
            add(f"agents={trial['agent_count']}", trial)
        elif args.suite == "models":
            add(f"config={trial['model_config_name']}", trial)
        elif args.suite == "fault521":
            add(f"protocol={trial['protocol']}", trial)
        elif args.suite == "crash":
            add(f"protocol={trial['protocol']}", trial)
            add(f"protocol={trial['protocol']}|crash={trial['metrics'].get('crash_point')}", trial)
        elif args.suite == "stale":
            add(f"protocol={trial['protocol']}", trial)
    out = {"trials_total": len(trials), "groups": {}}
    for label in sorted(groups):
        out["groups"][label] = _aggregate_group(groups[label])
    if args.suite == "stale":
        out["stale_summary"] = {
            "takeover_trials": sum(1 for t in trials if t.get("takeover_observed")),
            "stale_rejected_trials": sum(1 for t in trials if t.get("stale_completion_rejected") is True),
            "second_complete_ok_trials": sum(1 for t in trials if t.get("second_complete_ok")),
            "naive_accepted_stale_trials": sum(1 for t in trials if t.get("naive_accepted_stale_completion") is True),
        }
    return out


def _suite_record(
    *,
    args: argparse.Namespace,
    suite: str,
    status: str,
    started_at: str,
    trials: list[dict[str, Any]],
    filesystems: dict[str, Any],
    gw_start: dict[str, Any] | None,
    gw_end: dict[str, Any] | None,
    safety_events: list[str],
    condition_order: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    system_start: dict[str, Any],
) -> dict[str, Any]:
    result = {
        "suite": suite,
        "status": status,
        "started_at": started_at,
        "finished_at": now_iso(),
        "host": platform.node(),
        "parameters": base_parameters(args),
        "provenance": provenance(args),
        "system_start": system_start,
        "system_end": host_snapshot(),
        "filesystems": filesystems,
        "paths": {
            "active_root": str(Path(args.active_root).resolve()),
            "shared_root": str(Path(args.shared_root).resolve()),
            "result_out": str(Path(args.out).resolve()),
        },
        "gateway": {"start": gw_start, "end": gw_end},
        "condition_order": condition_order,
        "skipped_conditions": skipped,
        "safety": {
            "site_policy_checked": True,
            "site_policy_confirmed": False,
            "site_owner_specific_approval": "unconfirmed",
            "bounded_fixed_work_only": True,
            "live_sqlite_on_nfs": False,
            "load_or_stress_benchmarks_run": False,
            "stop_conditions": {
                "max_load1_other_user_runnable": args.max_load1,
                "min_available_mb": args.min_avail_mb,
                "suite_budget_s": args.suite_budget_s,
                "trial_timeout_s": args.trial_timeout_s,
                "call_timeout_s": args.call_timeout_s,
            },
            "safety_stop_events": safety_events,
        },
        "shared_sqlite_artifacts_after": _shared_sqlite_scan(Path(args.shared_root)),
        "trials": trials,
        "aggregates": aggregate_suite(args, trials),
    }
    return result


def _shared_sqlite_scan(shared_root: Path) -> list[str]:
    hits: list[str] = []
    for part in ("results", "logs", "artifacts"):
        base = shared_root / part
        if base.exists():
            hits.extend(find_sqlite_artifacts_under(base))
    return sorted(set(hits))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, payload)


def run_inprocess_suite(
    *,
    args: argparse.Namespace,
    suite: str,
    conditions: list[dict[str, Any]],
    client: mc.GatewayClient,
    filesystems: dict[str, Any],
) -> None:
    started_at = now_iso()
    rng = random.Random(args.randomization_seed)
    order = list(range(len(conditions)))
    rng.shuffle(order)
    randomized = [conditions[i] for i in order]
    gw_start = gateway_metadata(client)
    system_start = host_snapshot()
    trials: list[dict[str, Any]] = []
    condition_order = []
    skipped: list[dict[str, Any]] = []
    safety_events: list[str] = []
    suite_started = time.monotonic()
    status = "complete"
    for index, cond in enumerate(randomized):
        condition_order.append(
            {
                "order_index": index,
                "trial_id": cond["trial_id"],
                "protocol": cond["protocol"],
                "agent_count": cond["agents"],
                "model_config": cond.get("model_config_name"),
                "seed": cond["seed"],
            }
        )
        safety_reason = safety_stop_reason(args)
        if safety_reason:
            safety_events.append(safety_reason)
            skipped.append({"trial_id": cond["trial_id"], "reason": f"safety: {safety_reason}"})
            status = "safety_stopped"
            continue
        remaining = args.suite_budget_s - (time.monotonic() - suite_started)
        if remaining <= 10.0:
            skipped.append({"trial_id": cond["trial_id"], "reason": "suite_budget_exhausted"})
            status = "budget_stopped"
            continue
        trial_dir = Path(args.active_root) / f"trial-{suite}-{index:03d}"
        if trial_dir.exists():
            shutil.rmtree(trial_dir)
        trial_dir.mkdir(parents=True, mode=0o700)
        trial: InProcessTrial | None = None
        try:
            trial = InProcessTrial(
                args=args,
                client=client,
                seed=cond["seed"],
                protocol_name=cond["protocol"],
                agent_count=cond["agents"],
                jobs_count=cond["jobs"],
                stage_models=cond["stage_models"],
                model_config_name=cond["model_config_name"],
                inject_521_calls=frozenset(cond.get("inject_521_calls", ())),
                trial_id=cond["trial_id"],
                trial_dir=trial_dir,
            )
            trial.total_budget_s = max(10.0, min(remaining, args.trial_timeout_s + 60.0))
            result = trial.run()
        except Exception as exc:  # noqa: BLE001
            result = {
                "trial_id": cond["trial_id"],
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "condition": cond,
            }
        finally:
            if trial_dir.exists():
                shutil.rmtree(trial_dir, ignore_errors=True)
        result["condition_order"] = index
        result["jobs"] = cond["jobs"]
        result["model_config_name"] = cond.get("model_config_name")
        result["model_config_type"] = cond.get("model_config_type")
        result["condition"] = {
            "protocol": cond["protocol"],
            "agents": cond["agents"],
            "jobs": cond["jobs"],
            "seed": cond["seed"],
            "stage_models": cond["stage_models"],
            "model_config_name": cond.get("model_config_name"),
            "inject_521_calls": sorted(cond.get("inject_521_calls", ())),
        }
        trials.append(result)
        metrics_preview = result.get("metrics", {})
        print(
            f"TRIAL {cond['trial_id']} status={result.get('status')} "
            f"oracle={metrics_preview.get('oracle_success')}/{metrics_preview.get('jobs')} "
            f"calls={metrics_preview.get('logical_calls')} "
            f"tokens={metrics_preview.get('tokens_total', {}).get('total_tokens')} "
            f"wall_ms={metrics_preview.get('wall_ms')}",
            flush=True,
        )
        _write_json(
            Path(args.out),
            _suite_record(
                args=args,
                suite=suite,
                status="running",
                started_at=started_at,
                trials=trials,
                filesystems=filesystems,
                gw_start=gw_start,
                gw_end=None,
                safety_events=safety_events,
                condition_order=condition_order,
                skipped=skipped + [
                    {"trial_id": c["trial_id"], "reason": "not_started_yet"} for c in randomized[index + 1 :]
                ],
                system_start=system_start,
            ),
        )
    try:
        gw_end = gateway_metadata(client)
    except Exception as exc:  # noqa: BLE001
        gw_end = {"error": f"{type(exc).__name__}: {exc}"}
    _write_json(
        Path(args.out),
        _suite_record(
            args=args,
            suite=suite,
            status=status,
            started_at=started_at,
            trials=trials,
            filesystems=filesystems,
            gw_start=gw_start,
            gw_end=gw_end,
            safety_events=safety_events,
            condition_order=condition_order,
            skipped=skipped,
            system_start=system_start,
        ),
    )


def _core_conditions(args: argparse.Namespace) -> list[dict[str, Any]]:
    conditions = []
    idx = 0
    for seed in args.seeds:
        for protocol in args.protocols:
            for agents in args.agent_counts:
                conditions.append(
                    {
                        "trial_id": f"core-{protocol}-a{agents}-s{seed}-{idx:02d}",
                        "protocol": protocol,
                        "agents": agents,
                        "jobs": args.jobs,
                        "seed": seed,
                        "stage_models": ["inkling-2-small"] * wl.STAGES,
                        "model_config_name": "homogeneous_inkling",
                        "model_config_type": "homogeneous",
                    }
                )
                idx += 1
    return conditions


def _model_conditions(args: argparse.Namespace) -> list[dict[str, Any]]:
    conditions = []
    idx = 0
    configs = model_configs()
    for seed in args.seeds:
        for cfg in configs:
            conditions.append(
                {
                    "trial_id": f"models-{cfg['name']}-s{seed}-{idx:02d}",
                    "protocol": "mansio_v1",
                    "agents": args.agent_count,
                    "jobs": args.jobs,
                    "seed": seed,
                    "stage_models": cfg["stage_models"],
                    "model_config_name": cfg["name"],
                    "model_config_type": cfg["type"],
                }
            )
            idx += 1
    return conditions


def _fault521_conditions(args: argparse.Namespace) -> list[dict[str, Any]]:
    conditions = []
    idx = 0
    for seed in args.seeds:
        for protocol in args.protocols:
            conditions.append(
                {
                    "trial_id": f"fault521-{protocol}-s{seed}-{idx:02d}",
                    "protocol": protocol,
                    "agents": args.agent_count,
                    "jobs": args.jobs,
                    "seed": seed,
                    "stage_models": ["inkling-2-small"] * wl.STAGES,
                    "model_config_name": "homogeneous_inkling",
                    "model_config_type": "homogeneous",
                    "inject_521_calls": (0, 3),
                }
            )
            idx += 1
    return conditions


def run_crash_suite(
    *,
    args: argparse.Namespace,
    key: str,
    filesystems: dict[str, Any],
) -> None:
    started_at = now_iso()
    client = mc.GatewayClient(
        api_base=args.api_base, tunnel=args.tunnel, api_key=key, default_timeout_s=args.call_timeout_s
    )
    gw_start = gateway_metadata(client)
    system_start = host_snapshot()
    conditions = []
    idx = 0
    for seed_index, seed in enumerate(args.seeds):
        for protocol in args.protocols:
            conditions.append(
                {"trial_id": f"crash-{protocol}-s{seed}-{idx:02d}", "protocol": protocol, "seed": seed, "seed_index": seed_index}
            )
            idx += 1
    rng = random.Random(args.randomization_seed + 1)
    order = list(range(len(conditions)))
    rng.shuffle(order)
    randomized = [conditions[i] for i in order]
    trials: list[dict[str, Any]] = []
    condition_order = []
    skipped: list[dict[str, Any]] = []
    safety_events: list[str] = []
    suite_started = time.monotonic()
    status = "complete"
    for index, cond in enumerate(randomized):
        condition_order.append(
            {"order_index": index, "trial_id": cond["trial_id"], "protocol": cond["protocol"], "seed": cond["seed"]}
        )
        safety_reason = safety_stop_reason(args)
        if safety_reason:
            safety_events.append(safety_reason)
            skipped.append({"trial_id": cond["trial_id"], "reason": f"safety: {safety_reason}"})
            status = "safety_stopped"
            continue
        remaining = args.suite_budget_s - (time.monotonic() - suite_started)
        if remaining <= 10.0:
            skipped.append({"trial_id": cond["trial_id"], "reason": "suite_budget_exhausted"})
            status = "budget_stopped"
            continue
        trial_dir = Path(args.active_root) / f"trial-crash-{index:03d}"
        if trial_dir.exists():
            shutil.rmtree(trial_dir)
        trial_dir.mkdir(parents=True, mode=0o700)
        try:
            result = run_crash_trial(
                args=args,
                key=key,
                seed=cond["seed"],
                seed_index=cond["seed_index"],
                protocol_name=cond["protocol"],
                trial_id=cond["trial_id"],
                trial_dir=trial_dir,
                condition_index=index,
            )
        except Exception as exc:  # noqa: BLE001
            result = {
                "trial_id": cond["trial_id"],
                "condition_order": index,
                "protocol": cond["protocol"],
                "seed": cond["seed"],
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "metrics": {
                    "jobs": args.jobs,
                    "completed_jobs": 0,
                    "oracle_success": 0,
                    "crash_observed": False,
                    "stale_completions": 0,
                    "protocol_errors": 1,
                    "duplicate_stage_completions": 0,
                    "logical_calls": 0,
                    "real_attempts": 0,
                    "retries": 0,
                    "timeouts": 0,
                    "observed_http_521": 0,
                    "model_failures": 0,
                    "tokens_total": {"total_tokens": 0},
                    "fairness": {"completion_gini": 0.0, "zero_completion_agents": []},
                },
            }
        finally:
            if trial_dir.exists():
                shutil.rmtree(trial_dir, ignore_errors=True)
        trials.append(result)
        metrics_preview = result.get("metrics", {})
        print(
            f"TRIAL {cond['trial_id']} status={result.get('status')} "
            f"oracle={metrics_preview.get('oracle_success')}/{metrics_preview.get('jobs')} "
            f"crash_observed={metrics_preview.get('crash_observed')} "
            f"recovery_wall_ms={metrics_preview.get('recovery_wall_ms')}",
            flush=True,
        )
        _write_json(
            Path(args.out),
            _suite_record(
                args=args,
                suite="crash",
                status="running",
                started_at=started_at,
                trials=trials,
                filesystems=filesystems,
                gw_start=gw_start,
                gw_end=None,
                safety_events=safety_events,
                condition_order=condition_order,
                skipped=skipped,
                system_start=system_start,
            ),
        )
    try:
        gw_end = gateway_metadata(client)
    except Exception as exc:  # noqa: BLE001
        gw_end = {"error": f"{type(exc).__name__}: {exc}"}
    _write_json(
        Path(args.out),
        _suite_record(
            args=args,
            suite="crash",
            status=status,
            started_at=started_at,
            trials=trials,
            filesystems=filesystems,
            gw_start=gw_start,
            gw_end=gw_end,
            safety_events=safety_events,
            condition_order=condition_order,
            skipped=skipped,
            system_start=system_start,
        ),
    )


def run_stale_suite(*, args: argparse.Namespace, filesystems: dict[str, Any]) -> None:
    started_at = now_iso()
    system_start = host_snapshot()
    conditions = []
    idx = 0
    for seed in args.seeds:
        for protocol in args.protocols:
            conditions.append({"trial_id": f"stale-{protocol}-s{seed}-{idx:02d}", "protocol": protocol, "seed": seed})
            idx += 1
    rng = random.Random(args.randomization_seed + 2)
    order = list(range(len(conditions)))
    rng.shuffle(order)
    conditions = [conditions[i] for i in order]
    trials = []
    condition_order = []
    for index, cond in enumerate(conditions):
        condition_order.append({"order_index": index, "trial_id": cond["trial_id"], "protocol": cond["protocol"], "seed": cond["seed"]})
        trial_dir = Path(args.active_root) / f"trial-stale-{index:03d}"
        if trial_dir.exists():
            shutil.rmtree(trial_dir)
        trial_dir.mkdir(parents=True, mode=0o700)
        try:
            result = run_stale_trial(
                args=args,
                protocol_name=cond["protocol"],
                seed=cond["seed"],
                trial_id=cond["trial_id"],
                trial_dir=trial_dir,
                condition_index=index,
            )
        except Exception as exc:  # noqa: BLE001
            result = {
                "trial_id": cond["trial_id"],
                "condition_order": index,
                "protocol": cond["protocol"],
                "seed": cond["seed"],
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "metrics": {"jobs": 0, "completed_jobs": 0, "oracle_success": 0, "stale_completions": 0, "protocol_errors": 1, "duplicate_stage_completions": 0, "logical_calls": 0, "real_attempts": 0, "retries": 0, "timeouts": 0, "observed_http_521": 0, "model_failures": 0, "tokens_total": {"total_tokens": 0}, "fairness": {"completion_gini": 0.0, "zero_completion_agents": []}},
            }
        finally:
            if trial_dir.exists():
                shutil.rmtree(trial_dir, ignore_errors=True)
        trials.append(result)
    record = _suite_record(
        args=args,
        suite="stale",
        status="complete",
        started_at=started_at,
        trials=trials,
        filesystems=filesystems,
        gw_start=None,
        gw_end=None,
        safety_events=[],
        condition_order=condition_order,
        skipped=[],
        system_start=system_start,
    )
    # Stale trials have no metrics; add explicit stale aggregate summary.
    record["aggregates"] = {
        "trials_total": len(trials),
        "stale_summary": {
            "takeover_trials": sum(1 for t in trials if t.get("takeover_observed")),
            "stale_rejected_trials": sum(1 for t in trials if t.get("stale_completion_rejected") is True),
            "second_complete_ok_trials": sum(1 for t in trials if t.get("second_complete_ok")),
            "stale_side_effect_prevented_trials": sum(1 for t in trials if t.get("stale_side_effect_prevented") is True),
            "next_stage_input_correct_trials": sum(1 for t in trials if t.get("next_stage_input_correct") is True),
            "naive_accepted_stale_trials": sum(1 for t in trials if t.get("naive_accepted_stale_completion") is True),
        },
    }
    _write_json(Path(args.out), record)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--suite", required=True, choices=["core", "models", "fault521", "crash", "stale"])
        p.add_argument("--out", required=True)
        p.add_argument("--active-root", required=True)
        p.add_argument("--shared-root", required=True)
        p.add_argument("--mailbox-src", required=True)
        p.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
        p.add_argument("--tunnel", default="127.0.0.1:18443")
        p.add_argument("--api-key-env", default="MANSIO_ROSETTA_API_KEY")
        p.add_argument("--api-key-file", default="")
        p.add_argument("--protocols", default="mansio_v1,sqlite_polling")
        p.add_argument("--seeds", default="20261219,20261220")
        p.add_argument("--agent-counts", default="2,4,8,16")
        p.add_argument("--agent-count", type=int, default=4)
        p.add_argument("--jobs", type=int, default=0)
        p.add_argument("--lease-ms", type=int, default=120000)
        p.add_argument("--stale-lease-ms", type=int, default=150)
        p.add_argument("--poll-sleep-ms", type=float, default=5.0)
        p.add_argument("--max-tokens", type=int, default=1024)
        p.add_argument("--temperature", type=float, default=0.0)
        p.add_argument("--reasoning-effort", default="low")
        p.add_argument("--call-timeout-s", type=float, default=30.0)
        p.add_argument("--max-model-attempts", type=int, default=3)
        p.add_argument("--retry-backoff-s", type=float, default=1.0)
        p.add_argument("--max-retry-after-s", type=float, default=25.0)
        p.add_argument("--global-concurrency", type=int, default=4)
        p.add_argument("--per-model-concurrency", type=int, default=2)
        p.add_argument("--min-start-interval-s", type=float, default=0.05)
        p.add_argument("--max-rpm", type=int, default=60)
        p.add_argument("--max-tpm", type=int, default=30000)
        p.add_argument("--trial-timeout-s", type=float, default=120.0)
        p.add_argument("--trial-max-calls", type=int, default=200)
        p.add_argument("--trial-max-tokens", type=int, default=100000)
        p.add_argument("--suite-budget-s", type=float, default=900.0)
        p.add_argument("--crash-timeout-s", type=float, default=25.0)
        p.add_argument("--crash-model-concurrency", type=int, default=2)
        p.add_argument("--max-load1", type=float, default=4.0)
        p.add_argument("--min-avail-mb", type=float, default=32768.0)
        p.add_argument("--randomization-seed", type=int, default=20261219)

    p_run = sub.add_parser("run", help="run one experiment suite")
    add_common(p_run)
    p_worker = sub.add_parser("worker", help="subprocess agent worker for crash suite")
    p_worker.add_argument("--db", required=True)
    p_worker.add_argument("--protocol", required=True)
    p_worker.add_argument("--mailbox-src", required=True)
    p_worker.add_argument("--lease-ms", type=int, required=True)
    p_worker.add_argument("--max-attempts", type=int, default=3)
    p_worker.add_argument("--agent-id", required=True)
    p_worker.add_argument("--model", default="inkling-2-small")
    p_worker.add_argument("--seed", type=int, default=20261219)
    p_worker.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
    p_worker.add_argument("--tunnel", default="127.0.0.1:18443")
    p_worker.add_argument("--api-key-env", default="COLLAB_CHILD_KEY")
    p_worker.add_argument("--max-tokens", type=int, default=1024)
    p_worker.add_argument("--temperature", type=float, default=0.0)
    p_worker.add_argument("--reasoning-effort", default="low")
    p_worker.add_argument("--call-timeout-s", type=float, default=30.0)
    p_worker.add_argument("--max-model-attempts", type=int, default=3)
    p_worker.add_argument("--retry-backoff-s", type=float, default=1.0)
    p_worker.add_argument("--max-retry-after-s", type=float, default=25.0)
    p_worker.add_argument("--metrics-out", required=True)
    p_worker.add_argument("--max-child-seconds", type=float, default=120.0)
    p_worker.add_argument("--crash-first-claim", action="store_true")
    p_worker.add_argument("--crash-point", default="before_model")
    p_worker.add_argument("--crash-marker", default="")
    p_worker.add_argument("--slot-dir", default="")
    p_worker.add_argument("--slot-count", type=int, default=2)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "worker":
        return run_worker(args)
    parse_common(args)
    default_jobs = {"core": 6, "models": 3, "fault521": 2, "crash": 2, "stale": 1}[args.suite]
    if args.jobs <= 0:
        args.jobs = default_jobs
    filesystems = host_environment_valid(
        Path(args.active_root), Path(args.shared_root)
    )
    if args.suite == "stale":
        run_stale_suite(args=args, filesystems=filesystems)
        return 0
    key = resolve_api_key(args)
    client = mc.GatewayClient(
        api_base=args.api_base,
        tunnel=args.tunnel,
        api_key=key,
        default_timeout_s=args.call_timeout_s,
    )
    if args.suite == "core":
        run_inprocess_suite(
            args=args,
            suite="core",
            conditions=_core_conditions(args),
            client=client,
            filesystems=filesystems,
        )
    elif args.suite == "models":
        run_inprocess_suite(
            args=args,
            suite="models",
            conditions=_model_conditions(args),
            client=client,
            filesystems=filesystems,
        )
    elif args.suite == "fault521":
        run_inprocess_suite(
            args=args,
            suite="fault521",
            conditions=_fault521_conditions(args),
            client=client,
            filesystems=filesystems,
        )
    elif args.suite == "crash":
        run_crash_suite(args=args, key=key, filesystems=filesystems)
    else:
        raise SystemExit(f"unhandled suite {args.suite!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
