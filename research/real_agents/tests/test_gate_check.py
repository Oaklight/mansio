import asyncio
import json
import threading
import time

from research.real_agents import check as C
from research.real_agents import schema as K
from research.real_agents.gate import InferenceGate


def _run(n_agents, limit, turns=2, dur=0.01, fail_every=0):
    ev, gate = [], InferenceGate(limit)

    async def agent(i):
        a = f"a{i}"
        task = f"t{i}"
        ev.append({K.EV: K.CLAIM, K.AGENT: a, K.TASK: task, K.T: time.time()})
        for turn in range(1, turns + 1):
            async with gate.slot() as s:
                t0 = time.time()
                await asyncio.sleep(dur)
                ev.append({K.EV: K.CALL, K.AGENT: a, K.TASK: task, K.T0: t0, K.T1: time.time(),
                           K.GATE_WAIT_S: s.wait_s, K.TURN: turn})
        if fail_every and i % fail_every == 0:
            ev.append({K.EV: K.RELEASE, K.AGENT: a, K.TASK: task, K.T: time.time()})
        else:
            ev.append({K.EV: K.VERDICT, K.AGENT: a, K.TASK: task, K.T: time.time()})
            ev.append({K.EV: K.ACK, K.AGENT: a, K.TASK: task, K.T: time.time(), "ok": True})

    async def main():
        await asyncio.gather(*(agent(i) for i in range(n_agents)))

    asyncio.run(main())
    return ev, gate


def test_256_identities_bounded_by_limit_and_all_finish():
    ev, gate = _run(256, 2)
    assert gate.max_in_flight == 2
    assert C.max_in_flight(ev) <= 2
    assert C.check(ev, 2) == []
    assert sum(1 for e in ev if e[K.EV] == K.ACK) == 256
    assert all(any(e[K.EV] == K.CALL and e[K.AGENT] == f"a{i}" for e in ev) for i in range(256))  # no starvation


def test_gate_wait_grows_with_oversubscription():
    ev, _ = _run(64, 2, turns=1, dur=0.005)
    waits = [e[K.GATE_WAIT_S] for e in ev if e[K.EV] == K.CALL]
    assert max(waits) > 10 * 0.005 and min(waits) < 0.005


def test_releases_close_claims():
    ev, _ = _run(32, 4, fail_every=3)
    assert C.check(ev, 4) == []
    assert any(e[K.EV] == K.RELEASE for e in ev)


def test_trajectory_order_per_agent():
    ev, _ = _run(4, 2, turns=3)
    tr = C.trajectory(ev, "a1")
    assert [e[K.EV] for e in tr] == [K.CLAIM, K.CALL, K.CALL, K.CALL, K.VERDICT, K.ACK]


# mutants: the checker must fail them
def test_mutant_in_flight_overrun():
    ev, _ = _run(16, 4)
    assert C.check(ev, 2, tol=0)  # cap lower than real concurrency -> violation reported


def test_mutant_double_ack():
    ev, _ = _run(2, 2)
    ev.append(dict(next(e for e in ev if e[K.EV] == K.ACK)))
    assert any("acks" in b for b in C.check(ev, 2))


def test_mutant_missing_release():
    ev, _ = _run(4, 2, fail_every=2)
    ev = [e for e in ev if e[K.EV] != K.RELEASE]
    assert any("never closed" in b for b in C.check(ev, 2))


def test_mutant_empty_ack():
    ev, _ = _run(2, 2)
    ev = [e for e in ev if e[K.EV] != K.VERDICT]
    assert any("empty ack" in b for b in C.check(ev, 2))


def test_gate_cancel_while_waiting_does_not_leak_slot():
    async def main():
        g = InferenceGate(1)
        async with g.slot():
            t = asyncio.ensure_future(_enter(g))
            await asyncio.sleep(0.01)
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
            assert g.waiting == 0
        async with g.slot():
            pass
        assert g.in_flight == 0

    async def _enter(g):
        async with g.slot():
            pass

    asyncio.run(main())


