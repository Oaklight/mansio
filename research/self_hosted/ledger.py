"""Append-only, timestamped score/cost ledger with a best-valid curve."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class Ledger:
    """One JSON object per line. ``valid`` is set only by the evidence oracle, never by the agent.

    Cost is whatever the caller reports (model spend, agent-hours, ...); free-model runs report 0 spend.
    """

    def __init__(self, path: Path, clock=time.time) -> None:
        self.path = Path(path)
        self._clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, *, arm: str, task_id: str, head_sha: str, valid: bool, score: float | None,
               cost: float, note: str = "", **extra: Any) -> dict[str, Any]:
        row = {"ts": self._clock(), "arm": arm, "task_id": task_id, "head_sha": head_sha,
               "valid": bool(valid), "score": score, "cost": cost, "note": note, **extra}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
            fh.flush()
        return row

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def best_valid_curve(self, arm: str, *, higher_is_better: bool = True) -> list[dict[str, Any]]:
        """Points (ts, best valid score so far, cumulative cost) - only valid rows move the best."""
        best: float | None = None
        spent = 0.0
        out: list[dict[str, Any]] = []
        for r in sorted((r for r in self.rows() if r["arm"] == arm), key=lambda r: r["ts"]):
            spent += r["cost"]
            s = r["score"]
            if r["valid"] and r.get("new_content", True) and s is not None and (
                best is None or (s > best if higher_is_better else s < best)
            ):
                best = s
            out.append({"ts": r["ts"], "best_valid": best, "cum_cost": spent})
        return out
