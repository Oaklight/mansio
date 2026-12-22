"""Live budget watchdog and usage accounting for the three-arm study."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from research.claude_native_compare.common import collect_native_metrics

CAPS_MAIN = {
    "wall_s": 900.0,
    "api_turns": 80,
    "tokens": 750_000,
    "cost_usd": 8.0,
    "cli_invocations": 12,
}
CAPS_RECOVERY = {
    "wall_s": 300.0,
    "api_turns": 20,
    "tokens": 150_000,
    "cost_usd": 2.0,
    "cli_invocations": 4,
}


def mansio_usage(run_dir: Path) -> dict[str, Any]:
    events_path = run_dir / "events.jsonl"
    if not events_path.is_file():
        events_path = run_dir / "hybrid_events.jsonl"
    events: list[dict[str, Any]] = []
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    model_calls = [e for e in events if e.get("op") == "model_call"]
    tokens = sum(int(e.get("tokens_total") or 0) for e in model_calls)
    cost = sum(float(e.get("cost_usd") or 0.0) for e in model_calls)
    api_turns = sum(int(e.get("num_turns") or 0) for e in model_calls)
    return {
        "api_turns": api_turns,
        "tokens": tokens,
        "cost_usd": round(cost, 6),
        "model_calls": len(model_calls),
        "cli_invocations": len(model_calls),
    }


def native_usage(work_dir: Path, session_id: str) -> dict[str, Any]:
    metrics = collect_native_metrics(work_dir, session_id)
    return {
        "api_turns": metrics.get("assistant_turns", 0),
        "tokens": metrics.get("tokens_total", 0),
        "cost_usd": metrics.get("gateway_cost_usd"),
        "model_calls": metrics.get("assistant_turns", 0),
        "cli_invocations": 1,
    }


def check_caps(
    usage: dict[str, Any],
    wall_s: float,
    caps: dict[str, Any],
) -> list[str]:
    breaches: list[str] = []
    if wall_s > float(caps["wall_s"]):
        breaches.append(f"wall_s {wall_s:.1f} > {caps['wall_s']}")
    for key in ("api_turns", "tokens", "cli_invocations"):
        if int(usage.get(key, 0) or 0) > int(caps[key]):
            breaches.append(f"{key} {usage.get(key)} > {caps[key]}")
    cost = usage.get("cost_usd")
    if isinstance(cost, (int, float)) and float(cost) > float(caps["cost_usd"]):
        breaches.append(f"cost_usd {cost} > {caps['cost_usd']}")
    return breaches


def log_watchdog(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": time.time(), **event}, sort_keys=True) + "\n")


class Watchdog:
    def __init__(
        self,
        *,
        caps: dict[str, Any],
        usage_fn: Any,
        log_path: Path,
    ) -> None:
        self.caps = caps
        self.usage_fn = usage_fn
        self.log_path = log_path
        self.started = time.monotonic()
        self.breaches: list[str] = []
        self.last_usage: dict[str, Any] = {}

    def check(self) -> list[str]:
        wall_s = time.monotonic() - self.started
        try:
            usage = self.usage_fn()
        except Exception as exc:  # noqa: BLE001
            usage = {"error": str(exc)}
        self.last_usage = usage
        self.breaches = check_caps(usage, wall_s, self.caps)
        if self.breaches:
            log_watchdog(
                self.log_path,
                {
                    "op": "budget_exceeded",
                    "breaches": self.breaches,
                    "usage": usage,
                    "wall_s": round(wall_s, 3),
                },
            )
        return self.breaches

    def log_snapshot(self, note: str = "") -> None:
        log_watchdog(
            self.log_path,
            {
                "op": "watchdog_snapshot",
                "note": note,
                "usage": self.last_usage,
                "wall_s": round(time.monotonic() - self.started, 3),
                "breaches": self.breaches,
            },
        )
