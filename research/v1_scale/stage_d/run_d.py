"""Stage D arm runner. Arms: serial (1 agent, fresh context per task) and parallel-k; optional cumulative serial arm
and optional SIGKILL arm. Live mode needs lambda10 and MANSIO_STAGE_D_APPROVAL=1; --dry uses the scripted fake model.
No admission gate is applied (RQ4 is observational); utilizations and queue waits are only recorded."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_d import analyze_d
from research.v1_scale.stage_d import spec as S
from research.v1_scale.stage_d.controller import GATES, Controller
from research.v1_scale.stage_d.store import Store

REPO = Path(__file__).resolve().parents[3]


def parse_cores(s: str) -> list[int]:
    out: list[int] = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def mount_fstype(path: Path) -> str:
    best, fs = "", "unknown"
    p = str(path.resolve())
    for ln in open("/proc/mounts"):
        f = ln.split()
        if len(f) > 2 and (p == f[1] or p.startswith(f[1].rstrip("/") + "/")) and len(f[1]) >= len(best):
            best, fs = f[1], f[2]
    return fs


def children_count() -> int:
    n = 0
    for p in Path("/proc/self/task").glob("*/children"):
        try:
            n += len(p.read_text().split())
        except OSError:
            pass
    return n


def reap(procs: dict[str, subprocess.Popen]) -> int:
    for p in procs.values():
        if p.poll() is None:
            p.terminate()
    killed = 0
    t_end = time.time() + 5
    for p in procs.values():
        try:
            p.wait(timeout=max(0.1, t_end - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            killed += 1
    return killed


def fault_records(held_rows, victim: str, proc, t: float) -> list[tuple[dict, dict]]:
    """Result/controller records for every claim held by the victim's process fault domain."""
    domain = tuple(getattr(proc, "fault_domain", (victim,)))
    shard = getattr(proc, "shard", None)
    out = []
    for row in held_rows:
        owner, task = row[:2]
        if owner not in domain:
            continue
        fault = {"t": t, "killed": owner, "task": task}
        event = {"ev": "fault", "agent": owner, "task": task}
        if len(row) >= 4:
            fault["attempt"] = event["attempt"] = row[2]
            fault["fence"] = event["fence"] = row[3]
        if shard is not None:
            fault["shard"] = event["shard"] = shard
        out.append((fault, event))
    return out


