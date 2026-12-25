"""Stage-A cell runner and matrix driver (see PREREGISTRATION.md).

Launch under taskset/nice, e.g.:
  PYTHONPATH=src:. taskset -c 0-11 nice -n 10 python3 -m research.v1_scale.runner matrix \
      --block main --out research/v1_scale/results/raw
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import platform
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from research.v1_scale.queues import make_system
from research.v1_scale.workload import Params, build, history_ids

REPO = Path(__file__).resolve().parents[2]
WORKROOT = Path("/var/tmp/pding/mansio-v1-scale")
SEEDS = (20261222, 20261223, 20261224)
BIN_RATIO, BIN_FLOOR = 1.05, 1e-6
EARLY_STOP_AFTER_S = 60.0


@dataclass(frozen=True)
class Cell:
    system: str
    n: int
    seed: int
    hist_per_agent: int = 0
    arrival: str = "uniform"
    shards: int = 8  # 0 => one OS process per logical agent
    fault: str = ""  # "" | crash | pause
    work_mean_s: float = 2.0
    window_s: float = 20.0
    lease_ms: int = 8000
    cap_s: float = 150.0
    poll_s: float = 0.02
    jobs_per_agent: int = 3
    n3_profile: bool = False
    db_workers: int = 2
    work_workers: int = 2
    max_inflight: int | None = None
    local_write_admission: bool = False

    @property
    def k(self) -> int:
        return self.n if self.shards == 0 else min(self.shards, self.n)

    @property
    def id(self) -> str:
        mode = "perproc" if self.shards == 0 else f"k{self.k}"
        base = (
            f"{self.system}-n{self.n}-h{self.hist_per_agent}-{self.arrival}-{mode}-"
            f"{self.fault or 'nofault'}-s{self.seed}"
        )
        # non-default parameters get a suffix so work dirs/event archives cannot collide
        # (default-parameter ids are unchanged, so original data keeps its names)
        d = Cell.__dataclass_fields__
        extra = [
            f"{tag}{getattr(self, f)}"
            for tag, f in (("p", "poll_s"), ("w", "work_mean_s"), ("W", "window_s"), ("L", "lease_ms"), ("C", "cap_s"))
            if getattr(self, f) != d[f].default
        ]
        return base + ("-" + "-".join(extra) if extra else "")

    def params(self) -> Params:
        return Params(
            self.n,
            self.seed,
            self.arrival,
            self.jobs_per_agent,
            4,
            0.3,
            self.window_s,
            self.work_mean_s,
            0.5,
            min(6.0, 3 * self.work_mean_s),
            self.hist_per_agent,
        )


# ---------------------------------------------------------------- matrix


def matrix(block: str) -> list[Cell]:
    cells: list[Cell] = []
    systems = ("mansio", "indexed")
    if block == "main":
        for n in (8, 32, 128, 256, 1024):
            for s in systems:
                for h in (0, 20):
                    for seed in SEEDS:
                        cells.append(Cell(s, n, seed, h))
    elif block == "shape":
        for n in (128, 256):
            for arr in ("bursty", "skewed"):
                for s in systems:
                    for seed in SEEDS:
                        cells.append(Cell(s, n, seed, 0, arr))
    elif block == "poll250":
        for n in (128, 256, 1024):
            for s in (*systems, "indexed_pl"):
                for h in (0, 20):
                    for seed in SEEDS[:2]:
                        cells.append(Cell(s, n, seed, h, poll_s=0.25))
    elif block == "validation":
        for n in (32, 128):
            for s in systems:
                for seed in SEEDS:
                    cells.append(Cell(s, n, seed, 0, shards=0))
    elif block == "faults":
        for f in ("crash", "pause"):
            for s in systems:
                for seed in SEEDS:
                    cells.append(Cell(s, 128, seed, 0, fault=f))
    elif block == "po_main":  # post-optimization Stage A (A6): mansio (src under test) vs indexed_pl
        for n in (128, 256, 1024):
            for s in ("mansio", "indexed_pl"):
                for h in (0, 20):
                    for seed in SEEDS:
                        cells.append(Cell(s, n, seed, h))
    elif block == "po_poll250":
        for n in (128, 256, 1024):
            for s in ("mansio", "indexed_pl"):
                for h in (0, 20):
                    for seed in SEEDS[:2]:
                        cells.append(Cell(s, n, seed, h, poll_s=0.25))
    elif block == "po_faults":  # re-run of faults with durable claim log (reclaim instrumentation fix)
        for f in ("crash", "pause"):
            for s in ("mansio", "indexed", "indexed_pl"):
                for seed in SEEDS:
                    cells.append(Cell(s, 128, seed, 0, fault=f))
    else:
        raise SystemExit(f"unknown block {block}")
    random.Random(20261222).shuffle(cells)
    return cells


# ---------------------------------------------------------------- host helpers


def _read(p: str) -> str:
    try:
        return Path(p).read_text()
    except OSError:
        return ""


def meminfo_avail_kb() -> int:
    for line in _read("/proc/meminfo").splitlines():
        if line.startswith("MemAvailable"):
            return int(line.split()[1])
    return 0


def host_state() -> dict:
    psi = {}
    for k in ("cpu", "memory", "io"):
        psi[k] = _read(f"/proc/pressure/{k}").splitlines()[:1]
    return {
        "loadavg": os.getloadavg(),
        "mem_avail_kb": meminfo_avail_kb(),
        "psi": psi,
        "t": time.time(),
    }


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True).stdout.strip()


def provenance() -> dict:
    import sqlite3 as s3

    return {
        "git_head": git("rev-parse", "HEAD"),
        "src_tree": git("rev-parse", "HEAD:src/mansio_v1"),
        "harness_tree": git("rev-parse", "HEAD:research/v1_scale")
        if git("rev-parse", "HEAD:research/v1_scale")
        else "",
        "dirty": bool(git("status", "--porcelain", "--", "src", "research/v1_scale")),
        "python": sys.version.split()[0],
        "sqlite": s3.sqlite_version,
        "kernel": platform.release(),
        "host": platform.node(),
        "cpus_allowed": sorted(os.sched_getaffinity(0)),
        "cpu_count": os.cpu_count(),
        "nice": os.nice(0),
        "mem_total_kb": int(_read("/proc/meminfo").split()[1]),
        "fs_workroot": subprocess.run(
            ["stat", "-f", "-c", "%T", str(WORKROOT.parent)], capture_output=True, text=True
        ).stdout.strip(),
    }


def proc_sample(pid: int) -> tuple[float, int]:
    """(cpu_seconds, vmrss_kb) for pid, zeros if gone."""
    try:
        st = _read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()
        cpu = (int(st[11]) + int(st[12])) / os.sysconf("SC_CLK_TCK")
        rss = 0
        for line in _read(f"/proc/{pid}/status").splitlines():
            if line.startswith("VmRSS"):
                rss = int(line.split()[1])
        return cpu, rss
    except (IndexError, ValueError):
        return 0.0, 0


# ---------------------------------------------------------------- histogram math


def hist_merge(hs: list[dict]) -> dict:
    out = {"n": 0, "sum": 0.0, "max": 0.0, "bins": {}}
    for h in hs:
        out["n"] += h["n"]
        out["sum"] += h["sum"]
        out["max"] = max(out["max"], h["max"])
        for k, v in h["bins"].items():
            out["bins"][k] = out["bins"].get(k, 0) + v
    return out


def hist_summary(h: dict) -> dict:
    n = h["n"]
    if not n:
        return {"n": 0}
    items = sorted((int(k), v) for k, v in h["bins"].items())

    def q(p: float) -> float:
        target, acc = p * n, 0
        for i, v in items:
            acc += v
            if acc >= target:
                return BIN_FLOOR * BIN_RATIO ** (i + 0.5)
        return h["max"]

    return {
        "n": n,
        "mean_ms": 1000 * h["sum"] / n,
        "p50_ms": 1000 * q(0.5),
        "p95_ms": 1000 * q(0.95),
        "p99_ms": 1000 * q(0.99),
        "max_ms": 1000 * h["max"],
    }


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(p * len(xs)) - 1)]


def jain(xs: list[float]) -> float:
    s = sum(xs)
    return (s * s) / (len(xs) * sum(x * x for x in xs)) if xs and s > 0 else float("nan")


def gini(xs: list[float]) -> float:
    xs = sorted(xs)
    n, s = len(xs), sum(xs)
    if not n or not s:
        return float("nan")
    return sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs)) / (n * s)


# ---------------------------------------------------------------- run one cell


def spawn(cfg: dict, wd: Path, name: str) -> subprocess.Popen:
    cfgp = wd / f"{name}.cfg.json"
    cfg = dict(cfg, out=str(wd / f"{name}.out.json"))
    cfgp.write_text(json.dumps(cfg))
    env = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}:{REPO}", PYTHONDONTWRITEBYTECODE="1")
    log = open(wd / f"{name}.log", "w")
    return subprocess.Popen(
        [sys.executable, "-m", "research.v1_scale.shard", str(cfgp)],
        cwd=REPO,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def run_cell(cell: Cell, keep: bool = False) -> dict:
    wd = WORKROOT / cell.id
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, mode=0o700)
    params = cell.params()
    wl = build(params)
    spec = wl.spec()
    n_tasks = len(wl.tasks)
    db = wd / "q.db"
    sysq = make_system(cell.system, db, cell.lease_ms)
    res: dict = {
        "cell": asdict(cell),
        "cell_id": cell.id,
        "workload_meta": wl.meta,
        "provenance": provenance(),
        "status": "started",
    }
    ts = time.time()
    sysq.setup()
    sysq.seed_history(history_ids(params.history), wl.projects)
    hmax = sysq.hist_max()
    h = sysq.handle()
    for t in wl.tasks:
        if t.arrival_s == 0.0:
            h.add(t)
    res["setup_s"] = time.time() - ts
    res["host_before"] = host_state()
    ru0 = __import__("resource").getrusage(__import__("resource").RUSAGE_SELF)
    k = cell.k
    t0 = time.time() + 5 + cell.n / 24
    agents = sorted(wl.agents)
    base = {
        "system": cell.system,
        "db": str(db),
        "lease_ms": cell.lease_ms,
        "params": asdict(params),
        "t0": t0,
        "poll_s": cell.poll_s,
    }
    shard_agents = [agents[i::k] for i in range(k)]
    procs: dict[str, subprocess.Popen] = {}
    for i in range(k):
        procs[f"shard{i}"] = spawn(
            dict(base, role="shard", shard=i, agents=shard_agents[i]), wd, f"shard{i}"
        )
    procs["producer"] = spawn(dict(base, role="producer"), wd, "producer")

    ro = sqlite3.connect(db, timeout=5, isolation_level=None)
    ro.execute("PRAGMA query_only = 1")
    deps = {t.id: t.deps for t in wl.tasks}
    series: list[list] = []
    sample_cost: list[float] = []
    reason, aborted = "cap", ""
    fault_log: list[dict] = []
    respawned = False
    fault_t = t0 + 10.0
    pause_s, respawn_s = 12.0, 5.0
    victim = procs["shard0"]
    paused_at = killed_at = None
    max_rss_sum = 0
    cpu_last, t_last = 0.0, 0.0
    t_next = t0
    while True:
        now = time.time()
        if now >= t0 + cell.cap_s:
            break
        if meminfo_avail_kb() < 6 * 1024 * 1024:
            reason, aborted = "aborted", "MemAvailable < 6 GiB"
            break
        if cell.fault == "crash":
            if (
                killed_at is None
                and now >= fault_t
                and ((infl := sysq.inflight(ro, shard_agents[0])) > 0 or now >= fault_t + 20)
            ):
                victim.send_signal(signal.SIGKILL)
                killed_at = now
                fault_log.append(
                    {
                        "t": now - t0,
                        "event": "SIGKILL shard0",
                        "agents": len(shard_agents[0]),
                        "inflight_claims": infl,
                    }
                )
            if killed_at and not respawned and now >= killed_at + respawn_s:
                victim.wait()
                procs["shard0b"] = spawn(
                    dict(base, role="shard", shard=0, agents=shard_agents[0], t0=now), wd, "shard0b"
                )
                respawned = True
                fault_log.append({"t": now - t0, "event": "respawn shard0"})
        elif cell.fault == "pause":
            if (
                paused_at is None
                and now >= fault_t
                and ((infl := sysq.inflight(ro, shard_agents[0])) > 0 or now >= fault_t + 20)
            ):
                victim.send_signal(signal.SIGSTOP)
                paused_at = now
                fault_log.append(
                    {
                        "t": now - t0,
                        "event": "SIGSTOP shard0",
                        "agents": len(shard_agents[0]),
                        "inflight_claims": infl,
                    }
                )
            if paused_at and not respawned and now >= paused_at + pause_s:
                victim.send_signal(signal.SIGCONT)
                respawned = True
                fault_log.append({"t": now - t0, "event": "SIGCONT shard0"})
        if now >= t_next:
            c0 = time.perf_counter()
            try:
                counts, pend, acked = sysq.snapshot(ro, hmax)
            except sqlite3.OperationalError:
                counts, pend, acked = {}, set(), set()
            ready = sum(1 for tid in pend if all(d in acked for d in deps[tid]))
            samples = [
                proc_sample(p.pid)
                for name, p in procs.items()
                if p.poll() is None and name.startswith("shard")
            ]
            rss = sum(x[1] for x in samples) + (
                proc_sample(procs["producer"].pid)[1] if procs["producer"].poll() is None else 0
            )
            cpu_now = sum(x[0] for x in samples)
            cpu_util = max(0.0, cpu_now - cpu_last) / max(1e-9, now - t_last) if t_last else 0.0
            cpu_last, t_last = cpu_now, now
            max_rss_sum = max(max_rss_sum, rss)
            sample_cost.append(time.perf_counter() - c0)
            series.append(
                [
                    round(now - t0, 2),
                    counts.get("pending", 0),
                    ready,
                    counts.get("claimed", 0),
                    counts.get("acked", 0),
                    counts.get("dead", 0),
                    rss // 1024,
                    round(os.getloadavg()[0], 2),
                    round(cpu_util, 2),
                ]
            )
            t_next += 1.0
            el = now - t0
            if el >= EARLY_STOP_AFTER_S and not cell.fault:
                ackd = [x[4] for x in series]
                peak_so_far = max(
                    ((ackd[i] - ackd[i - 5]) / 5.0 for i in range(5, len(ackd))), default=0.0
                )
                remaining = n_tasks - counts.get("acked", 0) - counts.get("dead", 0)
                if remaining > 1.5 * peak_so_far * (cell.cap_s - el):
                    reason = "infeasible_early"
                    break
            if now >= t0 and counts.get("acked", 0) + counts.get("dead", 0) >= n_tasks:
                reason = "drained"
                break
        time.sleep(0.05)
    t_end = time.time()
    res["host_after"] = host_state()
    # stop children
    for p in procs.values():
        if p.poll() is None:
            try:
                p.send_signal(signal.SIGCONT)
                p.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
    for name, p in procs.items():
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            res.setdefault("forced_kill", []).append(name)
    ru1 = __import__("resource").getrusage(__import__("resource").RUSAGE_SELF)
    res["parent_cpu_s_total"] = (ru1.ru_utime + ru1.ru_stime) - (ru0.ru_utime + ru0.ru_stime)
    res["end_reason"] = reason
    res["aborted"] = aborted
    res["fault_log"] = fault_log
    final = sysq.final_rows(ro, hmax)
    ro.close()
    res.update(analyze_cell(cell, wl, spec, final, wd, t0, t_end, series, sample_cost, max_rss_sum, parent_cpu_s=res["parent_cpu_s_total"]))
    res["status"] = "ok"
    for suffix in ("", "-wal", "-shm"):
        try:
            res.setdefault("db_bytes_end", {})[suffix or "db"] = os.stat(str(db) + suffix).st_size
        except FileNotFoundError:
            pass
    if keep:
        pass
    else:
        ev = wd / "events.json.gz"
        evdest = WORKROOT / "events"
        evdest.mkdir(exist_ok=True, mode=0o700)
        if ev.exists():
            shutil.move(str(ev), evdest / f"{cell.id}.events.json.gz")
        shutil.rmtree(wd, ignore_errors=True)
    return res


# ---------------------------------------------------------------- analysis


def analyze_cell(cell, wl, spec, final, wd, t0, t_end, series, sample_cost, max_rss_sum, parent_cpu_s: float = 0.0) -> dict:
    outs = []
    for p in sorted(wd.glob("*.out.json")):
        try:
            outs.append(json.loads(p.read_text()))
        except (OSError, ValueError) as exc:
            raise ValueError(f"invalid output artifact {p}: {exc}") from exc
    shards = [o for o in outs if o["role"] == "shard"]
    prod = [o for o in outs if o["role"] == "producer"]
    claims = [c for o in shards for c in o["claims"]]
    enq = {}
    for o in prod:
        enq.update(o["extra"].get("enq_return", {}))
    hist = {
        k: hist_summary(hist_merge([o["hist"][k] for o in outs if k in o["hist"]]))
        for k in ("claim_hit", "claim_empty", "done", "dep_fetch", "enqueue")
    }
    errors: dict[str, int] = {}
    for o in outs:
        for k, v in o["errors"].items():
            errors[k] = errors.get(k, 0) + v
    lock = {
        "calls": sum(o["lock"]["calls"] for o in outs),
        "total_s": round(sum(o["lock"]["total_s"] for o in outs), 3),
        "max_s": max((o["lock"]["max_s"] for o in outs), default=0),
        "slow_calls_gt_5ms": sum(o["lock"]["slow_calls_gt_5ms"] for o in outs),
    }
    cpu_shard = sum(o["proc"]["utime"] + o["proc"]["stime"] for o in shards)
    cpu_prod = sum(o["proc"]["utime"] + o["proc"]["stime"] for o in prod)
    io_w = sum(o["proc"]["io"].get("write_bytes", 0) for o in outs)
    io_sc = sum(o["proc"]["io"].get("syscw", 0) for o in outs)
    # oracle / hard checks
    n_tasks = len(wl.tasks)
    status_counts: dict[str, int] = {}
    wrong, acked_ms = 0, {}
    for tid, (st, result, attempt, fence, ams) in final.items():
        status_counts[st] = status_counts.get(st, 0) + 1
        if st == "acked":
            if result != wl.expected.get(tid):
                wrong += 1
            else:
                acked_ms[tid] = ams
    missing = [t.id for t in wl.tasks if t.id not in final]
    per_task: dict[str, list] = {}
    for c in claims:
        per_task.setdefault(c[0], []).append(c)
    dep_viol = 0
    double_ok = 0
    stale_rej = 0
    for tid, cs in per_task.items():
        if sum(1 for c in cs if c[7] == "ok") > 1:
            double_ok += 1
        stale_rej += sum(1 for c in cs if c[7] == "stale")
        for c in cs:
            for d in spec[tid].deps:
                a = acked_ms.get(d)
                if a is not None and c[4] * 1000 < a:
                    dep_viol += 1
    # ready wait
    waits, proj_waits = [], {}
    never = 0
    for t in wl.tasks:
        cs = per_task.get(t.id)
        if not cs:
            never += 1
            continue
        arr = enq.get(t.id, t0 + t.arrival_s if t.arrival_s else t0)
        ready = max([arr] + [acked_ms[d] / 1000 for d in t.deps if d in acked_ms])
        w = max(0.0, min(c[4] for c in cs) - ready)
        waits.append(w)
        proj_waits.setdefault(t.project, []).append(w)
    ack_times = sorted(v / 1000 for v in acked_ms.values())
    peak = 0.0
    j = 0
    for i, a in enumerate(ack_times):
        while a - ack_times[j] > 5.0:
            j += 1
        peak = max(peak, (i - j + 1) / 5.0)
    last_ack = ack_times[-1] if ack_times else t0
    verified = len(acked_ms)
    agent_ok: dict[str, int] = {}
    for c in claims:
        if c[7] == "ok":
            agent_ok[c[1]] = agent_ok.get(c[1], 0) + 1
    agent_counts = [agent_ok.get(a, 0) for a in wl.agents]
    proj_done: dict[str, int] = {}
    proj_off: dict[str, int] = {}
    for t in wl.tasks:
        proj_off[t.project] = proj_off.get(t.project, 0) + 1
        if t.id in acked_ms:
            proj_done[t.project] = proj_done.get(t.project, 0) + 1
    p95s = {p: pct(v, 0.95) for p, v in proj_waits.items()}
    med_p95 = pct(list(p95s.values()), 0.5) if p95s else float("nan")
    # reclaim delay from durable claim-time log (includes claims whose shard was killed before ack)
    starts: dict[str, list[float]] = {}
    n_logged = 0
    for p in sorted(wd.glob("*.claims.jsonl")):
        for line in p.read_text().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # torn last line of a killed process
            starts.setdefault(rec[0], []).append(rec[4])
            n_logged += 1
    reclaim = []
    for tid, ts in starts.items():
        ts.sort()
        for a, b in zip(ts, ts[1:]):
            reclaim.append(b - (a + cell.lease_ms / 1000))
    orphaned_claims = n_logged - len(claims)
    backlog_series = [s[2] for s in series]
    cpu_series = [s[8] for s in series if len(s) > 8]
    allowed = len(os.sched_getaffinity(0))
    cpu_cap = min(cell.k, allowed)
    ready_nonempty = sum(1 for x in backlog_series if x > 0) / max(1, len(backlog_series))
    ev = {"claims": claims}
    evp = wd / "events.json.gz"
    with gzip.open(evp, "wt") as f:
        json.dump(ev, f)
    return {
        "counts": {
            "n_tasks": n_tasks,
            "final_status": status_counts,
            "verified": verified,
            "wrong_result": wrong,
            "missing_rows": len(missing),
            "never_claimed": never,
            "claim_events": len(claims),
            "multi_claim_tasks": sum(1 for v in per_task.values() if len(v) > 1),
        },
        "checks": {
            "all_verified": verified == n_tasks and wrong == 0 and not missing,
            "dep_order_violations": dep_viol,
            "double_accepted_ack": double_ok,
            "stale_acks_rejected": stale_rej,
        },
        "timing": {
            "wall_to_last_ack_s": last_ack - t0,
            "run_wall_s": t_end - t0,
            "throughput_tps": verified / max(1e-9, last_ack - t0) if verified else 0.0,
            "peak5s_tps": peak,
        },
        "ops": hist,
        "errors": errors,
        "lock": lock,
        "ready_wait_ms": {
            "n": len(waits),
            "p50": 1000 * pct(waits, 0.5),
            "p95": 1000 * pct(waits, 0.95),
            "p99": 1000 * pct(waits, 0.99),
            "max": 1000 * max(waits, default=float("nan")),
        },
        "fairness": {
            "proj_p95_ms_max": 1000 * max(p95s.values(), default=float("nan")),
            "proj_p95_ms_median": 1000 * med_p95,
            "proj_p95_max_over_median": (max(p95s.values()) / med_p95)
            if p95s and med_p95 > 0
            else float("nan"),
            "jain_proj_completed_over_offered": jain(
                [proj_done.get(p, 0) / proj_off[p] for p in proj_off]
            ),
            "jain_agent_completions": jain(agent_counts),
            "gini_agent_completions": gini(agent_counts),
            "ready_backlog_nonempty_frac": ready_nonempty,
            "agents_with_zero_completions": sum(1 for x in agent_counts if x == 0),
        },
        "host_cpu": {
            "allowed_cores": allowed,
            "shard_cpu_cores_p50": pct(cpu_series, 0.5),
            "shard_cpu_cores_max": max(cpu_series, default=0.0),
            "shard_cpu_cap_cores": cpu_cap,
            "host_cpu_limited": bool(cpu_series) and pct(cpu_series, 0.5) >= 0.85 * cpu_cap,
        },
        "backlog": {
            "ready_max": max(backlog_series, default=0),
            "ready_mean": sum(backlog_series) / max(1, len(backlog_series)),
            "pending_max": max((s[1] for s in series), default=0),
            "claimed_max": max((s[3] for s in series), default=0),
            "claimed_p50": pct([s[3] for s in series], 0.5),
        },
        "parent_cpu_s_total": parent_cpu_s,
        "resources": {
            "cpu_shards_s": cpu_shard,
            "cpu_producer_s": cpu_prod,
            "cpu_per_verified_task_ms": 1000 * (cpu_shard + cpu_prod) / max(1, verified),
            "maxrss_shard_peak_kb": max((o["proc"]["maxrss_kb"] for o in shards), default=0),
            "maxrss_shard_sum_kb": sum(o["proc"]["maxrss_kb"] for o in shards),
            "sampled_rss_sum_peak_mb": max_rss_sum // 1024,
            "io_write_bytes": io_w,
            "io_syscw": io_sc,
            "sample_cost_ms_p50": 1000 * pct(sample_cost, 0.5),
            "sample_cost_ms_max": 1000 * max(sample_cost, default=0),
        },
        "concurrency": {
            "logical_agents": cell.n,
            "shard_processes": cell.k,
            "producer_processes": 1,
            "threads_per_shard_max": max((o["proc"]["threads"] for o in shards), default=0),
            "claimed_simultaneous_max": max((s[3] for s in series), default=0),
            "late_start_s_max": max((o["extra"].get("late_start_s", 0) for o in shards), default=0),
            "producer_lag_max_s": max((o["extra"].get("lag_max_s", 0) for o in prod), default=0),
            "polls_total": sum(o["polls"] for o in shards),
        },
        "recovery": {
            "reclaims": len(reclaim),
            "claim_log_rows": n_logged,
            "claims_without_ack_record": orphaned_claims,
            "source": "claims.jsonl (v2)",
            "delay_after_lease_expiry_s_p50": pct(reclaim, 0.5),
            "p95": pct(reclaim, 0.95),
            "max": max(reclaim, default=float("nan")),
        },
        "series_cols": [
            "t_s",
            "pending",
            "ready",
            "claimed",
            "acked",
            "dead",
            "rss_mb",
            "load1",
            "shard_cpu_cores",
        ],
        "series": series,
        "events_sha256": hashlib.sha256(evp.read_bytes()).hexdigest(),
    }


# ---------------------------------------------------------------- CLI


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("matrix")
    m.add_argument("--block", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--only", default="")
    m.add_argument("--limit", type=int, default=0)
    c = sub.add_parser("cell")
    c.add_argument("--system", required=True)
    c.add_argument("--n", type=int, required=True)
    c.add_argument("--seed", type=int, default=SEEDS[0])
    c.add_argument("--hist-per-agent", type=int, default=0)
    c.add_argument("--arrival", default="uniform")
    c.add_argument("--shards", type=int, default=8)
    c.add_argument("--fault", default="")
    c.add_argument("--work-mean", type=float, default=2.0)
    c.add_argument("--window", type=float, default=20.0)
    c.add_argument("--cap", type=float, default=150.0)
    c.add_argument("--lease-ms", type=int, default=8000)
    c.add_argument("--poll-s", type=float, default=0.02)
    c.add_argument("--out", required=True)
    a = ap.parse_args()
    from research.v1_scale.hostguard import require_lambda10

    require_lambda10("runner.py")
    WORKROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.cmd == "cell":
        cells = [
            Cell(
                a.system,
                a.n,
                a.seed,
                a.hist_per_agent,
                a.arrival,
                a.shards,
                a.fault,
                a.work_mean,
                a.window,
                a.lease_ms,
                a.cap,
                a.poll_s,
            )
        ]
    else:
        cells = [c for c in matrix(a.block) if a.only in c.id]
        if a.limit:
            cells = cells[: a.limit]
    failures = 0
    for cell in cells:
        dest = out / f"{cell.id}.json"
        if dest.exists():
            print("skip existing", cell.id, flush=True)
            continue
        print("run", cell.id, flush=True)
        try:
            r = run_cell(cell)
        except Exception as exc:  # noqa: BLE001
            failures += 1
            r = {
                "cell_id": cell.id,
                "cell": asdict(cell),
                "status": "harness_error",
                "error": repr(exc),
            }
        dest.write_text(json.dumps(r, indent=1))
        t = r.get("timing", {})
        print(
            f"  -> {r['status']} {r.get('end_reason')} verified={r.get('counts', {}).get('verified')} "
            f"tps={t.get('throughput_tps', 0):.1f} peak5={t.get('peak5s_tps', 0):.1f} "
            f"wait_p95={r.get('ready_wait_ms', {}).get('p95', float('nan')):.0f}ms",
            flush=True,
        )
        if failures > 3:
            print("too many harness failures; stopping", flush=True)
            break


if __name__ == "__main__":
    main()