def test_checker_rejects_empty_and_identity_error_and_accepts_stale_ack_recovery():
    assert C.check([], 2) == ["no events"]
    ev, _ = _run(2, 2)
    assert C.check(ev + [{K.EV: "identity_error", K.AGENT: "a0", K.T: 1.0, "error": "boom"}], 2)
    # a1 claims t, loses it (lease), its ack is rejected; a2 claims and acks legitimately
    r = [{K.EV: K.CLAIM, K.AGENT: "a1", K.TASK: "x", K.T: 1.0}, {K.EV: K.CALL, K.AGENT: "a1", K.TASK: "x", K.T0: 1.0, K.T1: 1.1},
         {K.EV: K.VERDICT, K.AGENT: "a1", K.TASK: "x", K.T: 1.2}, {K.EV: K.ACK, K.AGENT: "a1", K.TASK: "x", K.T: 1.3, "ok": False},
         {K.EV: K.CLAIM, K.AGENT: "a2", K.TASK: "x", K.T: 1.4}, {K.EV: K.VERDICT, K.AGENT: "a2", K.TASK: "x", K.T: 1.5},
         {K.EV: K.ACK, K.AGENT: "a2", K.TASK: "x", K.T: 1.6, "ok": True}]
    assert C.check(r, 2) == []


def test_checker_can_allow_oracle_only_trajectory():
    ev = [{K.EV: K.AGENT_START, K.AGENT: "a0", K.T: 1.0},
          {K.EV: K.CLAIM, K.AGENT: "a0", K.TASK: "x", K.T: 2.0},
          {K.EV: K.VERDICT, K.AGENT: "a0", K.TASK: "x", K.T: 3.0},
          {K.EV: K.ACK, K.AGENT: "a0", K.TASK: "x", K.T: 4.0, "ok": True}]
    assert C.check(ev, 2) == ["no model calls recorded"]
    assert C.check(ev, 2, require_model_calls=False) == []
    ev.append({K.EV: K.CLAIM, K.AGENT: "a0", K.TASK: "open", K.T: 5.0})
    assert any("never closed" in problem for problem in C.check(ev, 2, require_model_calls=False))



def test_checker_allows_fault_reclaim_but_not_overlapping_claims():
    ev = [{K.EV: K.AGENT_START, K.AGENT: "a0", K.T: 1.0},
          {K.EV: K.CLAIM, K.AGENT: "a0", K.TASK: "x", K.T: 2.0, "attempt": 1, "fence": 10},
          {K.EV: "fault", K.AGENT: "a0", K.TASK: "x", K.T: 3.0, "attempt": 1, "fence": 10},
          {K.EV: K.CLAIM, K.AGENT: "a1", K.TASK: "x", K.T: 4.0, "attempt": 2, "fence": 20},
          {K.EV: K.CALL, K.AGENT: "a1", K.TASK: "x", K.T0: 4.1, K.T1: 4.2},
          {K.EV: K.VERDICT, K.AGENT: "a1", K.TASK: "x", K.T: 4.3},
          {K.EV: K.ACK, K.AGENT: "a1", K.TASK: "x", K.T: 4.4, "ok": True}]
    reordered = [dict(e, t=100.0) if e[K.EV] == "fault" else dict(e, t=1.0) if e[K.EV] == K.CLAIM else e
                 for e in ev]
    assert C.check(reordered, 2) == []  # buffered cross-process timestamps do not define claim identity
    assert C.check(ev, 2) == []
    mismatched = [dict(e, attempt=99) if e[K.EV] == "fault" else e for e in ev]
    assert any("fault without" in p for p in C.check(mismatched, 2))
    overlapping = ev[:2] + ev[3:]
    assert any("claim while" in p for p in C.check(overlapping, 2))


def test_call_budget_blocks_excess_before_transport(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from research.real_agents import shard
    from research.v1_scale.stage_c.client import BudgetExceeded
    from research.v1_scale.stage_d import agent_d

    budget = tmp_path / "calls.json"
    monkeypatch.setenv("MANSIO_REAL_AGENTS_CALL_BUDGET", str(budget))
    monkeypatch.setenv("MANSIO_REAL_AGENTS_CALL_CAP", "3")
    network = []
    lock = threading.Lock()

    def fake(*args, **kwargs):
        with lock:
            network.append(1)
        time.sleep(0.01)
        return {"ok": True}

    monkeypatch.setattr(agent_d, "governed_chat", fake)
    shard.install_call_budget()
    bounded = agent_d.governed_chat
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(bounded) for _ in range(8)]
        outcomes = []
        for future in futures:
            try:
                future.result()
                outcomes.append("ok")
            except BudgetExceeded:
                outcomes.append("blocked")
    assert outcomes.count("ok") == 3 and outcomes.count("blocked") == 5
    assert len(network) == 3 and json.loads(budget.read_text()) == {"calls": 3, "cap": 3}
