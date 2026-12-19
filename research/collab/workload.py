"""Deterministic dependent multi-step workload and metric helpers.

Each job is a three-stage arithmetic dependency chain. Stage k receives only the
numeric result of stage k-1 substituted into its prompt, so a job's final
answer depends on all three model outputs in order. The independent Python
oracle computes the exact recursive result without calling a model.
"""

from __future__ import annotations

import random
import re
from typing import Any

STAGES = 3
INTEGER_RE = re.compile(r"^[+-]?\d+$")
INPUT_RE = re.compile(r"where n = ([+-]?\d+)")


def build_jobs(count: int, seed: int) -> list[dict[str, Any]]:
    """Build *count* deterministic dependent jobs for *seed*."""
    if count < 1:
        raise ValueError("count must be >= 1")
    rng = random.Random(seed)
    jobs: list[dict[str, Any]] = []
    for index in range(count):
        base = rng.randint(10, 99)
        params = []
        mods = (97, 89, 97)
        add_final = 0
        templates: list[str] = []
        prompts: list[str] = []
        values: list[int] = []
        for stage in range(STAGES):
            a = rng.randint(2, 9)
            b = rng.randint(1, 25)
            m = mods[stage]
            add = rng.randint(1, 30) if stage == STAGES - 1 else 0
            params.append({"a": a, "b": b, "m": m, "add": add})
            if stage == 0:
                prompts.append(
                    f"Compute (n * {a} + {b}) mod {m}, where n = {base}. "
                    "Reply with the integer only. Do not include explanation."
                )
                templates.append(prompts[0])
            elif stage == STAGES - 1:
                template = (
                    f"Compute ((n * {a} + {b}) mod {m}) + {add}, where n = __INPUT__. "
                    "Reply with the integer only. Do not include explanation."
                )
                templates.append(template)
                prompts.append(template)
            else:
                template = (
                    f"Compute (n * {a} + {b}) mod {m}, where n = __INPUT__. "
                    "Reply with the integer only. Do not include explanation."
                )
                templates.append(template)
                prompts.append(template)
        prev = base
        for stage in range(STAGES):
            p = params[stage]
            value = (prev * p["a"] + p["b"]) % p["m"]
            if stage == STAGES - 1:
                value += p["add"]
            values.append(value)
            prev = value
        jobs.append(
            {
                "job_id": f"j{index:02d}",
                "seed": seed,
                "base": base,
                "params": params,
                "templates": templates,
                "initial_prompt": prompts[0],
                "expected_stages": [str(v) for v in values],
                "expected_final": str(values[-1]),
            }
        )
    return jobs


def initial_payload(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job": job["job_id"],
        "stage": 0,
        "prompt": job["initial_prompt"],
        "templates": list(job["templates"]),
    }


def next_payload(payload: dict[str, Any], result_text: str) -> dict[str, Any] | None:
    stage = int(payload["stage"])
    if stage >= STAGES - 1:
        return None
    next_stage = stage + 1
    prompt = str(payload["templates"][next_stage]).replace("__INPUT__", result_text.strip())
    return {
        "job": str(payload["job"]),
        "stage": next_stage,
        "prompt": prompt,
        "templates": list(payload["templates"]),
    }


def parse_int_answer(content: str | None) -> int | None:
    """Strictly parse an integer answer after benign wrapping cleanup."""
    if content is None:
        return None
    value = content.strip()
    if value.startswith("```"):
        value = value.strip("`")
        if value.startswith("json") or value.startswith("text"):
            value = value[4:]
        value = value.strip()
    while True:
        changed = False
        if value.endswith("."):
            value = value[:-1].strip()
            changed = True
        if len(value) >= 2 and (
            (value[0] == "`" and value[-1] == "`")
            or (value[0] == '"' and value[-1] == '"')
            or (value[0] == "'" and value[-1] == "'")
        ):
            value = value[1:-1].strip()
            changed = True
        if not changed:
            break
    if not INTEGER_RE.fullmatch(value):
        return None
    return int(value)


def input_from_prompt(prompt: str) -> int | None:
    match = INPUT_RE.search(prompt)
    return int(match.group(1)) if match else None


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((pct / 100.0) * len(ordered) + 0.999999))
    return ordered[min(rank, len(ordered)) - 1]


def ms_stats(values: list[float]) -> dict[str, Any]:
    values = [float(v) for v in values if v is not None]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 4),
        "p50": round(percentile(values, 50), 4),
        "p95": round(percentile(values, 95), 4),
        "p99": round(percentile(values, 99), 4),
        "max": round(max(values), 4),
        "sum": round(sum(values), 4),
    }


def gini(values: list[float]) -> float:
    xs = sorted(float(v) for v in values)
    n = len(xs)
    if n == 0:
        return 0.0
    total = sum(xs)
    if total <= 0:
        return 0.0
    weighted = sum(index * value for index, value in enumerate(xs, 1))
    return round((2.0 * weighted) / (n * total) - (n + 1.0) / n, 6)
