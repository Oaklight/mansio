"""N3 thread-per-agent shard and producer (baseline/readiness-only arms).

The producer and the ``mansio`` (off/off) shard mirror the frozen Stage-A
thread-per-agent baseline.  ``mansio_readiness_only`` keeps thread-per-agent
workers but consults a shared ReadinessHub through a small sync bridge.  N3
profiling is enabled only when the parent sets ``MANSIO_N3_PROFILE=1``.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from research.v1_scale.queues import LOCK_STATS, StaleAck, make_system
from research.v1_scale.shard import Stats, _wait_until, proc_info
from research.v1_scale.workload import Params, build, output_of

from mansio_v1 import profiling
from mansio_v1.readiness import ReadinessHub, WaitStatus


def _atomic_dump(cfg: dict, stats: Stats, *, n3: bool, finalize_n3: bool = False) -> None:
    from research.v1_scale.shard import _DUMP_LOCK

    with _DUMP_LOCK:
        proc = proc_info()
        proc_ns = int((proc["utime"] + proc["stime"]) * 1_000_000_000)
        if finalize_n3 and profiling.is_enabled():
            profiling.finish_process_region(proc_ns)
        with stats.lock:
            extra = dict(cfg.get("_extra", {}))
            if finalize_n3 and profiling.is_enabled():
                extra["n3_profile"] = profiling.snapshot(process_ended_ns=proc_ns)
            elif n3 and extra.get("n3_profile") is None:
                extra["n3_profile"] = profiling.snapshot()
            out = {
                "role": cfg["role"],
                "shard": cfg.get("shard"),
                "pid": os.getpid(),
                "hist": {k: v.dump() for k, v in stats.h.items()},
                "claims": stats.claims,
                "errors": stats.errors,
                "polls": stats.polls,
                "lock": LOCK_STATS.snapshot(),
                "proc": proc,
                "extra": extra,
            }
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=Path(cfg["out"]).parent,
                prefix=Path(cfg["out"]).name + ".",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporary = f.name
                with profiling.region("dispatch", "dump_serialization"):
                    json.dump(out, f)
            os.replace(temporary, cfg["out"])
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass


class SyncSubscription:
    def __init__(self, bridge: ReadinessBridge, sub: object) -> None:
        self.bridge = bridge
        self.sub = sub

    async def _wait(self, timeout: float) -> WaitStatus | None:
        try:
            return await asyncio.wait_for(self.sub.wait(), timeout)  # type: ignore[attr-defined]
        except TimeoutError:
            return None

    def wait(self, timeout: float) -> WaitStatus | None:
        future = asyncio.run_coroutine_threadsafe(self._wait(timeout), self.bridge.loop)
        return future.result()

    def claim_finished(self, *, claimed: bool) -> None:
        async def go() -> None:
            self.sub.claim_finished(claimed=claimed)  # type: ignore[attr-defined]

        asyncio.run_coroutine_threadsafe(go(), self.bridge.loop).result()


class ReadinessBridge:
    """Run a ReadinessHub on one event-loop thread for blocking agent threads."""

    def __init__(self, db: Path, arm: dict) -> None:
        self.loop = asyncio.new_event_loop()
        self.hub = ReadinessHub(
            Path(db),
            min_interval_s=float(arm["readiness_min_interval_s"]),
            max_interval_s=float(arm["readiness_max_interval_s"]),
            page_size=64,
            max_scan_rows_per_project=256,
            max_projects_per_scan=128,
            max_hints_per_scan=256,
            local_write_admission=bool(arm.get("local_write_admission", False)),
        )
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self.thread = threading.Thread(
            target=profiling.wrap_thread_target(self._run),
            name="mansio-n3-readiness",
            daemon=True,
        )

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.hub.start())
            self._ready.set()
            self.loop.run_forever()
        except BaseException as exc:  # noqa: BLE001
            self._error = exc
            self._ready.set()
        finally:
            try:
                if self.hub.started and not self.hub.closed:
                    self.loop.run_until_complete(self.hub.close())
            finally:
                self.loop.close()

    def start(self) -> None:
        with profiling.region("dispatch", "startup_import"):
            self.thread.start()
        self._ready.wait()
        if self._error is not None:
            raise RuntimeError(f"readiness bridge start failed: {self._error!r}")

    def subscribe(self, agent_id: str, project_id: str) -> SyncSubscription:
        async def go() -> object:
            return self.hub.subscribe(agent_id, project_id)

        return SyncSubscription(self, asyncio.run_coroutine_threadsafe(go(), self.loop).result())

    def notify(self) -> None:
        self.hub.notify()

    def close(self) -> None:
        with profiling.region("recovery"):
            try:
                asyncio.run_coroutine_threadsafe(self.hub.close(), self.loop).result(timeout=30)
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.thread.join(timeout=30)


def _run_threaded_agent(
    aid: str,
    projects: list[str],
    sysq: object,
    wl_spec: dict,
    params: Params,
    stats: Stats,
    stop: threading.Event,
    poll_s: float,
    *,
    gate: threading.Event | None,
    max_inflight: threading.Semaphore | None,
    bridge: ReadinessBridge | None,
    subs: dict[str, SyncSubscription] | None,
) -> None:
    h = sysq.handle()  # type: ignore[attr-defined]
    n = len(projects)
    rot = 0
    t_claim = 0.0
    got = None
    if gate is not None:
        gate.wait()
    while not stop.is_set():
        got = None
        claimed = False
        if bridge is not None and subs is not None:
            status = None
            proj = None
            for offset in range(n):
                proj = projects[(rot + offset) % n]
                status = subs[proj].wait(1.0)
                if status is None:
                    continue
                if status == WaitStatus.CLOSED:
                    return
                break
            if status is None or proj is None:
                continue
            slot = True
            if max_inflight is not None:
                slot = max_inflight.acquire(blocking=False)
            if not slot:
                subs[proj].claim_finished(claimed=False)
                time.sleep(poll_s)
                continue
            t_start = time.perf_counter()
            try:
                with profiling.region("dispatch"):
                    try:
                        got = h.claim(aid, proj)
                    except Exception as exc:  # noqa: BLE001
                        with profiling.region("recovery"):
                            stats.err("claim:" + type(exc).__name__)
                        got = None
                dt = time.perf_counter() - t_start
                stats.polls += 1
                stats.h["claim_hit" if got is not None else "claim_empty"].add(dt)
                claimed = got is not None
                if got is not None:
                    t_claim = time.time()
                    if stats.claim_log is not None:
                        line = json.dumps([got.task_id, aid, got.attempt, got.fence, t_claim]) + "\n"
                        with stats.lock:
                            stats.claim_log.write(line)
                            stats.claim_log.flush()
                    rot = (rot + offset + 1) % n
            finally:
                subs[proj].claim_finished(claimed=claimed)
            if got is None:
                if max_inflight is not None:
                    max_inflight.release()
                time.sleep(poll_s)
                continue
        else:
            for k in range(n):
                proj = projects[(rot + k) % n]
                if max_inflight is not None and not max_inflight.acquire(blocking=False):
                    time.sleep(poll_s)
                    continue
                t_start = time.perf_counter()
                with profiling.region("dispatch"):
                    try:
                        got = h.claim(aid, proj)
                    except Exception as exc:  # noqa: BLE001
                        with profiling.region("recovery"):
                            stats.err("claim:" + type(exc).__name__)
                        got = None
                dt = time.perf_counter() - t_start
                stats.polls += 1
                stats.h["claim_hit" if got is not None else "claim_empty"].add(dt)
                claimed = got is not None
                if not claimed:
                    if max_inflight is not None:
                        max_inflight.release()
                    continue
                t_claim = time.time()
                if stats.claim_log is not None:
                    line = json.dumps([got.task_id, aid, got.attempt, got.fence, t_claim]) + "\n"
                    with stats.lock:
                        stats.claim_log.write(line)
                        stats.claim_log.flush()
                rot = (rot + k + 1) % n
                break
            if got is None:
                time.sleep(poll_s)
                continue
        try:
            spec = wl_spec[got.task_id]  # type: ignore[attr-defined]
            deps_out = []
            bad = False
            for d in got.requires:  # type: ignore[attr-defined]
                f_start = time.perf_counter()
                with profiling.region("dependency"):
                    try:
                        r = h.result_of(d)
                    except Exception as exc:  # noqa: BLE001
                        stats.err("fetch:" + type(exc).__name__)
                        r = None
                stats.h["dep_fetch"].add(time.perf_counter() - f_start)
                if r is None:
                    bad = True
                deps_out.append((d, r or ""))
            time.sleep(spec.work_s)
            with profiling.region("dependency"):
                out = "BAD_DEP" if bad else output_of(got.task_id, params.seed, got.stage, deps_out)  # type: ignore[attr-defined]
            rec = [got.task_id, aid, got.attempt, got.fence, t_claim or time.time(), None, None, "none"]  # type: ignore[attr-defined]
            with stats.lock:
                stats.claims.append(rec)
            for _attempt in range(3):
                rec[5] = time.time()
                d_start = time.perf_counter()
                retry = False
                with profiling.region("txn"):
                    try:
                        h.done(aid, got, out)
                        rec[7] = "ok"
                    except StaleAck:
                        # Terminal like the frozen base shard: stale fencing is not an error
                        # and is never retried.
                        rec[7] = "stale"
                    except sqlite3.OperationalError as exc:
                        rec[7] = "error"
                        retry = True
                        with profiling.region("recovery"):
                            stats.err("done:" + type(exc).__name__)
                    except Exception as exc:  # noqa: BLE001
                        rec[7] = "error"
                        with profiling.region("recovery"):
                            stats.err("done:" + type(exc).__name__)
                rec[6] = time.time()
                stats.h["done"].add(time.perf_counter() - d_start)
                if not retry:
                    break
            if bridge is not None:
                bridge.notify()
        finally:
            if max_inflight is not None:
                max_inflight.release()


def _run_agent_outer(*args, **kwargs) -> None:
    with profiling.region("dispatch"):
        _run_threaded_agent(*args, **kwargs)


def main(cfg_path: str) -> None:
    with open(cfg_path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    n3 = os.environ.get("MANSIO_N3_PROFILE") == "1"
    if n3:
        profiling.enable()
        profiling.reset(include_startup=True)
        pre_root = profiling.process_cpu_ns()
        profiling.attribute_cpu(
            "dispatch", max(0, pre_root - profiling.MODULE_ENTRY_CPU_NS), "startup_import"
        )
    arm = cfg.get("arm") or {}
    params = Params(**cfg["params"])
    wl = build(params)
    spec = wl.spec()
    stats = Stats()
    if cfg["role"] == "shard":
        assert cfg["out"].endswith(".out.json")
        stats.claim_log = open(cfg["out"][: -len(".out.json")] + ".claims.jsonl", "a")  # noqa: SIM115
    stop = threading.Event()
    bridge: ReadinessBridge | None = None
    gate = threading.Event() if n3 else None
    if n3:
        runtime_pre = profiling.process_cpu_ns()
        profiling.attribute_cpu(
            "dispatch", max(0, runtime_pre - pre_root), "startup_import"
        )
        pre_root = runtime_pre
    if cfg["role"] == "producer":
        from contextlib import nullcontext

        ctx = profiling.region("dispatch", process=True, started_ns=pre_root) if n3 else nullcontext()
        with ctx:
            sysq = make_system("mansio", Path(cfg["db"]), cfg["lease_ms"])
            h = sysq.handle()
            pending = [t for t in wl.tasks if t.arrival_s > 0.0]
            pending.sort(key=lambda t: t.arrival_s)
            lag_max = 0.0
            enq_times: dict[str, float] = {}
            enqueued = 0
            stopped_early = False

            def on_term(*_a: object) -> None:
                stop.set()

            signal.signal(signal.SIGTERM, on_term)
            signal.signal(signal.SIGINT, on_term)
            for t in pending:
                deadline = cfg["t0"] + t.arrival_s
                while not stop.is_set():
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        break
                    stop.wait(remaining)
                if stop.is_set():
                    stopped_early = True
                    break
                lag_max = max(lag_max, time.time() - deadline)
                s = time.perf_counter()
                with profiling.region("txn"):
                    try:
                        h.add(t)
                    except Exception as exc:  # noqa: BLE001
                        with profiling.region("recovery"):
                            stats.err("enqueue:" + type(exc).__name__)
                        if stop.is_set():
                            stopped_early = True
                            break
                        continue
                enqueued += 1
                stats.h["enqueue"].add(time.perf_counter() - s)
                enq_times[t.id] = time.time()
                if stop.is_set():
                    stopped_early = True
                    break
            cfg["_extra"] = {
                "lag_max_s": lag_max,
                "enq_return": enq_times,
                "stopped_early": stopped_early,
                "enqueued_tasks": enqueued,
                "pending_tasks": len(pending),
                "readiness": {"scan_errors": 0},
                "elastic": {"errors": 0, "lock_retries": 0},
                "dump_errors": [],
            }
            _atomic_dump(cfg, stats, n3=n3, finalize_n3=n3)
        return
    from contextlib import nullcontext

    ctx = profiling.region("dispatch", process=True, started_ns=pre_root) if n3 else nullcontext()
    with ctx:
        sysq = make_system("mansio", Path(cfg["db"]), cfg["lease_ms"])
        agents = cfg["agents"]
        max_inflight = None
        if arm.get("max_inflight") is not None:
            max_inflight = threading.Semaphore(int(arm["max_inflight"]))
        subs: dict[str, dict[str, SyncSubscription]] = {}
        if bool(arm.get("readiness", False)):
            bridge = ReadinessBridge(Path(cfg["db"]), arm)
        if bridge is not None:
            if n3:
                with profiling.region("dispatch", "startup_import"):
                    bridge.start()
            else:
                bridge.start()
        if bridge is not None:
            for aid in agents:
                subs[aid] = {p: bridge.subscribe(aid, p) for p in wl.agents[aid]}
        target = _run_agent_outer if n3 else _run_threaded_agent
        threads = []
        for aid in agents:
            args = (aid, wl.agents[aid], sysq, spec, params, stats, stop, cfg["poll_s"])
            kwargs = {
                "gate": gate,
                "max_inflight": max_inflight,
                "bridge": bridge,
                "subs": subs.get(aid) if bridge is not None else None,
            }
            target_fn = profiling.wrap_thread_target(target) if n3 else target
            threads.append(threading.Thread(target=target_fn, args=args, kwargs=kwargs, daemon=True))

        def on_term(*_a: object) -> None:
            stop.set()

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_term)

        def periodic() -> None:
            while not stop.is_set():
                time.sleep(3.0)
                try:
                    _atomic_dump(cfg, stats, n3=n3)
                except Exception:  # noqa: BLE001, S110
                    pass

        dumper = threading.Thread(
            target=(profiling.wrap_thread_target(periodic) if n3 else periodic), daemon=True
        )
        dumper.start()
        if n3:
            with profiling.region("dispatch", "startup_import"):
                for th in threads:
                    th.start()
        _wait_until(cfg["t0"])
        cfg["_extra"] = {
            "late_start_s": max(0.0, time.time() - cfg["t0"]),
            "n_agents": len(agents),
            "readiness": bridge.hub.snapshot() if bridge is not None else {"scan_errors": 0},
            "elastic": {"errors": 0, "lock_retries": 0},
            "dump_errors": [],
        }
        if not n3:
            for th in threads:
                th.start()
        elif gate is not None:
            gate.set()
        while not stop.is_set():
            time.sleep(0.05)
        stop.set()
        if n3:
            for th in threads:
                th.join(timeout=30)
            if bridge is not None:
                bridge.close()
            dumper.join(timeout=10)
            cfg["_extra"]["readiness"] = bridge.hub.snapshot() if bridge is not None else {"scan_errors": 0}
        _atomic_dump(cfg, stats, n3=n3, finalize_n3=n3)


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
