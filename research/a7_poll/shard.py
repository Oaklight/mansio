"""A7 hub harness (does not modify research/v1_scale; reuses its runner, shard, workload).

``python -m research.a7_poll.run <runner args>`` runs the v1_scale runner with two hub systems added:
``mansio_hub`` (async work, one poller, bounded DB threads) and ``mansio_hub_thr`` (work on a thread pool).
Shard processes for these systems start ``research.a7_poll.shard``; other systems start the unchanged v1_scale shard.
"""

from __future__ import annotations

import json
import sys
import threading
import time

import research.v1_scale.shard as base
from research.v1_scale.shard import _wait_until, output_of
from research.v1_scale.shard import dump as _dump


def dump(cfg, stats):
    if "_hubstats" in cfg:
        cfg.setdefault("_extra", {})["hub"] = vars(cfg["_hubstats"])
    _dump(cfg, stats)


HUB_SYSTEMS = ("mansio_hub", "mansio_hub_thr", "mansio_hub_db128")


def run_hub(cfg, wl, spec, params, sysq, stats, stop, agents) -> None:
    """A7: the shard's logical agents share one AgentHub (one poller, bounded DB threads).

    ``mansio_hub``: agent work is ``await asyncio.sleep`` (no thread while working).
    ``mansio_hub_thr``: work is ``time.sleep`` on a work-thread pool (isolates polling from work threads).
    Claim, dependency fetch and ACK use the same MailboxQueue code and DB threads.
    """
    import asyncio

    from mansio_v1.hub import AgentHub

    h = sysq.handle()
    recs: dict[tuple[str, int], list] = {}  # keyed by claim (id, fence): a reclaimed task may run twice in one shard
    asyncio_work = cfg["system"] != "mansio_hub_thr"
    db_threads = 128 if cfg["system"] == "mansio_hub_db128" else cfg.get("db_threads", 8)

    def on_claim(task, aid):
        t_claim = time.time()
        recs[(task.id, task.fence)] = [task.id, aid, task.claim.attempt, task.fence, t_claim, None, None, "none"]
        if stats.claim_log is not None:  # durable at claim time: survives SIGKILL
            line = json.dumps([task.id, aid, task.claim.attempt, task.fence, t_claim]) + "\n"
            with stats.lock:
                stats.claim_log.write(line)
                stats.claim_log.flush()

    def on_done(task, aid, status):
        rec = recs.pop((task.id, task.fence))
        rec[6] = time.time()
        rec[7] = {"ok": "ok", "stale": "stale"}.get(status, "error")
        stats.h["done"].add(rec[6] - rec[5])
        with stats.lock:
            stats.claims.append(rec)

    hub = AgentHub(
        sysq.queue,
        db_threads=db_threads,
        poll_interval_s=cfg["poll_s"],
        on_claim=on_claim,
        on_done=on_done,
        on_claim_attempt=lambda dt, hit: stats.h["claim_hit" if hit else "claim_empty"].add(dt),
    )

    def finish(task, deps_out, bad):
        out = "BAD_DEP" if bad else output_of(task.id, params.seed, task.payload["stage"], deps_out)
        recs[(task.id, task.fence)][5] = time.time()  # ack start (includes loop scheduling delay)
        return out

    async def fn_async(task):
        deps_out, bad = [], False
        for d in task.requires:
            t0 = time.perf_counter()
            try:
                r = await hub.db(h.result_of, d)
            except Exception as exc:  # noqa: BLE001
                stats.err("fetch:" + type(exc).__name__)
                r = None
            stats.h["dep_fetch"].add(time.perf_counter() - t0)
            bad = bad or r is None
            deps_out.append((d, r or ""))
        await asyncio.sleep(spec[task.id].work_s)
        return finish(task, deps_out, bad)

    def fn_thr(task):
        deps_out, bad = [], False
        for d in task.requires:
            t0 = time.perf_counter()
            try:
                r = hub.db_blocking(h.result_of, d)
            except Exception as exc:  # noqa: BLE001
                stats.err("fetch:" + type(exc).__name__)
                r = None
            stats.h["dep_fetch"].add(time.perf_counter() - t0)
            bad = bad or r is None
            deps_out.append((d, r or ""))
        time.sleep(spec[task.id].work_s)
        return finish(task, deps_out, bad)

    for a in agents:
        hub.register(a, wl.agents[a], fn_async if asyncio_work else fn_thr)

    def periodic():
        while not stop.is_set():
            time.sleep(3.0)
            try:
                stats.polls = hub.stats.claim_attempts
                dump(cfg, stats)
            except Exception:  # noqa: BLE001
                pass

    cfg["_hubstats"] = hub.stats
    cfg["_extra"] = {"n_agents": len(agents), "db_threads": db_threads}
    threading.Thread(target=periodic, daemon=True).start()
    _wait_until(cfg["t0"])
    cfg["_extra"]["late_start_s"] = max(0.0, time.time() - cfg["t0"])
    # run until SIGTERM (on_term dumps and exits)
    asyncio.run(hub.run())


import os  # noqa: E402

def patch_counters() -> None:
    """Count connections (always) and SQL statements/COMMITs (MANSIO_SQL_TRACE=1) into LOCK_STATS."""
    import research.v1_scale.queues as queues
    queues._patch_mailbox()
    from mansio_v1.mailbox import Mailbox

    orig = Mailbox._connect
    st = queues.LOCK_STATS
    st.conns = st.sql = st.commits = st.selects = 0

    def counted(self, busy_timeout_ms):
        conn = orig(self, busy_timeout_ms)
        st.conns += 1
        if os.environ.get("MANSIO_SQL_TRACE") == "1":
            def trace(stmt):
                st.sql += 1
                h = stmt[:6].upper()
                st.commits += h == "COMMIT"
                st.selects += h == "SELECT"
            conn.set_trace_callback(trace)
        return conn

    Mailbox._connect = counted
    snap = st.snapshot

    def snapshot():
        d = snap()
        d.update(connections_opened=st.conns, sql_statements=st.sql, sql_commits=st.commits, sql_selects=st.selects)
        return d

    st.snapshot = snapshot



def main(cfg_path: str) -> None:
    cfg = json.load(open(cfg_path))
    patch_counters()
    _orig = base.make_system
    base.make_system = lambda name, db, lease: _orig("mansio" if name in HUB_SYSTEMS else name, db, lease)
    if cfg["system"] not in HUB_SYSTEMS:
        return base.main(cfg_path)  # baseline: counters patched above; v1_scale reuses them
    import os
    import signal
    from pathlib import Path

    from research.v1_scale.queues import make_system
    from research.v1_scale.workload import Params, build

    params = Params(**cfg["params"])
    wl = build(params)
    sysq = make_system("mansio", Path(cfg["db"]), cfg["lease_ms"])
    if cfg["role"] != "shard":  # producer: identical to baseline (enqueue only)
        return base.main(cfg_path)
    stats = base.Stats()
    stats.claim_log = open(cfg["out"][: -len(".out.json")] + ".claims.jsonl", "a")
    stop = threading.Event()

    def on_term(*_a):
        stop.set()
        dump(cfg, stats)
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    run_hub(cfg, wl, wl.spec(), params, sysq, stats, stop, cfg["agents"])


if __name__ == "__main__":
    main(sys.argv[1])
