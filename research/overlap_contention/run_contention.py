#!/usr/bin/env python3
"""Bounded real-model RQ2 overlap-contention scaling experiment.

Varies workload shape (agents/projects and queue depth/backlog) and overlap
density under matched model/rate/time/CPU/budget controls for two protocols:
  * ``minimal_queue_app``: independent #606 MinimalQueueB single-table queue +
    application-level BipartiteScheduler dependency/project protocol.
  * ``mansio``: real MailboxQueue over the public L1 Mailbox.
Each trial uses the same committed workload generator/oracle and bounded model
client as #617; both protocols in a paired cell execute the same task graph,
prompts, membership, model, rate limits, timeout, lease, and CPU affinity.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from research.collab.model_client import FairRateLimiter, GatewayClient, ModelCaller
from research.model_overlap.run_overlap_model import (
    _balanced_protocol_order,
    _build_limiter,
    _gateway_info,
    _gateway_preflight,
    _host_info,
    _run_trial,
    _utc_now,
    _write_json,
    resolve_api_key,
)
from research.overlap_contention.shapes import (
    SHAPES,
    WorkloadShape,
    get_shape,
    shape_payload,
    validate_shape,
)

DEFAULT_SHAPES = "small,medium,wide,large"
DEFAULT_SEEDS = "20261221,20261222,20261223"
DEFAULT_RATIOS = "0.25,1.0"
DEFAULT_PROTOCOLS = "minimal_queue_app,mansio"
CODE_DEPENDENCIES = (
    "research/overlap_contention/run_contention.py",
    "research/overlap_contention/shapes.py",
    "research/overlap_contention/analyze_contention.py",
    "research/model_overlap/run_overlap_model.py",
    "research/model_overlap/workload.py",
    "research/overlap_fairness/protocols.py",
    "research/overlap_fairness/run_matrix.py",
    "research/overlap_fairness/fair_sqlite.py",
    "research/overlap_fairness/workload.py",
    "research/minqueue_baseline/baseline_queue.py",
    "research/collab/model_client.py",
    "src/mansio_v1/scheduler.py",
    "src/mansio_v1/mailbox.py",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), *args],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def _source_provenance() -> dict[str, Any]:
    return {
        "source_commit": _git(ROOT, "rev-parse", "HEAD") or "unknown",
        "source_dirty": bool(_git(ROOT, "status", "--porcelain")),
    }


def _script_hashes() -> dict[str, str]:
    return {
        rel: _sha256_file(ROOT / rel)
        for rel in CODE_DEPENDENCIES
        if (ROOT / rel).is_file()
    }


def _planned_bounds(
    *,
    shapes: Sequence[WorkloadShape],
    seeds: Sequence[int],
    ratios: Sequence[float],
    protocols: Sequence[str],
    call_multiplier: int,
    tokens_per_task: int,
) -> dict[str, int]:
    cells = len(seeds) * len(ratios) * len(protocols)
    total_tasks = sum(shape.tasks for shape in shapes) * cells
    return {
        "planned_trials": len(shapes) * cells,
        "planned_tasks": total_tasks,
        "worst_case_attempts": total_tasks * call_multiplier,
        "worst_case_tokens": total_tasks * tokens_per_task,
        "per_protocol_cells_per_shape": len(seeds) * len(ratios),
    }


def _trial_config(
    args: argparse.Namespace, shape: WorkloadShape, trial_calls: int, trial_tokens: int
) -> dict[str, Any]:
    return {
        "shape": shape.name,
        "label": shape.label,
        "agents": shape.agents,
        "projects": shape.projects,
        "chains": shape.chains,
        "stages": shape.stages,
        "roots": shape.roots,
        "tasks": shape.tasks,
        "lease_ms": args.lease_ms,
        "max_attempts": args.max_attempts,
        "timeout_s": args.timeout_s,
        "drain_idle_s": args.drain_idle_s,
        "trial_max_calls": trial_calls,
        "trial_max_tokens": trial_tokens,
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "reasoning_effort": args.reasoning_effort,
        "max_model_attempts": args.max_model_attempts,
        "call_timeout_s": args.call_timeout_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
    }


def run_experiment(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    api_key = resolve_api_key(args)
    shapes = [get_shape(name) for name in args.shapes]
    for shape in shapes:
        validate_shape(shape)
    bounds = _planned_bounds(
        shapes=shapes,
        seeds=args.seeds,
        ratios=args.overlap_ratios,
        protocols=args.protocols,
        call_multiplier=args.trial_call_multiplier,
        tokens_per_task=args.trial_tokens_per_task,
    )
    if bounds["worst_case_attempts"] > args.global_max_calls:
        raise SystemExit(
            f"ERROR: planned worst-case attempts {bounds['worst_case_attempts']} > "
            f"global_max_calls {args.global_max_calls}"
        )
    if bounds["worst_case_tokens"] > args.global_max_tokens:
        raise SystemExit(
            f"ERROR: planned worst-case tokens {bounds['worst_case_tokens']} > "
            f"global_max_tokens {args.global_max_tokens}"
        )

    client = GatewayClient(
        api_base=args.api_base,
        tunnel=args.tunnel,
        api_key=api_key,
        default_timeout_s=args.call_timeout_s,
    )
    config = {
        "seeds": args.seeds,
        "overlap_ratios": args.overlap_ratios,
        "protocols": args.protocols,
        "shapes": [shape_payload(shape) for shape in shapes],
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "reasoning_effort": args.reasoning_effort,
        "lease_ms": args.lease_ms,
        "max_attempts": args.max_attempts,
        "timeout_s": args.timeout_s,
        "drain_idle_s": args.drain_idle_s,
        "call_timeout_s": args.call_timeout_s,
        "max_model_attempts": args.max_model_attempts,
        "retry_backoff_s": args.retry_backoff_s,
        "max_retry_after_s": args.max_retry_after_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
        "trial_call_multiplier": args.trial_call_multiplier,
        "trial_tokens_per_task": args.trial_tokens_per_task,
        "suite_budget_s": args.suite_budget_s,
        "global_max_calls": args.global_max_calls,
        "global_max_tokens": args.global_max_tokens,
        "planned_bounds": bounds,
    }
    limiter: FairRateLimiter = _build_limiter(config)
    gateway = _gateway_info(client, args.model)
    preflight = _gateway_preflight(
        client, limiter, model=args.model, max_tokens=args.max_tokens
    )
    base_payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "provenance": _source_provenance(),
        "command_argv": list(sys.argv),
        "script_sha256": _script_hashes(),
        "host": _host_info(args.work_root),
        "gateway": gateway,
        "preflight": preflight,
        "config": config,
        "trials": [],
        "blocked": False,
    }
    if (
        not gateway["health"].get("ok")
        or not gateway["models"].get("ok")
        or not preflight.get("ok")
    ):
        base_payload["blocked"] = True
        base_payload["blocked_reason"] = "gateway health/models/preflight failed"
        return base_payload, 2

    trials: list[dict[str, Any]] = []
    trial_index = 0
    suite_started = time.monotonic()
    cumulative_calls = 0
    cumulative_tokens = 0
    stopped_reason: str | None = None
    cell_index = 0
    for shape in shapes:
        trial_calls = shape.tasks * args.trial_call_multiplier
        trial_tokens = shape.tasks * args.trial_tokens_per_task
        trial_config = _trial_config(args, shape, trial_calls, trial_tokens)
        for seed in args.seeds:
            for ratio in args.overlap_ratios:
                order = _balanced_protocol_order(args.protocols, cell_index)
                cell_index += 1
                for protocol in order:
                    if time.monotonic() - suite_started > args.suite_budget_s:
                        stopped_reason = "suite_budget_s exceeded"
                        break
                    if cumulative_calls >= args.global_max_calls:
                        stopped_reason = "global_max_calls exceeded"
                        break
                    if cumulative_tokens >= args.global_max_tokens:
                        stopped_reason = "global_max_tokens exceeded"
                        break
                    caller = ModelCaller(
                        client=client,
                        limiter=limiter,
                        max_attempts=args.max_model_attempts,
                        retry_backoff_s=args.retry_backoff_s,
                        max_total_calls=trial_calls,
                        max_total_tokens=trial_tokens,
                        total_budget_s=float(args.timeout_s),
                        max_retry_after_s=args.max_retry_after_s,
                    )

                    def generate(
                        prompt: str,
                        call_seed: int,
                        _caller: ModelCaller = caller,
                    ) -> dict[str, Any]:
                        return _caller.generate(
                            model=args.model,
                            prompt=prompt,
                            seed=call_seed,
                            max_tokens=args.max_tokens,
                            temperature=args.temperature,
                            reasoning_effort=args.reasoning_effort,
                            timeout_s=args.call_timeout_s,
                        )

                    trial = _run_trial(
                        protocol=protocol,
                        seed=seed,
                        overlap_ratio=ratio,
                        config=trial_config,
                        work_root=args.work_root,
                        trial_index=trial_index,
                        generate=generate,
                    )
                    trial["shape"] = shape.name
                    trial["protocol_order"] = order
                    trial["trial_budget"] = {
                        "calls_limit": trial_calls,
                        "tokens_limit": trial_tokens,
                    }
                    trials.append(trial)
                    cumulative_calls += caller.attempt_count
                    cumulative_tokens += caller.total_tokens
                    trial_index += 1
                if stopped_reason:
                    break
            if stopped_reason:
                break
        if stopped_reason:
            break
    base_payload["trials"] = trials
    base_payload["global_totals"] = {
        "trials_completed": len(trials),
        "expected_trials": bounds["planned_trials"],
        "model_attempts": cumulative_calls,
        "tokens_total": cumulative_tokens,
        "stopped_reason": stopped_reason,
        "suite_elapsed_s": round(time.monotonic() - suite_started, 3),
    }
    return base_payload, 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/overlap_contention/results/contention.json"),
    )
    parser.add_argument("--shapes", default=DEFAULT_SHAPES)
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--overlap-ratios", default=DEFAULT_RATIOS)
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS)
    parser.add_argument("--lease-ms", type=int, default=120000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=90.0)
    parser.add_argument("--drain-idle-s", type=float, default=0.2)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
    parser.add_argument("--tunnel", default="")
    parser.add_argument("--api-key-env", default="ROSETTA_API_KEY")
    parser.add_argument("--api-key-file", default="")
    parser.add_argument("--model", default="inkling-2-small")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--reasoning-effort", default="low")
    parser.add_argument("--call-timeout-s", type=float, default=30.0)
    parser.add_argument("--max-model-attempts", type=int, default=2)
    parser.add_argument("--retry-backoff-s", type=float, default=0.5)
    parser.add_argument("--max-retry-after-s", type=float, default=15.0)
    parser.add_argument("--global-concurrency", type=int, default=4)
    parser.add_argument("--per-model-concurrency", type=int, default=2)
    parser.add_argument("--min-start-interval-s", type=float, default=0.2)
    parser.add_argument("--max-rpm", type=int, default=240)
    parser.add_argument("--max-tpm", type=int, default=40000)
    parser.add_argument("--trial-call-multiplier", type=int, default=2)
    parser.add_argument("--trial-tokens-per-task", type=int, default=200)
    parser.add_argument("--suite-budget-s", type=float, default=1800.0)
    parser.add_argument("--global-max-calls", type=int, default=2700)
    parser.add_argument("--global-max-tokens", type=int, default=280000)
    args = parser.parse_args(argv)
    args.shapes = [s.strip() for s in args.shapes.split(",") if s.strip()]
    args.seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    args.overlap_ratios = [
        float(s.strip()) for s in args.overlap_ratios.split(",") if s.strip()
    ]
    args.protocols = [p.strip() for p in args.protocols.split(",") if p.strip()]
    if not args.shapes:
        raise SystemExit("ERROR: at least one shape required")
    unknown_shapes = [s for s in args.shapes if s not in SHAPES]
    if unknown_shapes:
        raise SystemExit(f"ERROR: unknown shapes {unknown_shapes}")
    for protocol in args.protocols:
        if protocol not in ("minimal_queue_app", "mansio"):
            raise SystemExit(f"ERROR: unknown protocol {protocol!r}")
    if args.trial_call_multiplier < 1 or args.trial_tokens_per_task < 1:
        raise SystemExit("ERROR: trial budget multipliers must be >= 1")
    args.work_root.mkdir(parents=True, exist_ok=True)
    payload, rc = run_experiment(args)
    _write_json(args.out, payload)
    if payload.get("blocked"):
        print(f"BLOCKED: {payload.get('blocked_reason')} (wrote {args.out})")
    else:
        print(
            f"wrote {args.out} trials={len(payload['trials'])} "
            f"source={payload['provenance']['source_commit']} "
            f"dirty={payload['provenance']['source_dirty']} "
            f"attempts={payload['global_totals']['model_attempts']} "
            f"tokens={payload['global_totals']['tokens_total']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
