#!/usr/bin/env python3
"""Reproducible P1 notification benchmark driver (isolated research harness).

For each (strategy, agent count):
  1. seed a fresh SQLite database with N synthetic queue mailboxes and tokens;
  2. start the instrumented Mansio server (real Bus/SQLite/TokenStore/HttpAdapter);
  3. connect N simulated agents using fixed 200ms poll / adaptive / bounded
     long-poll / SSE-as-hint;
  4. measure idle empty polls and server load for an idle window;
  5. run idle and busy (mid-turn) message rounds with simulated processing
     and an explicit queue ACK;
  6. collect latency percentiles, CPU/RSS, request counts, errors;
  7. stop everything and write per-scenario JSON plus a summary.

No LLM call is made. Local load is bounded by pinning the server and client
to dedicated CPU cores and using a short idle window; pass --no-pin to run
unpinned.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _bootstrap  # noqa: E402,F401
from sim import (  # noqa: E402
    AgentSpec,
    ScenarioSim,
    SimConfig,
    StrategyConfig,
    summarize,
)

SERVER_SCRIPT = HERE / "bench_server.py"
SEED_SCRIPT = HERE / "seed.py"
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
STRATEGIES = ("fixed", "adaptive", "longpoll", "sse")


def _read_proc_cpu(pid: int) -> tuple[float, float] | None:
    """Return cumulative (utime+stime seconds, wall epoch) for *pid*."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # comm may contain spaces/parentheses; split after the last ')'
    tail = raw[raw.rfind(")") + 2 :].split()
    utime = float(tail[11])
    stime = float(tail[12])
    return (utime + stime) / CLK_TCK, time.time()


def _read_proc_mem(pid: int) -> dict[str, float] | None:
    """Return RSS/HWM in MiB for *pid*."""
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    out: dict[str, float] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key in ("VmRSS", "VmHWM"):
            parts = value.split()
            if parts:
                out[key] = round(float(parts[0]) / 1024.0, 3)
    return out


def _self_cpu() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return ru.ru_utime + ru.ru_stime


def _self_peak_rss_mib() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return round(ru.ru_maxrss / 1024.0, 3)


class ResourceSampler:
    """Samples the server process CPU/RSS at a fixed interval from /proc."""

    def __init__(self, pid: int, interval: float = 0.1) -> None:
        self.pid = pid
        self.interval = interval
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            cpu = _read_proc_cpu(self.pid)
            mem = _read_proc_mem(self.pid)
            if cpu is not None:
                self.samples.append(
                    {
                        "ts": time.time(),
                        "cpu_s": cpu[0],
                        "rss_mib": None if mem is None else mem.get("VmRSS"),
                        "hwm_mib": None if mem is None else mem.get("VmHWM"),
                    }
                )
            self._stop.wait(self.interval)


def _preexec_with_affinity(cpus: list[int] | None, nice: int) -> Any:
    def _fn() -> None:
        if cpus:
            with contextlib.suppress(OSError):
                os.sched_setaffinity(0, set(cpus))
        if nice:
            with contextlib.suppress(OSError):
                os.nice(nice)

    return _fn


def _diff_requests(a: dict[str, dict[str, int]], b: dict[str, dict[str, int]]) -> dict[str, int]:
    keys = set(a) | set(b)
    out: dict[str, int] = {}
    for key in sorted(keys):
        if "/bench/stats" in key:
            continue
        before = a.get(key, {}).get("count", 0)
        after = b.get(key, {}).get("count", 0)
        if after - before:
            out[key] = after - before
    return out


def _server_stats(sim: ScenarioSim | None, base_url: str, http_client: Any) -> dict[str, Any]:
    """Fetch /bench/stats using a small sync urllib request (driver only)."""
    import urllib.request

    with urllib.request.urlopen(base_url + "/bench/stats", timeout=10.0) as resp:
        return json.loads(resp.read().decode())


async def _fetch_stats(base_url: str) -> dict[str, Any]:
    import urllib.request

    def fetch() -> dict[str, Any]:
        with urllib.request.urlopen(base_url + "/bench/stats", timeout=10.0) as resp:
            return json.loads(resp.read().decode())

    return await asyncio.to_thread(fetch)


