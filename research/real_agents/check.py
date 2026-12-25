"""Trajectory checker over an event list (dicts). Reads only keys from schema.py. Never trusts the gate's own counters:
in-flight is recomputed from call intervals."""

from __future__ import annotations

from collections import defaultdict

from research.real_agents import schema as K


TOL_S = 0.05  # t1 is stamped after the limiter release; allow thread scheduling skew


def max_in_flight(events, tol: float = TOL_S) -> int:
    pts = []
    for e in events:
        if e[K.EV] == K.CALL:
            pts.append((e[K.T0], 1))
            pts.append((e[K.T1] - tol, -1))
    pts.sort(key=lambda p: (p[0], p[1]))  # end before start at equal time
    cur = best = 0
    for _, d in pts:
        cur += d
        best = max(best, cur)
    return best


def check(events, hard_cap: int, tol: float = TOL_S, require_exit: bool = False, *,
          require_model_calls: bool = True) -> list[str]:
    """Return a list of violations (empty = pass)."""
    bad: list[str] = []
    if not events:
        return ["no events"]
    for e in events:
        if e[K.EV] == "identity_error":
            bad.append(f"identity_error {e.get(K.AGENT)}: {str(e.get('error'))[-200:]}")
    started = {e[K.AGENT] for e in events if e[K.EV] == K.AGENT_START}
    exited = {e[K.AGENT] for e in events if e[K.EV] == K.AGENT_EXIT}
    if require_model_calls and not any(e[K.EV] == K.CALL for e in events):
        bad.append("no model calls recorded")
    # run_d terminates shards at run end, so a missing agent_exit is normal unless the caller asks for it
    for a in sorted(started - exited if require_exit else ()):
        bad.append(f"{a}: agent_start without agent_exit")
    mif = max_in_flight(events, tol)
    if mif > hard_cap:
        bad.append(f"in_flight {mif} > cap {hard_cap}")
    by_task = defaultdict(list)
    for e in events:
        if e[K.EV] in (K.CLAIM, K.ACK, K.RELEASE, K.VERDICT, "fault"):
            by_task[e[K.TASK]].append(e)
    for task, evs in by_task.items():
        faults = [e for e in evs if e[K.EV] == "fault"]
        claims = [e for e in evs if e[K.EV] == K.CLAIM]

        def matching_faults(claim, faults=faults):
            return [f for f in faults if f.get(K.AGENT) == claim.get(K.AGENT)
                    and f.get("attempt") == claim.get("attempt") and f.get("fence") == claim.get("fence")]

        for claim in claims:
            if len(matching_faults(claim)) > 1:
                bad.append(f"{task}: duplicate fault for one claim attempt")
        for fault in faults:
            matches = [claim for claim in claims if fault in matching_faults(claim)]
            if not matches:
                bad.append(f"{task}: fault without its matching claim")

        evs = sorted((e for e in evs if e[K.EV] != "fault"), key=lambda e: e[K.T])
        # per claim span: opened by claim, closed by ack/release or its matching crash-fault record
        open_, acks = None, 0
        for e in evs:
            k = e[K.EV]
            if k == K.CLAIM:
                if open_ is not None:
                    if matching_faults(open_):
                        open_ = None  # crash closed the old attempt; queue fencing prevents its later ack
                    else:
                        bad.append(f"{task}: claim while a claim is open")
                open_ = e
            elif k == K.ACK and not e.get("ok"):  # rejected (stale fence): the claimant lost the claim, expected
                if open_ is not None and e[K.AGENT] == open_[K.AGENT]:
                    open_ = None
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
        if open_ is not None and not matching_faults(open_):
            bad.append(f"{task}: claim never closed (ack, release, or matching fault)")
    # an ack must follow a verdict by the same agent
    verdicts = {(e[K.AGENT], e[K.TASK]) for e in events if e[K.EV] == K.VERDICT}
    for e in events:
        if e[K.EV] == K.ACK and e.get("ok") and (e[K.AGENT], e[K.TASK]) not in verdicts:
            bad.append(f"{e[K.TASK]}: empty ack (no verdict)")
    return bad


def trajectory(events, agent: str):
    """Ordered per-agent evidence: the events of one identity by time."""
    return sorted((e for e in events if e.get(K.AGENT) == agent), key=lambda e: e.get(K.T, e.get(K.T0, 0)))
