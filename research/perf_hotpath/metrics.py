"""Metric definitions for the hot-path study (frozen in PREREGISTRATION.md)."""

from __future__ import annotations

from typing import Any


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def dist(values: list[float]) -> dict[str, Any]:
    return {
        "n": len(values),
        "p50": pct(values, 0.50),
        "p95": pct(values, 0.95),
        "p99": pct(values, 0.99),
        "max": max(values) if values else None,
        "mean": (sum(values) / len(values)) if values else None,
    }


def ready_backlog(
    deps: dict[str, list[str]],
    project_of: dict[str, str],
    membership: dict[str, list[str]],
    events: list[dict[str, Any]],
    t_start_ns: int,
    t_end_ns: int,
) -> dict[str, Any]:
    """Ready-backlog starvation metrics.

    ``t_ready(task)`` = max(done-return ts of its deps, t_start). ``ready_wait``
    = claim-return ts - t_ready. ``idle_with_ready_agent_ms`` integrates, over
    [t_start, t_end], agent-time where an agent is not between its claim-return
    and its done-start (idle) while at least one task of a project it belongs
    to is ready and not yet claimed. ``max_project_ready_wait_ms`` is the max
    ready_wait per project, reported as max over projects.
    """
    claim = {e["task_id"]: e["ts_ns"] for e in events if e["op"] == "claim"}
    done_ret = {e["task_id"]: e["ts_ns"] for e in events if e["op"] == "done"}
    done_start = {e["task_id"]: e["done_start_ns"] for e in events if e["op"] == "done"}
    claimer = {e["task_id"]: e["agent"] for e in events if e["op"] == "claim"}
    t_ready: dict[str, int] = {}
    for tid, ds in deps.items():
        t_ready[tid] = max([t_start_ns] + [done_ret[d] for d in ds if d in done_ret])
    waits: dict[str, float] = {}
    by_project: dict[str, list[float]] = {}
    for tid, c in claim.items():
        if tid not in t_ready:
            continue
        w = max(0, c - t_ready[tid]) / 1e6
        waits[tid] = w
        by_project.setdefault(project_of[tid], []).append(w)
    # sweep for idle-with-ready agent time
    points: list[tuple[int, int, str, str]] = []  # (ts, kind, who, project)
    for tid, tr in t_ready.items():
        if tid in claim:
            points.append((tr, 0, "ready+", project_of[tid]))
            points.append((claim[tid], 0, "ready-", project_of[tid]))
    for tid, c in claim.items():
        points.append((c, 1, "busy+", claimer[tid]))
        if tid in done_start:
            points.append((done_start[tid], 1, "busy-", claimer[tid]))
    points.sort(key=lambda p: p[0])
    ready: dict[str, int] = {}
    busy: dict[str, int] = {a: 0 for a in membership}
    idle_ready_ns = 0
    prev = t_start_ns

    def _accumulate(upto: int) -> None:
        nonlocal idle_ready_ns, prev
        lo, hi = max(prev, t_start_ns), min(upto, t_end_ns)
        if hi > lo:
            n = sum(
                1
                for a, ps in membership.items()
                if busy.get(a, 0) == 0 and any(ready.get(p, 0) > 0 for p in ps)
            )
            idle_ready_ns += n * (hi - lo)
        prev = max(prev, upto)

    for ts, _k, what, who in points:
        _accumulate(ts)
        if what == "ready+":
            ready[who] = ready.get(who, 0) + 1
        elif what == "ready-":
            ready[who] = ready.get(who, 0) - 1
        elif what == "busy+":
            busy[who] = busy.get(who, 0) + 1
        else:
            busy[who] = busy.get(who, 0) - 1
    _accumulate(t_end_ns)
    window_ns = max(1, t_end_ns - t_start_ns)
    agent_ms = len(membership) * window_ns / 1e6
    proj_max = {p: max(v) for p, v in by_project.items()}
    return {
        "ready_wait_ms": dist(list(waits.values())),
        "max_project_ready_wait_ms": max(proj_max.values()) if proj_max else None,
        "per_project_ready_wait_p95_ms": {p: pct(v, 0.95) for p, v in sorted(by_project.items())},
        "idle_with_ready_agent_ms": idle_ready_ns / 1e6,
        "idle_with_ready_fraction": (idle_ready_ns / 1e6) / agent_ms if agent_ms else None,
    }
