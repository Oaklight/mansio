"""Trajectory checker over an event list (dicts). Reads only keys from schema.py. Never trusts the gate's own counters:
in-flight is recomputed from call intervals."""

from __future__ import annotations

from collections import defaultdict

from research.real_agents import schema as K


def max_in_flight(events, status_any=True) -> int:
    pts = []
    for e in events:
        if e[K.EV] == K.CALL:
            pts.append((e[K.T0], 1))
            pts.append((e[K.T1], -1))
    pts.sort(key=lambda p: (p[0], p[1]))  # end before start at equal time
    cur = best = 0
    for _, d in pts:
        cur += d
        best = max(best, cur)
    return best


def check(events, hard_cap: int) -> list[str]:
    """Return a list of violations (empty = pass)."""
    bad: list[str] = []
    mif = max_in_flight(events)
    if mif > hard_cap:
        bad.append(f"in_flight {mif} > cap {hard_cap}")
    by_task = defaultdict(list)
    for e in events:
        if e[K.EV] in (K.CLAIM, K.ACK, K.RELEASE, K.VERDICT):
            by_task[e[K.TASK]].append(e)
    for task, evs in by_task.items():
        evs.sort(key=lambda e: e[K.T])
        # per claim span: opened by claim, closed by exactly one ack(ok) or release
        open_, acks = None, 0
        for e in evs:
            k = e[K.EV]
            if k == K.CLAIM:
                if open_ is not None:
                    bad.append(f"{task}: claim while a claim is open")
                open_ = e
            elif k == K.ACK and e.get("ok"):
                acks += 1
                if open_ is None:
                    bad.append(f"{task}: ack without claim")
                elif e[K.AGENT] != open_[K.AGENT]:
                    bad.append(f"{task}: ack by non-claimant")
                open_ = None
            elif k == K.RELEASE:
                if open_ is None:
                    bad.append(f"{task}: release without claim")
                open_ = None
        if acks > 1:
            bad.append(f"{task}: {acks} acks")
        if open_ is not None:
            bad.append(f"{task}: claim never closed (ack or release)")
    # an ack must follow a verdict by the same agent
    verdicts = {(e[K.AGENT], e[K.TASK]) for e in events if e[K.EV] == K.VERDICT}
    for e in events:
        if e[K.EV] == K.ACK and e.get("ok") and (e[K.AGENT], e[K.TASK]) not in verdicts:
            bad.append(f"{e[K.TASK]}: empty ack (no verdict)")
    return bad


def trajectory(events, agent: str):
    """Ordered per-agent evidence: the events of one identity by time."""
    return sorted((e for e in events if e.get(K.AGENT) == agent), key=lambda e: e.get(K.T, e.get(K.T0, 0)))