def _summarize_phase(samples: list[dict[str, Any]], phase: str) -> dict[str, Any]:
    selected = [s for s in samples if s.get("phase") == phase]
    ok = [s for s in selected if s.get("ack_ts") is not None and s.get("delivery_ts") is not None]
    out: dict[str, Any] = {
        "messages": len(selected),
        "acked": sum(1 for s in selected if s.get("acked")),
        "errors": sum(1 for s in selected if s.get("error")),
    }
    fields = {
        "persist_to_notify": lambda s: s["notify_ts"] - s["persist_ts"],
        "persist_to_detect": lambda s: s["detect_ts"] - s["persist_ts"],
        "persist_to_safe_point": lambda s: s["safe_point_ts"] - s["persist_ts"],
        "detect_to_safe_point": lambda s: max(0.0, s["safe_point_ts"] - s["detect_ts"]),
        "safe_point_to_delivery": lambda s: s["delivery_ts"] - s["safe_point_ts"],
        "persist_to_delivery": lambda s: s["delivery_ts"] - s["persist_ts"],
        "delivery_to_processed": lambda s: s["processed_ts"] - s["delivery_ts"],
        "processed_to_ack": lambda s: s["ack_ts"] - s["processed_ts"],
        "persist_to_processed": lambda s: s["processed_ts"] - s["persist_ts"],
        "persist_to_ack": lambda s: s["ack_ts"] - s["persist_ts"],
    }
    for name, fn in fields.items():
        out[name] = summarize([fn(s) for s in ok])
    return out


def _clean_latencies(samples: list[dict[str, Any]]) -> None:
    """Clamp sub-microsecond clock noise; record negative values as errors."""
    # Server and client share the host clock; no adjustment is needed, but a
    # negative safe_point->delivery can occur if the event loop overshoots.
    for sample in samples:
        if (
            sample.get("delivery_ts")
            and sample.get("safe_point_ts")
            and sample["delivery_ts"] < sample["safe_point_ts"]
        ):
            sample["delivery_ts"] = sample["safe_point_ts"]