def read_logs(d: Path) -> list[dict]:
    ev = []
    for f in sorted(d.glob("agent*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                ev.append(json.loads(line))
            except ValueError:
                pass  # torn last line of a killed agent
    return ev


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True).stdout.strip()


def run(a: argparse.Namespace) -> dict:
    dry = a.dry
    if not dry:
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("Stage D live run")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise SystemExit("live Stage D needs MANSIO_STAGE_D_APPROVAL=1")
        from research.v1_scale.stage_d.oracle import NET_ISOLATED
        if not NET_ISOLATED:
            raise SystemExit("live Stage D needs `unshare -rn` (network-isolated oracle sandbox); it failed on this host")
    if a.cumulative and a.agents != 1:
        raise SystemExit("--cumulative is a serial-arm option (agents must be 1)")
    if not dry and not (1 <= a.limit <= 2):
        raise SystemExit(f"--limit {a.limit}: the shared gateway allows at most 2 concurrent model requests in total "
                         "(and 0 disables the limiter); live Stage D needs --limit 1 or 2 (review 03298f02)")
    pset = S.build(a.topology, a.m, a.k, a.seed, a.difficulty, a.release_edges, a.pool_mode, a.agents)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    label = a.label or f"{a.topology}-k{a.agents}"
    if (out / f"{label}.json").exists():
        raise SystemExit("result exists; not rerunning")
    cores = parse_cores(a.cores) if a.cores else []
    if cores:
        avail = os.sched_getaffinity(0)
        if not set(cores) <= avail:
            raise SystemExit(f"cores {a.cores} not available here (have {sorted(avail)[:8]}...)")
        os.sched_setaffinity(0, set(cores))  # children (agents, oracle sandboxes) inherit
    if a.nice:
        os.nice(a.nice)
    scratch_root = Path(a.scratch)
    scratch_root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(scratch_root).free < a.scratch_min_free_mb << 20:
        raise SystemExit("scratch: not enough free space")
    run_dir = Path(a.scratch) / f"stage-d-{label}-{os.getpid()}"
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(mode=0o700)
    fstype = mount_fstype(run_dir)
    load_start = list(os.getloadavg())
    models = a.models.split(",")
    unpriced = not a.price_file
    if unpriced and a.estimated_rates:
        raise SystemExit("--estimated-rates requires --price-file; omit --price-file for unpriced scientific mode")
    prices = {} if unpriced else load_prices(
        a.price_file, sorted(set(models)), require_verified=not a.estimated_rates
    )
    if not dry and not unpriced:   # historical priced runs keep the free-route-only guard
        for m, p in prices.items():
            if p.in_per_mtok or p.out_per_mtok or p.cached_in_per_mtok:
                raise SystemExit(f"route {m} has a non-zero price; live Stage D uses free routes only (review 03298f02)")
    ledger = a.ledger or str(run_dir / "ledger.jsonl")
    gov = Governor(ledger, a.cap, prices, max_in_tokens=a.max_in_tokens, max_out_tokens=a.max_out_tokens,
                   unpriced=unpriced)
    if a.preload_usd and not any(r["k"] == "preload" for r in gov._rows()):
        gov.preload(models[0], 0, 0, a.preload_usd, "spend already counted from earlier stages")
    ledger_before = gov.summary()
    events: list[dict] = []
    evf = open(out / f"{label}.controller.jsonl", "w", buffering=1)

    def emit(**kw):
        kw.setdefault("t", time.time())
        events.append(kw)
        evf.write(json.dumps(kw) + "\n")

    db = run_dir / "queue.db"
    q = MailboxQueue(db, lease_ms=a.lease_ms)
    store = Store(run_dir / "store")
    ctl = Controller(pset, q, store, db, emit, a.lease_ms)
    allowed = S.pools(pset)
    t0 = time.time()
    emit(ev="run_start", label=label, topology=a.topology, m=a.m, k=a.k, agents=a.agents, policy=a.policy,
         pool_mode=a.pool_mode, release_edges=a.release_edges, slots=a.oracle_slots, limit=a.limit, allowed=allowed,
         lease_s=a.lease_ms / 1000, poll_s=a.poll_s,
         units=[{"id": u.id, "kind": u.kind, "proj": u.proj, "deps": u.deps, "weight": u.weight} for u in pset.units],
         edges=S.edge_list(pset), cumulative=a.cumulative, kill=a.kill, host=os.uname().nodename, load=load_start)
    ctl.seed()
    env = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}:{REPO}", PYTHONDONTWRITEBYTECODE="1")
    procs: dict[str, subprocess.Popen] = {}
    faults: list[dict] = []
    reason = "wall_cap"
    diag = None
    sigkilled = 0
    key_leak_files: list = []
    try:
        for i in range(a.agents):
            ag = f"a{i}"
            cfg = {"spec": {"topology": a.topology, "m": a.m, "k": a.k, "seed": a.seed, "difficulty": a.difficulty,
                            "release_edges": a.release_edges, "pool_mode": a.pool_mode, "n_agents": a.agents},
                   "agent": ag, "model": models[i % len(models)], "allowed": allowed[ag], "policy": a.policy,
                   "db": str(db), "lease_ms": a.lease_ms, "store": str(run_dir / "store"), "run_dir": str(run_dir),
                   "log": str(out / f"{label}.agent{i}.jsonl"), "poll_s": a.poll_s, "backoff_s": a.backoff_s,
                   "deadline": t0 + a.wall_cap, "estimated_rates": a.estimated_rates,
                   "unpriced": unpriced,
                   "ledger": ledger, "cap_usd": a.cap, "max_in_tokens": a.max_in_tokens,
                   "max_out_tokens": a.max_out_tokens, "oracle_slots": a.oracle_slots, "oracle_limit_s": a.oracle_limit_s,
                   "cost_reps": a.cost_reps, "limit": a.limit, "audit_frac": a.audit_frac, "audit_seed": a.seed,
                   "max_turns": a.max_turns, "max_public": a.max_public, "max_tokens": a.max_tokens,
                   "cumulative": a.cumulative}
            if dry:
                cfg["dry"] = json.loads(a.dry_config) if a.dry_config else {}
            if not unpriced:
                cfg["price_file"] = a.price_file
            (run_dir / f"agent{i}.cfg.json").write_text(json.dumps(cfg))
            (out / f"{label}.agent{i}.jsonl").unlink(missing_ok=True)
            procs[ag] = subprocess.Popen([sys.executable, "-m", "research.v1_scale.stage_d.agent_d",
                                          str(run_dir / f"agent{i}.cfg.json")], cwd=REPO, env=env,
                                         stdout=open(run_dir / f"agent{i}.out", "w"), stderr=subprocess.STDOUT)
        ro = sqlite3.connect(db, isolation_level=None, timeout=5)
        killed = False
        while time.time() - t0 < a.wall_cap:
            ctl.tick()
            if ctl.all_terminal():
                reason = "all_done"
                break
            if (run_dir / "halt.flag").exists():
                reason = "halt_" + (run_dir / "halt.flag").read_text().strip()
                break
            if all([p.poll() is not None for p in procs.values()]):  # list: poll EVERY process each tick (reaps zombies)
                reason = "agents_exited"
                break
            if a.kill and not killed and time.time() - t0 >= a.kill_after:
                try:
                    held_rows = list(ro.execute(
                        "SELECT claim_owner, id, attempt, fence FROM mailbox_messages "
                        "WHERE status='claimed' AND recipient != ?", (GATES,)))
                    held = {row[0]: row[1] for row in held_rows}
                except sqlite3.OperationalError:
                    held_rows, held = [], {}
                victim = a.kill_agent if a.kill_agent in held else None
                if victim:
                    records = fault_records(held_rows, victim, procs[victim], time.time())
                    procs[victim].send_signal(signal.SIGKILL)
                    try:  # reap it now: an unreaped zombie still answers kill(pid, 0) and would keep its limiter ticket alive
                        procs[victim].wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    for fault, event in records:
                        faults.append(fault)
                        emit(**event)
                    killed = True
            time.sleep(0.02)
        else:
            diag = wall_cap_diag(run_dir, procs)   # the loop ran out of time: record WHY nothing moved while the agents still exist
        ctl.tick()
    finally:
        (run_dir / "stop.flag").write_text("stop")
        sigkilled = reap(procs)
        if not dry:   # scan as soon as the agents are dead: a later exception cannot skip it (review 80bbcee)
            from research.v1_scale.snugpy.secretscan import scan_paths
            key_leak_files = scan_paths([p for p in run_dir.rglob("*") if p.is_file()], run_dir)
            if key_leak_files:
                (out / f"{label}.SECRET_LEAK.txt").write_text(
                    "API key value found in scratch outputs: " + ", ".join(key_leak_files) + "\n")
    left = sum(1 for p in procs.values() if p.poll() is None)
    wall = time.time() - t0
    load_end = list(os.getloadavg())
    ev = sorted(events + [e for i in range(a.agents) for e in read_logs_of(out, label, i)], key=lambda e: e["t"])
    if any(e["ev"] == "budget" for e in ev) and reason in ("agents_exited", "wall_cap"):
        reason = "budget"
    emit(ev="run_end", reason=reason, wall=wall, load=load_end)
    ev = sorted(events + [e for i in range(a.agents) for e in read_logs_of(out, label, i)], key=lambda e: e["t"])
    rows = {r[0]: r for r in ro.execute(
        "SELECT id, status, result, recipient, attempt FROM mailbox_messages WHERE recipient != ?", (GATES,))}
    empty_acks = sum(1 for r in rows.values() if r[1] == "acked" and not r[2])
    counts = ctl.counts()
    meta = {"wall_s": wall, "slots": a.oracle_slots, "agents": a.agents, "reason": reason}
    metrics = analyze_d.analyze(ev, meta)
    pre_children = children_count()
    res = {
        "label": label, "dry": dry, "host": os.uname().nodename, "end_reason": reason, "wall_s": round(wall, 3),
        "topology": a.topology, "m": a.m, "k": a.k, "agents": a.agents, "policy": a.policy, "pool_mode": a.pool_mode,
        "release_edges": a.release_edges, "cumulative": a.cumulative, "oracle_slots": a.oracle_slots,
        "request_limit": a.limit, "request_limited": bool(a.limit and a.limit < a.agents),
        "queue_backend": fstype, "durability_measured": fstype != "tmpfs", "cores": a.cores, "nice": a.nice,
        "host_load": {"start": load_start, "end": load_end},
        "tasks_added": sum(1 for e in ev if e["ev"] == "add"),
        "acked": sum(1 for r in rows.values() if r[1] == "acked"),
        "verified_results": metrics["verified_results"], "units": counts, "empty_acks": empty_acks,
        "wall_cap_diag": diag, "faults": faults, "children_left_running": left, "children_needing_sigkill": sigkilled,
        "controller_children_after": pre_children,
        "ledger_before": {k: ledger_before[k] for k in ("total_usd", "tokens_in_committed", "tokens_out_reasoning_committed")},
        "ledger": gov.summary(),
        "usd_basis": "unpriced_scientific" if unpriced else (
            "estimate" if a.estimated_rates else "verified rates"
        ),
        "provenance": {"git_head": git("rev-parse", "HEAD"), "src_tree": git("rev-parse", "HEAD:src/mansio_v1"),
                       "dirty": bool(git("status", "--porcelain"))},
        "metrics": metrics,
        "per_unit": {u: {"state": s["state"], "final": s["final"]} for u, s in ctl.state.items()},
    }
    if not unpriced:
        res["price_file_sha256"] = hashlib.sha256(Path(a.price_file).read_bytes()).hexdigest()
    # scratch accounting, copy of small artifacts, cleanup
    size = sum(f.stat().st_size for f in run_dir.rglob("*") if f.is_file())
    res["scratch_bytes"] = size
    res["scratch_over_cap"] = size > a.scratch_cap_mb << 20
    try:
        ro.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
    shutil.copytree(run_dir / "store" / "objects", out / f"{label}.objects", dirs_exist_ok=True)
    shutil.copy(db, out / f"{label}.queue.db")
    ro.close()
    res["key_leak_files"] = key_leak_files
    shutil.rmtree(run_dir, ignore_errors=True)
    res["scratch_cleaned"] = not run_dir.exists()
    (out / f"{label}.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def read_logs_of(out: Path, label: str, i: int) -> list[dict]:
    p = out / f"{label}.agent{i}.jsonl"
    ev = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                ev.append(json.loads(line))
            except ValueError:
                pass
    return ev


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--topology", choices=S.TOPOLOGIES, default="intra")
    ap.add_argument("--m", type=int, default=1)
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--seed", type=int, default=20261223)
    ap.add_argument("--difficulty", type=int, default=5)
    ap.add_argument("--release-edges", action="store_true")
    ap.add_argument("--pool-mode", choices=S.POOL_MODES, default="overlapping")
    ap.add_argument("--agents", type=int, default=1)
    ap.add_argument("--policy", choices=("home", "roam"), default="home")
    ap.add_argument("--models", default="mansio/gpt-6-luna")
    ap.add_argument("--price-file", default="", help="optional price file; omit for native unpriced scientific mode")
    ap.add_argument("--estimated-rates", action="store_true")
    ap.add_argument("--ledger", default="")
    ap.add_argument("--preload-usd", type=float, default=0.0)
    ap.add_argument("--cap", type=float, default=1.0)
    ap.add_argument("--max-in-tokens", type=int, default=400000)
    ap.add_argument("--max-out-tokens", type=int, default=150000)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--max-turns", type=int, default=6)
    ap.add_argument("--max-public", type=int, default=3)
    ap.add_argument("--oracle-slots", type=int, default=2)
    ap.add_argument("--oracle-limit-s", type=float, default=8.0)
    ap.add_argument("--cost-reps", type=int, default=1)
    ap.add_argument("--audit-frac", type=float, default=0.2)
    ap.add_argument("--limit", type=int, default=2, help="global in-flight model requests (0 = unlimited)")
    ap.add_argument("--lease-ms", type=int, default=120000)
    ap.add_argument("--wall-cap", type=float, default=2400.0)
    ap.add_argument("--poll-s", type=float, default=0.2)
    ap.add_argument("--backoff-s", type=float, default=2.0)
    ap.add_argument("--cores", default="", help="taskset range for the controller, agents and oracle (live default 36-47)")
    ap.add_argument("--nice", type=int, default=0)
    ap.add_argument("--scratch", default="/dev/shm")
    ap.add_argument("--scratch-min-free-mb", type=int, default=256)
    ap.add_argument("--scratch-cap-mb", type=int, default=512)
    ap.add_argument("--cumulative", action="store_true", help="secondary serial arm with cumulative memory (off by default)")
    ap.add_argument("--kill", action="store_true")
    ap.add_argument("--kill-agent", default="a1")
    ap.add_argument("--kill-after", type=float, default=0.3)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--dry-config", default="")
    return ap


def wall_cap_diag(run_dir: Path, procs: dict) -> dict:
    """State of the shared slot queues and of every agent process when the wall cap hit (tickets: name -> owner pid and whether
    that pid is alive / a zombie), so a stuck run is explained by data, not guessed."""
    from research.v1_scale.stage_d.fileslots import pid_alive
    d: dict = {"procs": {k: {"pid": p.pid, "rc": p.poll(), "alive": pid_alive(p.pid)} for k, p in procs.items()}, "tickets": {}}
    for q in ("limiter", "oracle"):
        td = run_dir / q / "tickets"
        if td.is_dir():
            row = {}
            for t in sorted(td.iterdir()):
                try:
                    raw = t.read_text()
                    row[t.name] = {"text": raw, "alive": (pid_alive(int(raw)) if raw.strip().isdigit() else None)}
                except OSError:
                    pass
            d["tickets"][q] = row
    return d


def main() -> None:
    a = parser().parse_args()
    if not a.dry and not a.cores:
        a.cores = "36-47"
    if not a.dry and a.nice == 0:
        a.nice = 19
    r = run(a)
    print(json.dumps({k: r[k] for k in ("label", "end_reason", "wall_s", "acked", "verified_results", "units",
                                        "empty_acks", "children_left_running", "request_limited", "queue_backend",
                                        "key_leak_files")}))
    if r.get("key_leak_files"):   # fail closed: a key value was found in this run's outputs (review 80bbcee)
        raise SystemExit(4)


if __name__ == "__main__":
    main()
