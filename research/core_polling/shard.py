"""Candidate Stage-A shard: ReadinessHub + ElasticScheduler.

The frozen producer, workload, oracle, cell driver, and analyzer remain in
``research.v1_scale``. This module adapts only candidate shard execution and
keeps the base Stats/claim-record/output shapes required by ``analyze_cell``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

from research.v1_scale import shard as base_shard
from research.v1_scale.queues import LOCK_STATS, _patch_mailbox
from research.v1_scale.workload import Params, build, output_of

from mansio_v1 import profiling
from mansio_v1.direct_readiness import DirectReadiness
from mansio_v1.elastic import ElasticScheduler
from mansio_v1.readiness import ReadinessHub
from mansio_v1.scheduler import AgentSpec, MailboxQueue, Task


def _atomic_json(path: Path, value: dict[str, Any], *, durable: bool) -> None:
    """Serialize complete snapshots; unique temps cannot be parsed as output."""
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{time.time_ns()}")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(value, handle, separators=(",", ":"), allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if durable:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _snapshot(cfg: dict, stats: base_shard.Stats, *, finalize_n3: bool = False) -> dict[str, Any]:
    """Copy mutable stats under their lock before any file serialization."""
    proc = base_shard.proc_info()
    proc_ns = int((proc["utime"] + proc["stime"]) * 1_000_000_000)
    if finalize_n3 and profiling.is_enabled():
        profiling.finish_process_region(proc_ns)
    with stats.lock:
        current_threads = proc["threads"]
        peak_threads = max(int(cfg["_extra"].get("threads_max", 0)), current_threads)
        cfg["_extra"]["threads_max"] = peak_threads
        proc["threads_current"] = current_threads
        # Base analyze_cell reads proc.threads as its per-shard maximum. Keep
        # that field compatible and expose the final current count separately.
        proc["threads"] = peak_threads
        hist = {key: value.dump() for key, value in stats.h.items()}
        claims = copy.deepcopy(stats.claims)
        errors = dict(stats.errors)
        polls = stats.polls
        extra = copy.deepcopy(cfg["_extra"])
        if finalize_n3 and profiling.is_enabled():
            extra["n3_profile"] = profiling.snapshot(process_ended_ns=proc_ns)
        elif profiling.is_enabled():
            extra["n3_profile"] = profiling.snapshot()
    return {
        "role": cfg["role"],
        "shard": cfg.get("shard"),
        "pid": os.getpid(),
        "hist": hist,
        "claims": claims,
        "errors": errors,
        "polls": polls,
        "lock": LOCK_STATS.snapshot(),
        "proc": proc,
        "extra": extra,
    }


def dump(cfg: dict, stats: base_shard.Stats, *, durable: bool = False, finalize_n3: bool = False) -> None:
    _atomic_json(Path(cfg["out"]), _snapshot(cfg, stats, finalize_n3=finalize_n3), durable=durable)


class DumpWorker:
    """One serialized periodic writer; final dump waits for it before writing."""

    def __init__(self, cfg: dict, stats: base_shard.Stats, interval_s: float = 3.0) -> None:
        self.cfg = cfg
        self.stats = stats
        self.interval_s = interval_s
        self.stop_event = threading.Event()
        self.errors: list[BaseException] = []
        self.thread = threading.Thread(
            target=(profiling.wrap_thread_target(self._run) if profiling.is_enabled() else self._run),
            name="mansio-candidate-dump",
            daemon=True,
        )

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        with profiling.region("dispatch"):
            while not self.stop_event.wait(self.interval_s):
                try:
                    with profiling.region("dispatch", "dump_serialization"):
                        dump(self.cfg, self.stats, durable=True)
                except BaseException as exc:  # noqa: BLE001 - preserved in final output
                    self.errors.append(exc)
                    self.stats.err("dump:" + type(exc).__name__)
                    return

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join()
        if self.errors:
            self.stats.err("dump_worker_stopped")


class ShardQueue(MailboxQueue):
    """Instrument public queue calls without changing receipts or SQL paths."""

    def __init__(
        self,
        cfg: dict,
        stats: base_shard.Stats,
        *,
        local_write_admission: bool = False,
    ) -> None:
        super().__init__(
            Path(cfg["db"]),
            lease_ms=cfg["lease_ms"],
            local_write_admission=local_write_admission,
        )
        self.cfg = cfg
        self.stats = stats
        self.records: dict[tuple[str, int], list] = {}
        self.connection_threads: set[int] = set()
        self.closed_connection_threads: set[int] = set()
        log_path = Path(cfg["out"][: -len(".out.json")] + ".claims.jsonl")
        self.claim_log = log_path.open("a", encoding="utf-8")

    def _mbox(self):
        existed = hasattr(self._local, "mbox")
        box = super()._mbox()
        if not existed:
            with self.stats.lock:
                self.connection_threads.add(threading.get_ident())
                self.cfg["_extra"]["queue_connection_threads"] = len(
                    self.connection_threads
                )
        return box

    def close_thread(self) -> None:
        existed = hasattr(self._local, "mbox")
        try:
            super().close_thread()
        finally:
            if existed:
                with self.stats.lock:
                    self.closed_connection_threads.add(threading.get_ident())
                    self.cfg["_extra"]["queue_connections_closed"] = len(
                        self.closed_connection_threads
                    )

    def close(self) -> None:
        self.claim_log.close()

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        with profiling.region("dispatch"):
            started = time.perf_counter()
            try:
                task = super().claim(agent_id, project_id)
            except Exception as exc:
                with profiling.region("recovery"):
                    self.stats.err("claim:" + type(exc).__name__)
                raise
            elapsed = time.perf_counter() - started
            returned = time.time()
            with self.stats.lock:
                self.stats.polls += 1
                if task is None:
                    self.stats.h["claim_empty"].add(elapsed)
                    return None
                self.stats.h["claim_hit"].add(elapsed)
                assert task.claim is not None
                record = [
                    task.id,
                    agent_id,
                    task.claim.attempt,
                    task.claim.fence,
                    returned,
                    None,
                    None,
                    "none",
                ]
                self.records[task.id, task.claim.fence] = record
                self.stats.claims.append(record)
                line = json.dumps(
                    [task.id, agent_id, task.claim.attempt, task.claim.fence, returned]
                ) + "\n"
                self.claim_log.write(line)
                self.claim_log.flush()
                if self.cfg.get("claim_log_fsync", False):
                    os.fsync(self.claim_log.fileno())
            return task

    def result_of(self, task_id: str) -> str | None:
        with profiling.region("dependency"):
            started = time.perf_counter()
            try:
                row = self._mbox().get(task_id)
                result = row.result if row is not None and row.status == "acked" else None
            except Exception as exc:
                with profiling.region("recovery"):
                    self.stats.err("fetch:" + type(exc).__name__)
                raise
            with self.stats.lock:
                self.stats.h["dep_fetch"].add(time.perf_counter() - started)
            return result

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        started = time.perf_counter()
        ack_started = time.time()
        status = "error"
        error: Exception | None = None
        try:
            with profiling.region("txn"):
                super().done(agent_id, task_id, outcome, fence=fence, claim=claim)
            status = "ok"
        except PermissionError as exc:
            status = "stale"
            error = exc
            raise
        except Exception as exc:
            error = exc
            raise
        finally:
            ended = time.time()
            with self.stats.lock:
                self.stats.h["done"].add(time.perf_counter() - started)
                key = (task_id, claim.fence if claim is not None else -1)
                record = self.records.get(key)
                if record is not None:
                    record[5] = ack_started
                    record[6] = ended
                    record[7] = status
                if error is not None and status != "stale":
                    key_error = "done:" + type(error).__name__
                    self.stats.errors[key_error] = self.stats.errors.get(key_error, 0) + 1

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        status = "released"
        try:
            with profiling.region("txn"):
                super().release(agent_id, task_id, fence=fence, claim=claim)
        except PermissionError:
            status = "stale_release"
            raise
        finally:
            with self.stats.lock:
                key = (task_id, claim.fence if claim is not None else -1)
                record = self.records.get(key)
                if record is not None:
                    record[7] = status
                self.cfg["_extra"]["releases"] = self.cfg["_extra"].get("releases", 0) + 1


def _arm(cfg: dict) -> dict[str, Any]:
    arm = cfg.get("arm")
    if not isinstance(arm, dict):
        raise TypeError("candidate shard requires cfg['arm'] from ArmConfig")
    if int(arm["db_workers"]) < 1 or int(arm["work_workers"]) < 1:
        raise ValueError("candidate worker bounds must be positive")
    return arm


def initial_extra(cfg: dict, arm: dict, coverage: dict) -> dict:
    """Complete periodic-snapshot metrics shape before the final shutdown dump.

    A SIGKILLed shard can only leave its last periodic dump; keep the required
    keys present with zero-error placeholders until the final dump overwrites
    readiness/elastic counters.
    """
    return dict(
        cfg.get("_extra", {}),
        arm=copy.deepcopy(arm),
        db_workers=arm["db_workers"],
        work_workers=arm["work_workers"],
        max_inflight=int(arm.get("max_inflight", 128)),
        sync_work=bool(arm.get("sync_work", False)),
        queue_connection_threads=0,
        queue_connections_closed=0,
        threads_max=0,
        dependency_coverage=coverage,
        readiness={"scan_errors": 0},
        elastic={"errors": 0, "lock_retries": 0},
        dump_errors=[],
    )


_LAST_STATS: base_shard.Stats | None = None


async def run_candidate(cfg: dict, *, final_dump: bool = True) -> None:
    """Run one candidate until SIGTERM/SIGINT, then dump after pool cleanup."""
    arm = _arm(cfg)
    _patch_mailbox()
    params = Params(**cfg["params"])
    workload = build(params)
    specs = workload.spec()
    coverage = {
        "same_project_edges": 0,
        "cross_project_edges": 0,
        "mixed_dependency_tasks": 0,
        "intra_only_tasks": 0,
        "inter_only_tasks": 0,
    }
    for spec in workload.tasks:
        kinds = {
            "same" if specs[dep].project == spec.project else "cross"
            for dep in spec.deps
        }
        coverage["same_project_edges"] += sum(
            specs[dep].project == spec.project
            for dep in spec.deps
        )
        coverage["cross_project_edges"] += sum(
            specs[dep].project != spec.project
            for dep in spec.deps
        )
        coverage["mixed_dependency_tasks"] += len(kinds) > 1
        coverage["intra_only_tasks"] += bool(spec.deps) and kinds == {"same"}
        coverage["inter_only_tasks"] += bool(spec.deps) and kinds == {"cross"}
    global _LAST_STATS
    stats = base_shard.Stats()
    _LAST_STATS = stats
    stats.claim_log = None  # ShardQueue owns the serialized durable log.
    queue = ShardQueue(
        cfg, stats, local_write_admission=bool(arm.get("local_write_admission", False))
    )
    cfg["_extra"] = initial_extra(cfg, arm, coverage)
    if bool(arm.get("readiness", True)):
        readiness: object = ReadinessHub(
            Path(cfg["db"]),
            min_interval_s=float(arm["readiness_min_interval_s"]),
            max_interval_s=float(arm["readiness_max_interval_s"]),
            page_size=64,
            max_scan_rows_per_project=256,
            max_projects_per_scan=128,
            max_hints_per_scan=256,
            local_write_admission=bool(arm.get("local_write_admission", False)),
        )
    else:
        readiness = DirectReadiness(poll_s=float(cfg.get("poll_s", 0.02)))
    scheduler: ElasticScheduler

    if arm.get("sync_work", False):

        def fn(task: Task) -> str:
            spec = specs[task.id]
            fetched = [scheduler.db_blocking(queue.result_of, dep) for dep in task.requires]
            bad = any(value is None for value in fetched)
            time.sleep(spec.work_s)
            return "BAD_DEP" if bad else output_of(
                task.id,
                params.seed,
                spec.stage,
                list(zip(task.requires, (value or "" for value in fetched))),
            )

    else:

        async def fn(task: Task) -> str:
            spec = specs[task.id]
            fetched = await asyncio.gather(
                *(scheduler.db(queue.result_of, dep) for dep in task.requires)
            )
            bad = any(value is None for value in fetched)
            await asyncio.sleep(spec.work_s)
            return "BAD_DEP" if bad else output_of(
                task.id,
                params.seed,
                spec.stage,
                list(zip(task.requires, (value or "" for value in fetched))),
            )

    agents = [
        AgentSpec(aid, workload.agents[aid], fn) for aid in cfg["agents"]
    ]
    scheduler = ElasticScheduler(
        queue,
        agents,
        readiness,
        db_workers=int(arm["db_workers"]),
        work_workers=int(arm["work_workers"]),
        max_inflight=int(arm.get("max_inflight", 128)),
    )
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def request_stop() -> None:
        stop.set()
        scheduler.request_stop()

    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, request_stop)
    dumper = DumpWorker(cfg, stats)
    sampler_stop = asyncio.Event()

    async def sample_threads() -> None:
        while not sampler_stop.is_set():
            current = threading.active_count()
            with stats.lock:
                cfg["_extra"]["threads_max"] = max(
                    int(cfg["_extra"].get("threads_max", 0)), current
                )
                cfg["_extra"]["readiness"] = readiness.snapshot()
                cfg["_extra"]["elastic"] = scheduler.stats.snapshot()
                cfg["_extra"]["dump_errors"] = [repr(error) for error in dumper.errors]
            if current > 32:
                stats.err("resource:threads_over_32")
                request_stop()
                return
            try:
                await asyncio.wait_for(sampler_stop.wait(), timeout=0.1)
            except TimeoutError:
                pass

    sampler = asyncio.create_task(sample_threads())
    run_error: BaseException | None = None
    run_task: asyncio.Task | None = None
    stop_task: asyncio.Task | None = None
    try:
        delay = float(cfg["t0"]) - time.time()
        if delay > 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
        cfg["_extra"]["late_start_s"] = max(0.0, time.time() - float(cfg["t0"]))
        cfg["_extra"]["n_agents"] = len(cfg["agents"])
        dumper.start()
        if not stop.is_set():
            run_task = asyncio.create_task(scheduler.run(timeout_s=None))
            stop_task = asyncio.create_task(stop.wait())
            done, _ = await asyncio.wait(
                {run_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if run_task in done:
                # Propagate infrastructure failure; an unexpected clean return
                # before the parent's drain/SIGTERM is also invalid evidence.
                await run_task
                if not stop.is_set():
                    raise RuntimeError("candidate scheduler exited before parent stop")
            else:
                await run_task
    except asyncio.CancelledError:
        # External cancellation is a harness lifecycle event, not a product
        # failure. Cleanup still finishes before the cancellation propagates.
        raise
    except BaseException as exc:  # noqa: BLE001 - final evidence then non-zero exit
        run_error = exc
        stats.err("scheduler:" + type(exc).__name__)
    finally:
        request_stop()
        if stop_task is not None:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
        if run_task is not None:
            await asyncio.gather(run_task, return_exceptions=True)
        sampler_stop.set()
        await sampler
        if dumper.thread.ident is not None:
            dumper.stop()
        cfg["_extra"]["readiness"] = readiness.snapshot()
        cfg["_extra"]["elastic"] = scheduler.stats.snapshot()
        cfg["_extra"]["dump_errors"] = [repr(error) for error in dumper.errors]
        try:
            if final_dump:
                dump(cfg, stats, durable=True)
        finally:
            queue.close()
            for signum in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(signum)
    if run_error is not None:
        raise run_error


def main(cfg_path: str) -> None:
    with open(cfg_path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    if cfg.get("role") != "shard":
        raise ValueError("research.core_polling.shard runs only role=shard")
    n3 = os.environ.get("MANSIO_N3_PROFILE") == "1"
    if n3:
        profiling.enable()
        profiling.reset(include_startup=True)
        pre_root = profiling.process_cpu_ns()
        profiling.attribute_cpu(
            "dispatch", max(0, pre_root - profiling.MODULE_ENTRY_CPU_NS), "startup_import"
        )
        with profiling.region("dispatch", process=True, started_ns=pre_root):
            asyncio.run(run_candidate(cfg, final_dump=False))
            assert _LAST_STATS is not None
            dump(cfg, _LAST_STATS, durable=True, finalize_n3=True)
    else:
        asyncio.run(run_candidate(cfg))


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
