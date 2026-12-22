"""Declared factors and deterministic workload perturbations.

One fixed 8-agent x 3-project x 4-chain x 2-stage workload (12 roots,
24 tasks) is run under a 2x2x2 factorial:

* arrival_mode: ``burst`` (all roots available at t=0) vs ``staggered``
  (three project-balanced nonuniform waves at 0 ms, ~2000 ms, ~4000 ms).
* service_mode: ``uniform`` (no added service hold) vs ``skewed``
  (deterministic per-task service hold distribution 0/750/2500 ms at
  70/20/10%, applied identically to both protocols).
* overlap_ratio: 0.25 vs 1.0 multi-project agents.

Service holds model a worker spending additional time on a claimed task
before its model call; they are matched deterministic task properties, not
model-generated latency, and are recorded separately from model timing.
"""

from __future__ import annotations

import hashlib
import random
from typing import Any

AGENTS = 8
PROJECTS = 3
CHAINS = 4
STAGES = 2
ROOTS = PROJECTS * CHAINS
TASKS = ROOTS * STAGES

DEFAULT_SEEDS = "20261221,20261222,20261223"
DEFAULT_OVERLAP_RATIOS = "0.25,1.0"
DEFAULT_ARRIVAL_MODES = "burst,staggered"
DEFAULT_SERVICE_MODES = "uniform,skewed"
DEFAULT_PROTOCOLS = "minimal_queue_app,mansio"

ARRIVAL_MODES = ("burst", "staggered")
SERVICE_MODES = ("uniform", "skewed")
OVERLAP_RATIOS = (0.25, 1.0)

# Service hold distribution for skewed mode (ms, percent weight).
HOLD_BUCKETS_MS = (0, 750, 2500)
HOLD_BUCKETS_PCT = (70, 20, 10)

# Staggered wave schedule: per project, 2 of 4 chains arrive at wave 0,
# 1 at ~2000 ms, 1 at ~4000 ms. Jitter is deterministic per chain/seed.
WAVE_BASE_MS = (0, 2000, 4000)
WAVE_JITTER_MS = 300


def _rng(seed: int, tag: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{tag}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def service_hold_ms(seed: int, task_id: str, service_mode: str) -> int:
    if service_mode == "uniform":
        return 0
    if service_mode != "skewed":
        raise ValueError(f"unknown service_mode {service_mode!r}")
    digest = hashlib.sha256(f"{seed}:service:{task_id}".encode()).hexdigest()
    bucket = int(digest[:8], 16) % 100
    if bucket < HOLD_BUCKETS_PCT[0]:
        return HOLD_BUCKETS_MS[0]
    if bucket < HOLD_BUCKETS_PCT[0] + HOLD_BUCKETS_PCT[1]:
        return HOLD_BUCKETS_MS[1]
    return HOLD_BUCKETS_MS[2]


def arrival_plan(
    seed: int, *, arrival_mode: str, projects: int = PROJECTS, chains: int = CHAINS
) -> dict[str, int]:
    """Return root-chain arrival offsets (ms) keyed by chain root task id.

    Only root tasks determine chain arrival; dependent stages are enqueued with
    their root and remain dependency-gated. All projects receive the same
    wave profile (2 early / 1 mid / 1 late when chains=4).
    """
    if arrival_mode == "burst":
        return {
            f"p{p}-c{c}-s0": 0
            for p in range(projects)
            for c in range(chains)
        }
    if arrival_mode != "staggered":
        raise ValueError(f"unknown arrival_mode {arrival_mode!r}")
    if chains < 3:
        raise ValueError("staggered arrival requires chains >= 3")
    plan: dict[str, int] = {}
    for p in range(projects):
        chain_ids = list(range(chains))
        _rng(seed, f"waves:{p}").shuffle(chain_ids)
        early_n = max(1, chains // 2)
        mid_n = max(1, (chains - early_n) // 2)
        waves: list[tuple[int, int]] = []
        for idx, c in enumerate(chain_ids):
            if idx < early_n:
                wave = 0
            elif idx < early_n + mid_n:
                wave = 1
            else:
                wave = 2
            base = WAVE_BASE_MS[wave]
            if wave == 0:
                jitter = 0
            else:
                jitter = _rng(seed, f"jitter:{p}:{c}").randint(
                    -WAVE_JITTER_MS, WAVE_JITTER_MS
                )
            waves.append((c, max(0, base + jitter)))
        for c, offset in waves:
            plan[f"p{p}-c{c}-s0"] = offset
    return plan


def task_arrival_offsets(
    seed: int,
    tasks: list[Any],
    *,
    arrival_mode: str,
) -> dict[str, int]:
    """Map every task id to its chain root's arrival offset."""
    root_offsets = arrival_plan(seed, arrival_mode=arrival_mode)
    result: dict[str, int] = {}
    for task in tasks:
        if task.stage == 0:
            result[task.id] = root_offsets[task.id]
        else:
            # Find the chain root id by replacing -s<stage> with -s0.
            root_id = f"{task.project}-c{task.chain}-s0"
            result[task.id] = root_offsets[root_id]
    return result


def cell_keys() -> list[tuple[str, str, float]]:
    return [
        (arrival, service, ratio)
        for arrival in ARRIVAL_MODES
        for service in SERVICE_MODES
        for ratio in OVERLAP_RATIOS
    ]