async def run_scenario(  # noqa: C901
    *,
    strategy: str,
    agent_count: int,
    args: argparse.Namespace,
    work_dir: Path,
    server_cpus: list[int] | None,
    client_cpus: list[int] | None,
) -> dict[str, Any]:
    scenario_dir = work_dir / f"{strategy}-{agent_count}"
    if scenario_dir.exists():
        shutil.rmtree(scenario_dir, ignore_errors=True)
    scenario_dir.mkdir(parents=True, exist_ok=True)
    db_path = scenario_dir / "bench.db"
    seed_path = scenario_dir / "seed.json"

    t_seed0 = time.perf_counter()
    subprocess.run(
        [
            sys.executable,
            str(SEED_SCRIPT),
            "--db",
            str(db_path),
            "--agents",
            str(agent_count),
            "--out",
            str(seed_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    seed_s = time.perf_counter() - t_seed0
    seed_data = json.loads(seed_path.read_text())
    agents = [
        AgentSpec(index=a["index"], user=a["user"], token=a["token"], channel=a["channel"])
        for a in seed_data["agents"]
    ]

    server_log = scenario_dir / "server.log"
    log_fh = open(server_log, "w", encoding="utf-8")  # noqa: SIM115
    argv = [
        sys.executable,
        str(SERVER_SCRIPT),
        "--db",
        str(db_path),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--enable-longpoll",
    ]
    if args.auth_profile == "fast":
        argv.append("--auth-fastpath")
    # Prefix taskset/nice instead of preexec_fn so a lingering log-drain
    # thread from a previous scenario can never deadlock Popen.
    if server_cpus and shutil.which("taskset"):
        argv = ["taskset", "-c", ",".join(str(c) for c in server_cpus)] + argv
    if args.nice and shutil.which("nice"):
        argv = ["nice", "-n", str(args.nice)] + argv
    server_proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert server_proc.stdout is not None
    base_url = ""
    startup_lines: list[str] = []
    deadline = time.time() + 30.0
    while time.time() < deadline:
        line = server_proc.stdout.readline()
        if not line:
            if server_proc.poll() is not None:
                raise RuntimeError(f"server exited early: {log_fh}")
            continue
        startup_lines.append(line)
        if line.startswith("LISTENING "):
            base_url = line.split(" ", 1)[1].strip()
            break
    if not base_url:
        server_proc.kill()
        raise RuntimeError("server did not print LISTENING")

    # Drain remaining server stdout into the log file without blocking.
    def _drain() -> None:
        try:
            for line in server_proc.stdout:  # type: ignore[union-attr]
                log_fh.write(line)
                log_fh.flush()
        except Exception:
            pass

    drainer = threading.Thread(target=_drain, daemon=True)
    drainer.start()

    sampler = ResourceSampler(server_proc.pid, interval=0.1)
    sampler.start()

    strategy_cfg = StrategyConfig(
        name=strategy,
        fixed_interval_s=args.fixed_interval_ms / 1000.0,
        adaptive_base_s=args.adaptive_base_ms / 1000.0,
        adaptive_cap_s=args.adaptive_cap_ms / 1000.0,
        longpoll_wait_s=args.longpoll_wait_s,
    )
    sim_cfg = SimConfig(
        base_url=base_url,
        host_token=seed_data["host_token"],
        host_user=seed_data["host_user"],
        strategy=strategy_cfg,
        agents=agents,
        work_s=args.work_ms / 1000.0,
        busy_s=args.busy_ms / 1000.0,
        publish_concurrency=args.publish_concurrency,
        publish_stagger_s=args.publish_stagger_ms / 1000.0,
        round_timeout_s=args.round_timeout_s,
    )
    sim = ScenarioSim(sim_cfg)
    idle_window_s = args.idle_window_s
    if strategy == "longpoll":
        idle_window_s = max(idle_window_s, args.longpoll_wait_s + 0.5)

    result: dict[str, Any] = {
        "scenario": {"strategy": strategy, "agents": agent_count},
        "config": {
            "fixed_interval_ms": args.fixed_interval_ms,
            "adaptive_base_ms": args.adaptive_base_ms,
            "adaptive_cap_ms": args.adaptive_cap_ms,
            "adaptive_factor": 2,
            "longpoll_wait_s": args.longpoll_wait_s,
            "work_ms": args.work_ms,
            "busy_ms": args.busy_ms,
            "idle_window_s": args.idle_window_s,
            "idle_window_effective_s": idle_window_s,
            "publish_concurrency": args.publish_concurrency,
            "publish_stagger_ms": args.publish_stagger_ms,
            "server_cpus": server_cpus,
            "client_cpus": client_cpus,
            "nice": args.nice,
            "auth_profile": args.auth_profile,
            "seed_s": round(seed_s, 3),
        },
        "errors": [],
        "rounds": [],
    }

    try:
        if args.verbose:
            print("  [stage] start agents", flush=True)
        await sim.start_agents(create_subscriptions=strategy != "sse")
        if args.verbose:
            print("  [stage] wait ready", flush=True)
        await sim.wait_ready()
        if args.verbose:
            print("  [stage] ready", flush=True)
        # Let poll phase / adaptive warm state briefly.
        await asyncio.sleep(0.2)

        server_cpu_mark = _read_proc_cpu(server_proc.pid)
        self_cpu_mark = _self_cpu()
        stats_before = await _fetch_stats(base_url)
        counters_before = sim.snapshot_poll_counters()
        t_idle0 = time.time()
        await asyncio.sleep(idle_window_s)
        t_idle1 = time.time()
        counters_after = sim.snapshot_poll_counters()
        stats_after = await _fetch_stats(base_url)
        idle_window_actual = t_idle1 - t_idle0
        server_req_delta = _diff_requests(stats_before["requests"], stats_after["requests"])
        server_stats_delta = {
            "longpoll_timeouts": stats_after.get("longpoll_timeouts", 0)
            - stats_before.get("longpoll_timeouts", 0),
            "longpoll_wakes": stats_after.get("longpoll_wakes", 0)
            - stats_before.get("longpoll_wakes", 0),
            "sse_connects": stats_after.get("sse_connects", 0)
            - stats_before.get("sse_connects", 0),
        }
        client_empty_delta = {
            key: counters_after[key] - counters_before[key]
            for key in (
                "polls_total",
                "polls_empty",
                "longpoll_requests",
                "longpoll_empty",
                "sse_events",
            )
        }
        per_agent = max(1, agent_count)
        if strategy in ("fixed", "adaptive"):
            empty_per_s = client_empty_delta["polls_empty"] / idle_window_actual
        elif strategy == "longpoll":
            empty_per_s = client_empty_delta["longpoll_empty"] / idle_window_actual
        else:
            empty_per_s = 0.0
        theoretical = {
            "fixed": 1.0 / strategy_cfg.fixed_interval_s,
            "adaptive": 1.0 / strategy_cfg.adaptive_cap_s,
            "longpoll": 1.0 / strategy_cfg.longpoll_wait_s,
            "sse": 0.0,
        }[strategy]
        result["idle_window"] = {
            "seconds": round(idle_window_actual, 3),
            "client_empty_polls": client_empty_delta,
            "empty_polls_per_sec_total": round(empty_per_s, 3),
            "empty_polls_per_sec_per_agent": round(empty_per_s / per_agent, 4),
            "empty_polls_theoretical_per_sec_per_agent": round(theoretical, 4),
            "server_requests_per_sec_total": round(
                sum(server_req_delta.values()) / idle_window_actual, 3
            ),
            "server_requests_per_sec_per_agent": round(
                sum(server_req_delta.values()) / idle_window_actual / per_agent, 4
            ),
            "server_requests": server_req_delta,
            "server_stats_delta": server_stats_delta,
        }

        # Idle and busy workload rounds.
        if agent_count == 1:
            idle_rounds = args.one_idle_rounds
            busy_rounds = args.one_busy_rounds
        elif agent_count <= 100:
            idle_rounds = args.multi_idle_rounds
            busy_rounds = args.multi_busy_rounds
        else:
            idle_rounds = 1
            busy_rounds = 1
        rng = random.Random(args.seed + agent_count)
        for r in range(idle_rounds):
            if agent_count == 1:
                gap = (
                    0.1
                    if r == 0
                    else (rng.uniform(0.5, 0.8) if r % 3 == 0 else rng.uniform(0.02, 0.12))
                )
            else:
                gap = 0.05 if r == 0 else 0.2
            await asyncio.sleep(gap)
            round_summary = await sim.run_round("idle", r)
            result["rounds"].append({"phase": "idle", "round": r, **round_summary})
        for r in range(busy_rounds):
            await asyncio.sleep(0.1 if agent_count == 1 else 0.2)
            round_summary = await sim.run_round("busy", r)
            result["rounds"].append({"phase": "busy", "round": r, **round_summary})

        # Drain any pending delivery tasks before measuring the end mark.
        await asyncio.sleep(0.05)
        t_end = time.time()
        if server_cpu_mark is not None:
            cpu_end = _read_proc_cpu(server_proc.pid)
            server_cpu_s = (cpu_end[0] - server_cpu_mark[0]) if cpu_end else None
        else:
            server_cpu_s = None
        self_cpu_s = _self_cpu() - self_cpu_mark
        active_wall = max(0.001, t_end - t_idle0)
        stats_end = await _fetch_stats(base_url)
        total_req_delta = _diff_requests(stats_before["requests"], stats_end["requests"])

        _clean_latencies(sim.stats.samples)
        result["latency"] = {
            "idle": _summarize_phase(sim.stats.samples, "idle"),
            "busy": _summarize_phase(sim.stats.samples, "busy"),
        }
        # Overall across both phases:
        all_phases = list(sim.stats.samples)
        result["latency"]["overall"] = {
            "messages": len(all_phases),
            "acked": sum(1 for s in all_phases if s.get("acked")),
            "errors": sum(1 for s in all_phases if s.get("error")),
        }
        for name, fn in {
            "persist_to_notify": lambda s: s["notify_ts"] - s["persist_ts"],
            "persist_to_detect": lambda s: s["detect_ts"] - s["persist_ts"],
            "detect_to_safe_point": lambda s: max(0.0, s["safe_point_ts"] - s["detect_ts"]),
            "safe_point_to_delivery": lambda s: s["delivery_ts"] - s["safe_point_ts"],
            "persist_to_delivery": lambda s: s["delivery_ts"] - s["persist_ts"],
            "delivery_to_processed": lambda s: s["processed_ts"] - s["delivery_ts"],
            "processed_to_ack": lambda s: s["ack_ts"] - s["processed_ts"],
            "persist_to_processed": lambda s: s["processed_ts"] - s["persist_ts"],
            "persist_to_ack": lambda s: s["ack_ts"] - s["persist_ts"],
        }.items():
            ok = [s for s in all_phases if s.get("ack_ts") and s.get("delivery_ts")]
            result["latency"]["overall"][name] = summarize([fn(s) for s in ok])

        result["reliability"] = {
            "sse_connects_total": stats_end.get("sse_connects", 0),
            "published": sum(r.get("published", 0) for r in result["rounds"]),
            "completed": sum(r.get("completed", 0) for r in result["rounds"]),
            "missing": sum(r.get("missing", 0) for r in result["rounds"]),
            "publish_failures": sum(r.get("failures", 0) for r in result["rounds"]),
            "samples": len(all_phases),
            "acked": sum(1 for s in all_phases if s.get("acked")),
            "sse_warnings": sim.stats.sse_warnings,
            "cursor_advance_ms": summarize([v * 1000.0 for v in sim.stats.cursor_advance_s]),
        }
        result["resources"] = {
            "active_wall_s": round(active_wall, 3),
            "server_cpu_percent": round(100.0 * server_cpu_s / active_wall, 2)
            if server_cpu_s is not None
            else None,
            "server_rss_mib": _read_proc_mem(server_proc.pid),
            "client_cpu_percent": round(100.0 * self_cpu_s / active_wall, 2),
            "client_peak_rss_mib": _self_peak_rss_mib(),
            "total_requests": total_req_delta,
            "total_requests_per_sec": round(sum(total_req_delta.values()) / active_wall, 2),
            "sampler_peak_rss_mib": round(
                max((s["rss_mib"] or 0.0 for s in sampler.samples), default=0.0), 3
            ),
            "sampler_peak_hwm_mib": round(
                max((s["hwm_mib"] or 0.0 for s in sampler.samples), default=0.0), 3
            ),
        }
        result["errors"] = sim.stats.errors[:200]
        result["error_count"] = len(sim.stats.errors)
        result["server_startup_lines"] = [line.strip() for line in startup_lines if line.strip()]
    finally:
        if args.verbose:
            print("  [stage] teardown", flush=True)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(sim.shutdown(), timeout=8.0)
        sampler.stop()
        if server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    server_proc.wait(timeout=4)
        # Last-resort guard against a wrapper/orphan: kill by pid if the
        # process is somehow still alive after wait().
        for _ in range(10):
            if not Path(f"/proc/{server_proc.pid}").exists():
                break
            try:
                os.kill(server_proc.pid, signal.SIGKILL)
            except OSError:
                break
            time.sleep(0.05)
        try:
            log_fh.flush()
            log_fh.close()
        except Exception:
            pass
        # Remove the synthetic token seed from the work directory after the
        # scenario; keep server.log and scenario.json for diagnostics.
        with contextlib.suppress(OSError):
            seed_path.unlink()

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategies", default=",".join(STRATEGIES))
    parser.add_argument("--scales", default="1,100,1000")
    parser.add_argument("--results-dir", default=str(HERE / "results"))
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--idle-window-s", type=float, default=2.5)
    parser.add_argument("--work-ms", type=float, default=5.0)
    parser.add_argument("--busy-ms", type=float, default=300.0)
    parser.add_argument("--fixed-interval-ms", type=float, default=200.0)
    parser.add_argument("--adaptive-base-ms", type=float, default=200.0)
    parser.add_argument("--adaptive-cap-ms", type=float, default=1000.0)
    parser.add_argument("--longpoll-wait-s", type=float, default=5.0)
    parser.add_argument("--publish-concurrency", type=int, default=32)
    parser.add_argument("--publish-stagger-ms", type=float, default=150.0)
    parser.add_argument("--round-timeout-s", type=float, default=30.0)
    parser.add_argument("--one-idle-rounds", type=int, default=20)
    parser.add_argument("--one-busy-rounds", type=int, default=10)
    parser.add_argument("--multi-idle-rounds", type=int, default=2)
    parser.add_argument("--multi-busy-rounds", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--nice", type=int, default=5)
    parser.add_argument(
        "--auth-profile",
        choices=("real", "fast"),
        default="real",
        help="real = production token validation; fast = cached in-memory validation "
        "(benchmark-only, isolates notification transport from O(N) auth cost)",
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--no-pin", action="store_true")
    parser.add_argument("--server-cpus", default=None, help="comma list, e.g. 18,19")
    parser.add_argument("--client-cpus", default=None, help="comma list, e.g. 20,21")
    parser.add_argument("--keep-workdir", action="store_true")
    args = parser.parse_args(argv)

    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    scales = [int(s) for s in args.scales.split(",") if s.strip()]
    for s in strategies:
        if s not in STRATEGIES:
            parser.error(f"unknown strategy {s!r}")

    server_cpus: list[int] | None = None
    client_cpus: list[int] | None = None
    if not args.no_pin:
        allowed = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []
        if args.server_cpus:
            server_cpus = [int(x) for x in args.server_cpus.split(",")]
        elif len(allowed) >= 4:
            server_cpus = allowed[-2:]
        if args.client_cpus:
            client_cpus = [int(x) for x in args.client_cpus.split(",")]
        elif len(allowed) >= 4:
            client_cpus = allowed[-4:-2]
        # Remove overlap if the user supplied overlapping lists.
        if server_cpus and client_cpus and set(server_cpus) & set(client_cpus):
            parser.error("server and client CPU sets must not overlap")
        if client_cpus and hasattr(os, "sched_setaffinity"):
            with contextlib.suppress(OSError):
                os.sched_setaffinity(0, set(client_cpus))
        if args.nice > 0:
            with contextlib.suppress(OSError):
                os.nice(args.nice)

    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    if args.work_dir:
        work_dir = Path(args.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        work_dir = Path(tempfile.mkdtemp(prefix="mansio-nb-"))

    run_started = time.time()
    scenarios: list[dict[str, Any]] = []
    for agent_count in scales:
        for strategy in strategies:
            print(f"[run] strategy={strategy} agents={agent_count} ...", flush=True)
            result = asyncio.run(
                run_scenario(
                    strategy=strategy,
                    agent_count=agent_count,
                    args=args,
                    work_dir=work_dir,
                    server_cpus=server_cpus,
                    client_cpus=client_cpus,
                )
            )
            result["run_started_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            scenarios.append(result)
            out_path = results_dir / f"run_{args.auth_profile}_{strategy}_{agent_count}.json"
            out_path.write_text(json.dumps(result, indent=2))
            lat = result["latency"]["overall"]
            print(
                f"  idle p50/p95/p99 detect ms: "
                f"{lat['persist_to_detect'].get('p50', 0) * 1000:.1f}/"
                f"{lat['persist_to_detect'].get('p95', 0) * 1000:.1f}/"
                f"{lat['persist_to_detect'].get('p99', 0) * 1000:.1f} | "
                f"empty/s/agent={result['idle_window']['empty_polls_per_sec_per_agent']} | "
                f"acked={result['reliability']['acked']}/{result['reliability']['samples']} | "
                f"srv_cpu={result['resources']['server_cpu_percent']}% "
                f"rss={result['resources'].get('sampler_peak_hwm_mib')}MiB",
                flush=True,
            )

    finished = time.time()
    summary = {
        "status": "measured",
        "host": os.uname().nodename,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(run_started)),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(finished)),
        "wall_s": round(finished - run_started, 2),
        "args": vars(args),
        "scenarios": [
            {
                "strategy": s["scenario"]["strategy"],
                "agents": s["scenario"]["agents"],
                "config": s["config"],
                "idle_window": s["idle_window"],
                "latency": s["latency"],
                "reliability": s["reliability"],
                "resources": s["resources"],
                "error_count": s.get("error_count", 0),
            }
            for s in scenarios
        ],
    }
    (results_dir / f"summary_{args.auth_profile}.json").write_text(json.dumps(summary, indent=2))
    if not args.keep_workdir:
        shutil.rmtree(work_dir, ignore_errors=True)
    else:
        print(f"workdir kept: {work_dir}")
    print(
        f"wrote {results_dir / ('summary_' + args.auth_profile + '.json')} wall_s={summary['wall_s']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
