"""SnugPy flagship run: agents (threads here; one process per agent in live mode is a documented gap), oracle workers
(per-tier MailboxQueue with the tier lease), and the deterministic controller. Arms A1-A4, topologies intra/inter.

Task kinds in the queue (all in one SQLite WAL file):
  explore            recipient `proj:<p>`        claimed by agents (short lease; the agent runs model turns only)
  oracle T1..T4      recipient `oracle-<tier>`   claimed by oracle workers (lease = tier cap + margin, idempotent jobs)
The controller reads acked results (single source of truth), writes evidence, applies the fixed spawn rules
(T1->T2->T3->replicate, integrate, bisect, finalize) and enforces the stop rules."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.live_backend import job_key
from research.v1_scale.snugpy.tiers import LEASE_MARGIN_S, TIER_CAP_S
from research.v1_scale.snugpy.oracle_backend import (BASELINE, SimBackend, improved_dims, lease_ms_for,
                                                     load_p0_baseline, make_candidate)
from research.v1_scale.snugpy.p1_matrix import DIFFICULTY
from research.v1_scale.snugpy.hypothesis import ALLOWED_KEYS, PACK_OPS, POST_OPS
from research.v1_scale.snugpy.phaselock import PhaseLock
from research.v1_scale.snugpy.tools_snugpy import SnugTools, parse_tool

REPO = Path(__file__).resolve().parents[3]
ARMS = ("A1", "A2", "A3", "A4")
TOPOLOGIES = ("intra", "inter")
TIER_PRIORITY = ("T4", "T3", "T2", "T1")
AGENT_LEASE_MS = 300000   # explore-task lease: 6 turns x up to 120 s model timeout + backoff (was 120 s; a 502 + long task
                          # expired the lease and the stale release killed the agent process, found live in p1b-cells4)


class WorkerCrash(Exception):
    """Test hook: the oracle worker dies after the job output exists but before the ack."""


@dataclass
class Cfg:
    run_dir: str
    arm: str = "A3"
    topology: str = "intra"
    agents: int = 4
    projects: int = 1
    wall_s: float = 60.0
    max_explore: int = 40
    token_budget: int = 10**9
    oracle_seconds_budget: float = 10**9
    oracle_workers: int = 3
    finalize_k: int = 3
    audit_frac: float = 0.25      # Legacy generic/sim default; the P1 Amendment-8 runner sets 1.0 explicitly
    protocol_label: str = "p1b"  # Generic/sim legacy default; P1 Amendment 8/9 set p1c/p1d explicitly
    run_label: str = ""         # Top-level p1c/p1d run id, emitted in start for independent readiness binding
    max_model_calls: int | None = None  # Amendment 9 scientific cap shared by every agent process
    max_turns: int = 6
    seed: int = 1
    drain_s: float = 30.0
    lease_override_ms: dict = field(default_factory=dict)
    crash_once: bool = False
    base_dir: str | None = None
    baseline: dict | None = None   # P0 baseline-ref (oracle_backend.load_p0_baseline); None = sim default table (SIM ONLY)
    p0_dir: str | None = None      # P0 output dir; loaded into `baseline` when `baseline` is not given (live runs need it)
    keep_accepted_trees: int = 0   # live only: trees kept for accepted candidates (0 = 2 x finalize_k); the rest are dropped
    max_infra_retries: int = 2
    # -- P1 live mode (all defaults keep the offline thread behaviour) --
    agent_mode: str = "thread"        # "thread" (offline) | "process" (one OS process per agent, live_agent.py)
    live: dict | None = None          # process mode: routes, limiter, ledger, price file, dry transport (see live_agent.py)
    baseline_py: str = ""             # persistent baseline-ref interpreter for T3/T4 (ctx["baseline_py"])
    difficulty: str = "D2"            # D0/D1/D2: allowed families, counted dimensions (p1_matrix.DIFFICULTY)
    memory: bool = False              # agent keeps a short memory of its own earlier task outcomes (identity continuity)
    phase_timeout_s: float = 7200.0   # PhaseLock acquire timeout (P1: 6 h, T4 holds the lock exclusively)
    fail_backoff_s: float = 0.05      # sleep after a failed model call (live: seconds, not milliseconds)
    leak_terms: tuple = ()            # held-out terms: a rendered prompt containing one is NEVER sent (logged as prompt_leak)


class SafeError(Exception):
    """An error whose message is written by us (never contains transport/header text): safe to log verbatim. Any other
    exception from a model call is logged by class name only (an http.client ValueError can quote the Authorization header)."""


class CallBudgetReached(Exception):
    """Scientific model-call cap reached; release the current task and stop cleanly."""


def runtime_mismatch(run_dir: Path, live: dict | None) -> list[str]:
    """Agents that reported (runtime.<aid>.json) a mansio_v1 path/HEAD different from the pinned one in cfg.live. [] = fine."""
    if not live or not live.get("mansio_head"):
        return []
    bad = []
    for f in sorted(Path(run_dir).glob("runtime.*.json")):
        try:
            r = json.loads(f.read_text())
        except ValueError:
            bad.append(f.name)
            continue
        if not r.get("ok") or r.get("head") != live["mansio_head"] or r.get("repo") != live.get("mansio_repo"):
            bad.append(f.name)
    return bad


class JobBusy(Exception):
    """Another worker holds this job (same content-addressed key): this claim must not run it."""


def is_infra(res: dict) -> bool:
    return str(res.get("cls") or "").startswith("infra_error")


def run_job(backend, jobs_dir: Path, tier: str, cand: dict, ctx: dict, emit=None) -> dict:
    """Content-addressed idempotent job. A per-job flock (non-blocking) guarantees that two workers never run the same job
    directory at once: a second claimant gets JobBusy and gives its claim back instead of deleting a directory in use. A
    finished result is reused; infrastructure results are never cached (a re-claim runs the job again); a leftover partial
    directory is discarded only while the lock is held."""
    key = job_key(tier, cand["hash"], ctx.get("session", ""), int(ctx.get("rerun", 0)), ctx.get("scope", ""),
                  int(ctx.get("audit", 0)))
    jobs_dir.mkdir(parents=True, exist_ok=True)
    d = jobs_dir / key
    res_path = d / "result.json"
    fd = os.open(jobs_dir / f"{key}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobBusy(key) from None
        if res_path.exists():
            try:
                r = json.loads(res_path.read_text())
            except ValueError:
                r = None   # torn file: repeat the job
            if isinstance(r, dict) and "ok" in r and not is_infra(r):
                r.setdefault("extra", {})["reused"] = True
                return r
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        r = backend.run(tier, cand, ctx)
        if not is_infra(r):
            tmp = d / "result.json.tmp"
            tmp.write_text(json.dumps(r))
            tmp.replace(res_path)
        return r
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class Emitter:
    """One O_APPEND write per event line: atomic across the controller process and the agent processes of one run."""

    def __init__(self, path: Path):
        self.fd, self.lock = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), threading.Lock()

    def __call__(self, **kw):
        kw.setdefault("t", time.time())
        line = (json.dumps(kw, sort_keys=True) + "\n").encode()
        with self.lock:
            os.write(self.fd, line)


class FlagStop:
    """Stop condition for an agent process: stop.flag (controller), halt.flag (burst/anomaly/budget) or the deadline."""

    def __init__(self, run_dir: Path, deadline: float):
        self.run_dir, self.deadline = Path(run_dir), deadline

    def is_set(self) -> bool:
        return (time.time() >= self.deadline or (self.run_dir / "stop.flag").exists()
                or (self.run_dir / "halt.flag").exists())


# -- agent --------------------------------------------------------------------------------------------------------------
def family_schema(tier: dict) -> str:
    """Amendment 4 (prompt v2): T0's per-family config_delta allow-list, in the prompt. Prompt v1 named the tools but not the
    allowed keys; every live proposal was then rejected with `t0:key_not_allowed` (diagnosed via the propose_result event)."""
    keys = "; ".join(f"{fam} keys {{{', '.join(sorted(ALLOWED_KEYS[fam])) or 'none'}}}" for fam in tier["families"])
    return ("config_delta is a dict of LISTS of strings and may use ONLY these keys per family: " + keys + ". "
            "F3 post ops: " + ", ".join(sorted(POST_OPS)) + "; F4 pack ops: " + ", ".join(sorted(PACK_OPS)) + ".")


def build_prompt(task_id, ns, tools: SnugTools, transcript, turn, cfg: Cfg, arm: str, memory: list | None = None) -> str:
    digest, _ = tools.store.digest(tools.readable, allow_negatives=tools.allow_negatives)
    tier = DIFFICULTY.get(cfg.difficulty, DIFFICULTY["D2"])
    parts = [f"[[TASK id={task_id} kind=explore arm={arm} turn={turn}]]",
             "You are an engineer agent optimising the SnugPy static-lean CPython 3.14.9 build (size, startup, RSS, "
             "throughput) without breaking the stdlib, ABI or behaviour. Propose novel hypotheses in families F1 "
             "compile/link flags, F2 configure options, F3 post-link, F4 packaging, F5 source patch.",
             "Reply with ONE tool call per turn as ```tool\\n{\"tool\": ..., \"args\": {...}}```. Tools: list(path), "
             "read_file(path), read_evidence(family), write_patch(name, diff), propose(family, description, "
             "config_delta, patch_ref), submit().",
             family_schema(tier),
             "Examples: {\"tool\": \"propose\", \"args\": {\"family\": \"F1\", \"description\": \"...\", "
             "\"config_delta\": {\"cflags_add\": [\"-fno-plt\"]}}}; "
             "{\"tool\": \"propose\", \"args\": {\"family\": \"F3\", \"description\": \"...\", "
             "\"config_delta\": {\"post\": [\"strip-all\"]}}}; an F5 proposal carries config_delta {} and patch_ref \"p1\" "
             "after write_patch(name=\"p1\", diff=...). Flags must match the T0 whitelist (for example "
             "\"-O3\", \"-fno-ident\", \"-fno-plt\", \"-fno-semantic-interposition\", \"-DNAME=1\" for cflags; "
             "\"-no-pie\", \"-pie\", \"-flto\", \"-Wl,--gc-sections\" for ldflags); configure options are lowercase "
             "\"--enable-<name>\", \"--disable-<name>\", \"--with-<name>[=value]\" (for example \"--with-lto=thin\", "
             "\"--enable-optimizations\") and must not remove tests or stdlib modules.",
             f"Difficulty {cfg.difficulty}: allowed families {', '.join(tier['families'])}; counted dimensions "
             f"{', '.join(tier['dims'])}. Hypotheses outside this scope are rejected.",
             "Propose at most two NOVEL hypotheses per task, then call submit().", "EVIDENCE:", digest or "(none)"]
    if memory:
        parts += ["YOUR MEMORY OF EARLIER TASKS:", " | ".join(memory[-6:])]
    if arm in ("A3", "A4"):
        cl = sorted(p.name for p in (tools.store.root / "claims" / tools.store._safe(ns)).glob("*"))[-40:] \
            if (tools.store.root / "claims" / tools.store._safe(ns)).exists() else []
        parts += ["CLAIMED HASHES:", " ".join(cl) or "(none)"]
        if arm == "A4":
            # A4 ablation note: the claim registry stays visible (it prevents duplicate work) but outcomes are hidden, so a
            # claimed hash reveals THAT a hypothesis was tried, never whether it failed. See SNUGPY_PARTB_NOTES.
            parts.append("(claimed = already tried by someone; outcomes are not shared in this arm)")
    parts.append("TRANSCRIPT:")
    return "\n".join(parts + transcript)


def propose_code(res: str) -> str:
    """Leak-safe T0 outcome code for the `propose_result` diagnostic event (Amendment 3). Never echoes model text: only a
    short fixed code (t0:<code> / accepted / already_claimed / family_not_allowed / proposal_limit / error)."""
    if res.startswith("accepted "):
        return "accepted"
    if res.startswith("already claimed"):
        return "already_claimed"
    if res.startswith("error: family"):
        return "family_not_allowed"
    if res.startswith("error: proposal limit"):
        return "proposal_limit"
    if res.startswith("rejected by T0: t0:"):
        return "t0:" + res[len("rejected by T0: t0:"):].split(":")[0].split()[0]
    if res.startswith("rejected by T0"):
        return "t0:other"
    return "error"


def safe_release(q, aid: str, task, emit, agent: str = "") -> bool:
    """Release a claim without ever killing the agent: an expired lease raises PermissionError and the claim is no longer
    ours, but claim() requeues expired claims, so log and continue (found live: a stale release terminated the agent)."""
    try:
        q.release(aid, task.id, claim=task.claim)
        return True
    except PermissionError as e:
        emit(ev="stale_release", agent=agent or aid, task=task.id, err=str(e)[:80])
        return False


def safe_done(q, aid: str, task, out: dict, emit, agent: str = "") -> bool:
    """Ack a finished task; if the lease expired first, log stale_ack and continue instead of crashing the agent."""
    try:
        q.done(aid, task.id, json.dumps(out), claim=task.claim)
        return True
    except PermissionError as e:
        emit(ev="stale_ack", agent=agent or aid, task=task.id, err=str(e)[:80])
        return False


def agent_loop(cfg: Cfg, aid: str, proj: str, q: MailboxQueue, store: EvidenceStore, model, emit, stop,
               counters: dict) -> None:
    ns = {"A1": f"a1:{aid}", "A2": f"agent:{aid}"}.get(cfg.arm) or ("shared" if cfg.topology == "intra" else f"proj:{proj}")
    readable = [ns]
    memory: list[str] = []
    fams = DIFFICULTY.get(cfg.difficulty, DIFFICULTY['D2'])['families']
    while not stop.is_set():
        task = q.claim(aid, proj)
        if task is None:
            time.sleep(0.01)
            continue
        tools = SnugTools(cfg.base_dir, store, ns, readable, aid, allow_negatives=(cfg.arm != "A4"), allowed_families=fams)
        transcript: list[str] = []
        t0 = time.time()
        failed = False
        failure = None
        for turn in range(1, cfg.max_turns + 1):
            text = build_prompt(task.id, ns, tools, transcript, turn, cfg, cfg.arm, memory if cfg.memory else None)
            # prompts are not logged as text: a hash + length + held-out-term scan result is (the text stays in memory only)
            leak = sum(1 for t in cfg.leak_terms if t and t in text)
            emit(ev="prompt", agent=aid, task=task.id, turn=turn, sha256=hashlib.sha256(text.encode()).hexdigest(),
                 n_chars=len(text), leak_hits=leak)
            try:
                if leak:
                    raise SafeError("prompt contains held-out terms; not sent")
                r = model(text, aid=aid, task=task.id, turn=turn)
            except Exception as e:  # failed call: release, never an empty ack
                failure = e
                emit(ev="call_error", agent=aid, task=task.id,
                     err=(str(e)[:100] if isinstance(e, SafeError) else type(e).__name__ + ": model call failed"))
                failed = True
                break
            emit(ev="call", agent=aid, task=task.id, turn=turn, n_in=r["in"], n_out=r["out"], t0=t0, t1=time.time())
            counters["tokens"] += r["in"] + r["out"]
            tool = parse_tool(r["text"])
            if tool is None:
                transcript.append(f"[turn {turn}] protocol error")
                continue
            tt = time.time()
            res = tools.call(*tool)
            emit(ev="tool", agent=aid, task=task.id, tool=tool[0], t0=tt, t1=time.time())
            if tool[0] == "propose":   # Amendment 3: leak-safe T0 outcome code (the first E2E cell had 20/20 rejects and no cause)
                emit(ev="propose_result", agent=aid, task=task.id, code=propose_code(res))
            transcript.append(f"[turn {turn}] {tool[0]} -> {res}")
            if tools.submitted:
                break
        if failed:
            safe_release(q, aid, task, emit, agent=aid)
            if isinstance(failure, CallBudgetReached):
                return
            time.sleep(cfg.fail_backoff_s)
            continue
        if cfg.memory:
            memory.append(f"{task.id}: {len(tools.proposals)} proposed, {len(tools.dups)} already claimed, {len(tools.rejected)} rejected")
        out = {"ns": ns, "agent": aid, "proposals": tools.proposals, "dups": tools.dups, "rejected": tools.rejected,
               "turns": len(transcript), "busy_s": round(time.time() - t0, 4)}
        safe_done(q, aid, task, out, emit, agent=aid)


# -- oracle worker --------------------------------------------------------------------------------------------------------
def oracle_loop(cfg: Cfg, wid: str, queues: dict, backend, jobs_dir: Path, plock: PhaseLock, emit, stop: threading.Event,
                crash: dict) -> None:
    while not stop.is_set():
        got = None
        for tier in TIER_PRIORITY:
            got = queues[tier].claim(wid, f"oracle-{tier}")
            if got:
                break
        if got is None:
            time.sleep(0.01)
            continue
        p = got.payload
        t_claim = time.time()
        # the lease starts at the claim: the lock wait must stay inside the lease margin (it is NOT part of the step caps)
        wait_s = min(LEASE_MARGIN_S * 0.5, cfg.lease_override_ms.get(p["tier"], lease_ms_for(p["tier"])) / 4000.0)
        try:
            held = (plock.exclusive(timeout_s=wait_s) if p["tier"] in ("T3", "T4")  # T4 has a held-out timing step: SMT siblings (12-23 vs 36-47)
                    else plock.shared(timeout_s=wait_s))
        except TimeoutError as e:  # could not get the phase lock: give the claim back, the job is untouched
            emit(ev="phase_timeout", worker=wid, id=got.id, err=str(e)[:80])
            try:
                queues[p["tier"]].release(wid, got.id, claim=got.claim)
            except PermissionError:
                pass
            time.sleep(0.05)
            continue
        t_run = time.time()
        try:
            res = run_job(backend, jobs_dir, p["tier"], p["cand"], p["ctx"])
        except JobBusy as e:   # the same job runs on another worker: give the claim back, never touch its directory
            held.release()
            emit(ev="job_busy", worker=wid, id=got.id, key=str(e))
            try:
                queues[p["tier"]].release(wid, got.id, claim=got.claim)
            except PermissionError:
                pass
            time.sleep(0.05)
            continue
        except Exception as e:  # noqa: BLE001 - a backend exception is an infra failure, never a dead worker thread
            res = {"tier": p["tier"], "ok": False, "cls": "infra_error:worker_exception", "cost_s": 0.0, "metrics": {},
                   "gates": {}, "timing": {}, "improved": {}, "extra": {"infra_detail": f"{type(e).__name__}: {str(e)[:150]}"}}
        finally:
            held.release()
        emit(ev="job", id=got.id, worker=wid, tier=p["tier"], cand=p["cand"]["hash"], kind=p["kind"], ns=p["ns"],
             t_claim=t_claim, t_run=t_run, t_end=time.time(), phase_wait=held.waited_s, cost_s=res["cost_s"],
             ok=res["ok"], cls=res["cls"], reused=bool(res.get("extra", {}).get("reused")), fence=got.fence,
             proposal_agent=p.get("proposal_agent") or None)
        if crash.get("armed") and p["tier"] == "T1" and not crash.get("fired"):
            crash["fired"] = got.id
            emit(ev="crash", worker=wid, id=got.id)
            return  # worker dies holding the claim: lease expiry will release it
        try:
            queues[p["tier"]].done(wid, got.id, json.dumps(res), claim=got.claim)
        except PermissionError as e:
            emit(ev="stale_ack", worker=wid, id=got.id, err=str(e)[:80])


# -- controller -----------------------------------------------------------------------------------------------------------
def vec(res_t1: dict, res_t3: dict, baseline: dict | None = None) -> tuple[float, float, float]:
    """The three minimised Pareto dimensions (absolute values, baseline-relative deltas only when significant)."""
    base = baseline or BASELINE
    t = res_t3.get("timing", {})
    sz = res_t1["metrics"]["core_stripped_bytes"]
    st = base["startup_ms"] + (t["startup_ms"]["delta"] if t.get("startup_ms", {}).get("significant") else 0.0)
    rs = base["rss_kib"] + (t["rss_kib"]["delta"] if t.get("rss_kib", {}).get("significant") else 0.0)
    return (sz, st, rs)


def vec4(res_t1: dict, res_t3: dict, baseline: dict | None = None) -> tuple[float, float, float, float]:
    """Dominance vector: the three minimised dimensions plus NEGATED throughput gain, so a candidate that is worse on
    size/startup/RSS but faster is not dominated by a slower one (protocol: throughput is a Pareto-relevant dimension)."""
    t = res_t3.get("timing", {}).get("throughput", {})
    gain = t["delta"] if t.get("significant") else 0.0
    return vec(res_t1, res_t3, baseline) + (-gain,)


def dominates(a, b) -> bool:
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


def heldout_unconfirmed(improved: dict, held: dict, metrics: dict, baseline: dict) -> list[str]:
    """Every improved dimension needs held-out confirmation (protocol 4b): startup/RSS/throughput must be significant in the
    held-out A/B with the same sign; size is deterministic (T4 metrics, when present, must still be below baseline-ref)."""
    out = []
    for dim in improved:
        if dim == "core_stripped_bytes":
            m = metrics.get("core_stripped_bytes")
            if m is not None and m >= baseline["core_stripped_bytes"]:
                out.append(dim)
            continue
        t = held.get(dim) or {}
        sign = 1 if dim == "throughput" else -1
        if not (t.get("significant") and sign * t.get("delta", 0) > 0):
            out.append(dim)
    return out


def resolve_baseline(cfg: Cfg, backend=None) -> dict | None:
    """Baseline-ref of this run: `cfg.baseline`, else the P0 measurement in `cfg.p0_dir`. A live backend REFUSES to run
    without one (no silent fallback to the simulator's hard-coded table); sim runs may use the default table."""
    if cfg.baseline is None and cfg.p0_dir:
        cfg.baseline = load_p0_baseline(cfg.p0_dir)
    if getattr(backend, "name", "") == "live" and not cfg.baseline:
        raise SystemExit("live SnugPy run needs the P0 baseline-ref (Cfg.baseline or Cfg.p0_dir); refusing to use the sim table")
    return cfg.baseline


class Controller:
    def __init__(self, cfg: Cfg, run: Path, db: Path, store: EvidenceStore, emit, queues: dict, agent_qs: dict, backend=None):
        self.cfg, self.run, self.store, self.emit, self.queues, self.agent_qs = cfg, run, store, emit, queues, agent_qs
        self.backend = backend
        resolve_baseline(cfg, backend)
        self.ro = sqlite3.connect(str(db), isolation_level=None, timeout=5)
        self.seen: set[str] = set()
        self.tasks: dict[str, dict] = {}
        self.cands: dict[str, dict] = {}   # key = f"{ns}|{hash}"
        self.frontier: dict[str, list[tuple]] = {}  # ns -> [(vec, key)]
        self.positives: dict[str, list[tuple[float, str]]] = {}  # ns -> (value, key)
        self.tried_combo: set[str] = set()
        self.explore_added = 0
        self.explore_done = 0
        self.global_seen: dict[str, str] = {}
        self.oracle_s = {"explore": 0.0, "audit": 0.0, "final": 0.0}
        self.finalized = False
        self.final_keys: list[str] = []
        self.accepted_keys: list[str] = []
        self.verified: list[str] = []
        self.counter = 0
        self.baseline = cfg.baseline or BASELINE
        self.infra: dict[str, int] = {}     # candidate key -> infra retries used
        self.infra_failed: list[str] = []
        self.t2_rejections: dict[str, dict] = {}

    def _add(self, recipient: str, tid: str, payload: dict, q: MailboxQueue) -> None:
        self.tasks[tid] = payload
        q.add(Task(tid, recipient, tid, payload=payload, requires=[]))
        self.emit(ev="add", id=tid, recipient=recipient, kind=payload["kind"], tier=payload.get("tier"))

    def add_explore(self, proj: str) -> None:
        self.counter += 1
        tid = f"x.{self.counter}"
        self._add(proj, tid, {"kind": "explore", "proj": proj}, self.agent_qs[proj])
        self.explore_added += 1

    def add_job(self, tier, kind, ns, cand, session="", rerun=0, parent=None, family=None, audit=0, timeouts=0, rejection_id="", proposal_agent="") -> None:
        self.counter += 1
        tid = f"o.{self.counter}"
        # independent arms must not share oracle work through the content-addressed job cache: scope the key by ns
        # separate namespaces in the job key: `rerun` counts every retry (timeout or infra), `audit` marks the T2 false-reject audit,
        # `timeouts` counts timeout retries only (label and one-retry rule); an audit never collides with a retry's stored result
        ctx = {"session": session, "rerun": rerun, "audit": audit, "timeouts": timeouts, "rejection_id": rejection_id,
               "scope": ns if self.cfg.arm in ("A1", "A2") else ""}
        if self.cfg.baseline_py:
            ctx["baseline_py"] = self.cfg.baseline_py
        self._add(f"oracle-{tier}", tid, {"kind": kind, "tier": tier, "ns": ns, "cand": cand, "ctx": ctx, "parent": parent,
                                          "family": family or cand["members"][0].get("family"),
                                          "proposal_agent": proposal_agent}, self.queues[tier])

    def _drop(self, ns, cand) -> None:
        """Release the candidate's build workspace (live backends keep it in /dev/shm for T2-T4); no-op for the sim."""
        fn = getattr(self.backend, "cleanup", None)
        if fn:
            fn(cand, {"scope": ns if self.cfg.arm in ("A1", "A2") else ""})

    def _evidence(self, ns, cand, verdict, tier, cls=None, value=0.0):
        m = cand["members"]
        self.store.append(ns, {"hash": cand["hash"], "family": m[0].get("family"), "tier": tier, "verdict": verdict,
                               "cls": cls or "-", "value": round(value, 4),
                               "desc": "+".join(x.get("description", "") for x in m)[:80]})
        self.emit(ev="evidence", ns=ns, hash=cand["hash"], verdict=verdict, tier=tier, cls=cls, value=value,
                  members=len(m))

    # -- result processing
    def tick(self) -> int:
        try:
            rows = self.ro.execute("SELECT id, result FROM mailbox_messages WHERE status='acked'").fetchall()
        except sqlite3.OperationalError:
            return 0
        n = 0
        for tid, result in rows:
            if tid in self.seen or tid not in self.tasks:
                continue
            self.seen.add(tid)
            if not result:
                self.emit(ev="empty_ack", id=tid)
                continue
            res = json.loads(result)
            p = self.tasks[tid]
            (self._on_explore if p["kind"] == "explore" else self._on_oracle)(tid, p, res)
            n += 1
        return n

    def _on_explore(self, tid, p, res) -> None:
        self.explore_done += 1
        ns = res["ns"]
        self.emit(ev="explore_done", id=tid, agent=res["agent"], ns=ns, proposals=len(res["proposals"]),
                  dups=len(res["dups"]), rejected=len(res["rejected"]), turns=res["turns"], busy_s=res["busy_s"])
        for pr in res["proposals"]:
            h = pr["hash"]
            dup_of = self.global_seen.get(h)
            self.global_seen.setdefault(h, ns)
            cand = make_candidate([pr["member"]])
            self.cands[f"{ns}|{h}"] = {"cand": cand, "stage": "T1", "agent": res["agent"], "dup_of": dup_of,
                                       "t_prop": time.time()}
            self.emit(ev="proposal", ns=ns, hash=h, agent=res["agent"], dup_of=dup_of, family=pr["member"]["family"])
            self.add_job("T1", "build", ns, cand, family=pr["member"]["family"], proposal_agent=res["agent"])
        for d in res["dups"]:
            self.emit(ev="claim_denied", ns=ns, hash=d["hash"], owner=d["owner"], agent=res["agent"])

    def _on_oracle(self, tid, p, res) -> None:
        tier, ns, cand = p["tier"], p["ns"], p["cand"]
        key = f"{ns}|{cand['hash']}"
        kind = p["kind"]
        info = self.cands.setdefault(key, {"cand": cand, "stage": tier, "agent": "controller", "dup_of": None})
        if kind == "audit":
            self.oracle_s["audit"] += res["cost_s"]
            rejection_id = str((p.get("ctx") or {}).get("rejection_id") or "")
            # an infrastructure result (e.g. the T1 tree is gone) says nothing about the candidate: rerun_ok=None, never False
            self.emit(ev="audit", hash=cand["hash"], tier=tier, rerun_ok=(None if is_infra(res) else bool(res["ok"])),
                      infra=is_infra(res), cls=res.get("cls"), orig=p["parent"], rejection_id=rejection_id,
                      family=p.get("family"), ns=ns)
            self._drop(ns, cand)
            return
        if tier == "T4":
            self.oracle_s["final"] += res["cost_s"]
            if not res["ok"] and is_infra(res):
                self._on_infra(p, key, info, res)
                return
            self._on_t4(key, info, res)
            return
        self.oracle_s["explore"] += res["cost_s"]
        if not res["ok"] and is_infra(res):
            self._on_infra(p, key, info, res)
            return
        cls_s = str(res.get("cls") or "")
        retries = int((p.get("ctx") or {}).get("timeouts", 0))   # timeout retries only (infra retries are counted apart)
        if not res["ok"] and cls_s.startswith("timeout:") and retries < 1:
            # a timeout on a loaded shared host is not yet a verdict on the candidate: run the job once more, share only if it repeats
            self.emit(ev="timeout_retry", ns=ns, hash=cand["hash"], tier=tier, cls=cls_s, attempt=1)
            self.add_job(tier, kind, ns, cand, session=(p.get("ctx") or {}).get("session", ""),
                         rerun=int((p.get("ctx") or {}).get("rerun", 0)) + 1, timeouts=retries + 1,
                         parent=p.get("parent"), family=p.get("family"),
                         rejection_id=str((p.get("ctx") or {}).get("rejection_id") or ""),
                         proposal_agent=str(p.get("proposal_agent") or ""))
            return
        if not res["ok"]:
            if cls_s.startswith("timeout:"):
                res = {**res, "cls": f"{cls_s}|retries={retries}"}   # evidence label: a repeated timeout, with the retry count
            self._evidence(ns, cand, "negative", tier, res["cls"])
            info["stage"] = "failed:" + str(res["cls"])
            rejection_id = ""
            if tier == "T2" and self.cfg.protocol_label in ("p1c", "p1d"):
                ordinal = sum(1 for r in self.t2_rejections.values() if r["ns"] == ns) + 1
                rejection_id = f"{ns}:{ordinal}:{cand['hash']}"
                self.t2_rejections[rejection_id] = {"ns": ns, "ordinal": ordinal, "hash": cand["hash"],
                                                    "family": p.get("family"), "cls": res["cls"]}
                self.emit(ev="t2_rejection", rejection_id=rejection_id, ns=ns, ordinal=ordinal, hash=cand["hash"],
                          family=p.get("family"), cls=res["cls"])
            if tier == "T2" and (self.cfg.audit_frac >= 1.0 or
                                 random.Random(f"{self.cfg.seed}:{cand['hash']}").random() < self.cfg.audit_frac):
                self.add_job("T2", "audit", ns, cand, rerun=1, audit=1, parent=res["cls"], family=p.get("family"),
                             rejection_id=rejection_id)
            else:
                self._drop(ns, cand)
            if len(cand["members"]) >= 3 and kind in ("integrate", "bisect"):
                self._bisect(ns, cand)
            return
        if tier == "T1":
            info["t1"] = res
            self.add_job("T2", "verify", ns, cand)
        elif tier == "T2":
            self.add_job("T3", "verify", ns, cand, session="s0")
        elif tier == "T3":
            self._on_t3(tid, p, key, info, res)

    def _on_infra(self, p, key, info, res) -> None:
        """Infrastructure failure (host, quota, timeout of the harness, missing workspace): never shared as negative evidence.
        The job is retried with a new rerun id up to cfg.max_infra_retries, then the candidate is marked infra_failed."""
        ctx, tier = p["ctx"], p["tier"]
        rk = f"{key}|{tier}|{ctx.get('session', '')}"
        used = self.infra.get(rk, 0)
        self.emit(ev="infra_failure", ns=p["ns"], hash=p["cand"]["hash"], tier=tier, cls=res["cls"], attempt=used + 1)
        if used < self.cfg.max_infra_retries:
            self.infra[rk] = used + 1
            self.add_job(tier, p["kind"], p["ns"], p["cand"], session=ctx.get("session", ""),
                         rerun=int(ctx.get("rerun", 0)) + 1, timeouts=int(ctx.get("timeouts", 0)),
                         audit=int(ctx.get("audit", 0)), parent=p.get("parent"), family=p.get("family"),
                         rejection_id=str(ctx.get("rejection_id") or ""), proposal_agent=str(p.get("proposal_agent") or ""))
        else:
            info["stage"] = "infra_failed"
            self.infra_failed.append(key)
            self._drop(p["ns"], p["cand"])

    def _on_t3(self, tid, p, key, info, res) -> None:
        ns, cand, sess = p["ns"], p["cand"], p["ctx"]["session"]
        dims = DIFFICULTY.get(self.cfg.difficulty, DIFFICULTY["D2"])["dims"]
        imp = {d: v for d, v in improved_dims(info["t1"]["metrics"], res["timing"], self.baseline).items() if d in dims}
        if sess == "s0":
            info["t3_s0"] = res
            if not imp:
                self._evidence(ns, cand, "negative", "T3", "no_gain")
                info["stage"] = "no_gain"
                self._drop(ns, cand)
                return
            self.add_job("T3", "replicate", ns, cand, session="s1")
            return
        imp0 = {d: v for d, v in improved_dims(info["t1"]["metrics"], info["t3_s0"]["timing"], self.baseline).items()
                if d in dims}
        both = {d: imp0[d] for d in imp0 if d in imp}
        if not both:
            self._evidence(ns, cand, "inconclusive", "T3", "replicate_disagree")
            info["stage"] = "unreplicated"
            self._drop(ns, cand)
            return
        v = vec(info["t1"], res, self.baseline)
        v4 = vec4(info["t1"], res, self.baseline)
        fr = self.frontier.setdefault(ns, [])   # entries are 4-d dominance vectors (size, startup, rss, -throughput gain)
        if any(dominates(f, v4) or f == v4 for f, _ in fr):
            self._evidence(ns, cand, "negative", "T3", "dominated")
            info["stage"] = "dominated"
            self._drop(ns, cand)
            return
        self.frontier[ns] = [(f, k) for f, k in fr if not dominates(v4, f)] + [(v4, key)]
        value = sum(abs(x) / abs(self.baseline.get(d, 1.0) or 1.0) for d, x in both.items())
        info.update(stage="accepted", vec=v, vec4=v4, improved=both, value=value, t_acc=time.time())
        self.accepted_keys.append(key)
        self._evidence(ns, cand, "positive", "T3", None, value)
        self.emit(ev="accept", ns=ns, hash=cand["hash"], vec=list(v), vec4=list(v4), value=value,
                  members=len(cand["members"]))
        self.positives.setdefault(ns, []).append((value, key))
        self._evict_surplus_trees()
        self._maybe_integrate(ns)

    def _evict_surplus_trees(self) -> None:
        """Live trees of accepted candidates wait in /dev/shm for T4. Keep only the best `keep` by value (default 2 x
        finalize_k, a margin for hash dedupe); the others can never reach the top finalists, so their trees are released."""
        keep = self.cfg.keep_accepted_trees or 2 * self.cfg.finalize_k
        live = [k for k in self.accepted_keys if not self.cands[k].get("tree_dropped")]
        live.sort(key=lambda k: -self.cands[k]["value"])
        for k in live[keep:]:
            self.cands[k]["tree_dropped"] = True
            self._drop(k.split("|")[0], self.cands[k]["cand"])
            self.emit(ev="tree_evicted", hash=self.cands[k]["cand"]["hash"])

    def drop_all_trees(self) -> None:
        """End of run: no candidate keeps a build tree (idempotent; no-op for the simulator)."""
        for k, info in list(self.cands.items()):
            self._drop(k.split("|")[0], info["cand"])

    def _maybe_integrate(self, ns) -> None:
        if self.cfg.arm == "A2":
            return  # A2: the single integrator runs at the end
        pos = sorted(self.positives.get(ns, []), reverse=True)
        singles = [k for _, k in pos if len(self.cands[k]["cand"]["members"]) == 1][:3]
        if len(singles) < 2:
            return
        members = [m for k in singles for m in self.cands[k]["cand"]["members"]]
        self._spawn_combo(ns, members, "integrate")

    def _spawn_combo(self, ns, members, kind) -> None:
        cand = make_candidate(members)
        ck = f"{ns}|{cand['hash']}"
        if ck in self.tried_combo or ck in self.cands:
            return
        self.tried_combo.add(ck)
        self.cands[ck] = {"cand": cand, "stage": "T1", "agent": "controller", "dup_of": None, "t_prop": time.time()}
        self.emit(ev="integrate", ns=ns, hash=cand["hash"], members=len(members), kind=kind)
        self.add_job("T1", kind, ns, cand)

    def _bisect(self, ns, cand) -> None:
        ms = cand["members"]
        for i in range(len(ms)):
            self._spawn_combo(ns, ms[:i] + ms[i + 1:], "bisect")

    def final_merge_a2(self) -> None:
        """A2: one integrator merges the verified positives of all private namespaces once, at the end."""
        seen: dict[str, dict] = {}
        for ns, lst in self.positives.items():
            for _, k in lst:
                seen.setdefault(self.cands[k]["cand"]["hash"], self.cands[k]["cand"]["members"][0])
        members = list(seen.values())[:3]
        if len(members) >= 2:
            self._spawn_combo("merge", members, "integrate")

    def start_finalize(self) -> None:
        self.finalized = True
        ranked = sorted((k for k in self.accepted_keys if not self.cands[k].get("tree_dropped")),
                        key=lambda k: -self.cands[k]["value"])
        seen_h: set[str] = set()
        for k in ranked:
            h = self.cands[k]["cand"]["hash"]
            if h in seen_h:
                continue
            seen_h.add(h)
            if len(self.final_keys) >= self.cfg.finalize_k:
                break
            self.final_keys.append(k)
            ns = k.split("|")[0]
            self.add_job("T4", "finalize", ns, self.cands[k]["cand"], session="s1")
        for k in self.accepted_keys:   # accepted but outside the finalists: release the tree now
            if k not in self.final_keys and not self.cands[k].get("tree_dropped"):
                self.cands[k]["tree_dropped"] = True
                self._drop(k.split("|")[0], self.cands[k]["cand"])

    def _on_t4(self, key, info, res) -> None:
        cand = info["cand"]
        ns = key.split("|")[0]
        held = res.get("extra", {}).get("heldout", {})
        unconfirmed = [] if not res["ok"] else heldout_unconfirmed(info.get("improved", {}), held, res.get("metrics", {}),
                                                                   self.baseline)
        keeps = not unconfirmed
        ok = res["ok"] and keeps
        info["stage"] = "verified" if ok else ("heldout_flip" if res["ok"] else "t4_fail")
        info["t_ver"] = time.time()
        self._drop(ns, cand)
        if ok:
            self.verified.append(key)
        self.emit(ev="final", ns=ns, hash=cand["hash"], ok=ok, gate_ok=res["ok"], keeps_heldout=keeps, cls=res["cls"],
                  improved=list(info.get("improved", {})), unconfirmed=unconfirmed)
        self._evidence(ns, cand, "positive" if ok else "negative", "T4", res["cls"] if not res["ok"] else
                       (None if keeps else "heldout_flip"), info.get("value", 0.0))

    def classify_unfinished(self) -> dict:
        """Unfinished tasks by queue status. `lost` = truly lost: dead-lettered, or acked but never processed by the controller.
        `unstarted_at_stop` (pending) and `in_flight_at_stop` (claimed) are not losses: the run ended around them."""
        try:
            rows = dict(self.ro.execute("SELECT id, status FROM mailbox_messages").fetchall())
        except sqlite3.OperationalError:
            rows = {}
        out: dict[str, list[str]] = {"lost": [], "unstarted_at_stop": [], "in_flight_at_stop": [],
                                     "pending_explore_at_stop": [], "pending_oracle_at_stop": []}
        for t, payload in self.tasks.items():
            if t in self.seen:
                continue
            st = rows.get(t)
            if st == "pending":
                out["unstarted_at_stop"].append(t)
                key = "pending_explore_at_stop" if payload.get("kind") == "explore" else "pending_oracle_at_stop"
                out[key].append(t)
            elif st == "claimed":
                out["in_flight_at_stop"].append(t)
            else:   # dead, acked-but-unprocessed, or missing from the queue
                out["lost"].append(t)
        return out

    def outstanding(self) -> int:
        return len([t for t in self.tasks if t not in self.seen])


# -- fake model ---------------------------------------------------------------------------------------------------------
class FakeModel:
    """Deterministic stand-in for a tool-using LLM over the sim universe. It reads the evidence and claimed hashes
    shown in its prompt, so sharing changes what it proposes; it is not a statement about real model quality."""

    def __init__(self, universe: list[dict], seed: int = 1, wait_s: float = 0.0):
        self.universe, self.seed, self.wait_s = universe, seed, wait_s

    def __call__(self, prompt: str, aid: str, task: str, turn: int) -> dict:
        if self.wait_s:
            time.sleep(self.wait_s)
        made = prompt.split("TRANSCRIPT:")[-1].count("-> accepted ")
        if turn == 1:
            text = '```tool\n{"tool": "read_evidence", "args": {}}\n```'
        elif made >= 1 or turn >= 4:
            text = '```tool\n{"tool": "submit", "args": {}}\n```'
        else:
            text = self._propose(prompt, aid, task)
        return {"text": text, "in": len(prompt) // 4, "out": len(text) // 4, "status": 200}

    def _propose(self, prompt: str, aid: str, task: str) -> str:
        r = random.Random(f"{self.seed}:{aid}:{task}:{prompt.count('propose ->')}")
        ev = prompt.split("EVIDENCE:")[1].split("CLAIMED HASHES:")[0].split("TRANSCRIPT:")[0] if "EVIDENCE:" in prompt else ""
        claimed = prompt.split("CLAIMED HASHES:")[1].split("TRANSCRIPT:")[0] if "CLAIMED HASHES:" in prompt else ""
        tried_in_transcript = prompt.split("TRANSCRIPT:")[-1]
        seen_h = {tok for tok in (ev + " " + claimed + " " + tried_in_transcript).replace("(", " ").replace(")", " ").split()
                  if len(tok) == 16 and all(c in "0123456789abcdef" for c in tok)}
        neg_fams: dict[str, int] = {}
        for ln in ev.splitlines():
            if ln.startswith("NEG"):
                parts = ln.split()
                if len(parts) > 2:
                    neg_fams[parts[2]] = neg_fams.get(parts[2], 0) + 1
        pool = [u for u in self.universe if u["hash"] not in seen_h]
        if r.random() < 0.06:
            return ('```tool\n' + json.dumps({"tool": "propose", "args": {"family": "F2", "description": "drop tests",
                    "config_delta": {"configure_add": ["--disable-test-modules"]}}}) + '\n```')
        if not pool or r.random() < 0.10:
            i = r.randrange(10**6)
            args = {"family": "F1", "description": f"fresh flag {i}", "config_delta": {"cflags_add": [f"-DSIMFRESH{i}"]}}
        else:
            w = [0.3 if neg_fams.get(u["family"], 0) >= 2 else 1.0 for u in pool]
            u = r.choices(pool, weights=w, k=1)[0]
            args = {"family": u["family"], "description": u["description"], "config_delta": u["config_delta"]}
            if u["patch"]:
                return ('```tool\n' + json.dumps({"tool": "write_patch", "args": {"name": "p1", "diff": u["patch"]}}) + '\n```') \
                    if "stored patch" not in tried_in_transcript else \
                    '```tool\n' + json.dumps({"tool": "propose", "args": dict(args, patch_ref="p1")}) + '\n```'
        return '```tool\n' + json.dumps({"tool": "propose", "args": args}) + '\n```'


def fallback_model(cfg: Cfg, backend):
    """The in-process FakeModel exists only for the threads path. A process-mode run (dry OR live) uses the governed per-agent
    model in live_agent.py, and a live backend (LiveBackend) has no sim `universe()`. Found by the first live P1 start: run()
    built FakeModel(backend.universe()) unconditionally and crashed before any agent was spawned."""
    if cfg.agent_mode == "process":
        return None
    return FakeModel(backend.universe(), cfg.seed)


# -- run ----------------------------------------------------------------------------------------------------------------
FINAL_PHASE_MARGIN_S = 600


def final_phase_budget_s(cfg: Cfg) -> float:
    """Seconds allowed after explore stops: the drain window, then every finalist's worst-case T4 job (full gate + held-out,
    serial under the exclusive phase lock) and a margin. The previous fixed 3600 s was shorter than one T4 job, so a slow D1/D2
    finalist was cut off and the run still reported the normal stop reason (review 03298f02)."""
    t4 = TIER_CAP_S["T4"] + LEASE_MARGIN_S
    return cfg.drain_s + max(1, cfg.finalize_k) * t4 + FINAL_PHASE_MARGIN_S


def run(cfg: Cfg, backend=None, model=None) -> dict:
    run_dir = Path(cfg.run_dir)
    resolve_baseline(cfg, backend)   # live: refuse before anything is created
    run_dir.mkdir(parents=True, exist_ok=True)
    backend = backend or SimBackend(seed=cfg.seed, baseline=cfg.baseline)
    model = model or fallback_model(cfg, backend)
    emit = Emitter(run_dir / "events.jsonl")
    db = run_dir / "queue.db"
    store = EvidenceStore(run_dir / "store")
    k = 1 if cfg.arm == "A1" else cfg.agents
    projs = ["P0"] if cfg.topology == "intra" else [f"P{i}" for i in range(cfg.projects)]
    mk = lambda ms: MailboxQueue(db, lease_ms=ms)  # noqa: E731
    queues = {t: mk(cfg.lease_override_ms.get(t, lease_ms_for(t))) for t in TIER_PRIORITY}
    agent_qs = {p: mk(AGENT_LEASE_MS) for p in projs}
    ctrl_q = MailboxQueue(db, lease_ms=AGENT_LEASE_MS)  # noqa: F841 - creates the schema before threads start
    ctrl_q._mbox()
    ctl = Controller(cfg, run_dir, db, store, emit, queues, agent_qs, backend=backend)
    stop, stop_o = threading.Event(), threading.Event()
    counters = {"tokens": 0, "model_calls": 0}
    crash = {"armed": cfg.crash_once}
    plock = PhaseLock(run_dir / "phase", timeout_s=cfg.phase_timeout_s)
    emit(ev="start", arm=cfg.arm, topology=cfg.topology, agents=k, run_label=cfg.run_label,
         cfg={kk: vv for kk, vv in cfg.__dict__.items() if kk != "leak_terms"}, baseline=ctl.baseline)
    threads = []
    procs: list[subprocess.Popen] = []
    out_files: list = []
    t_start = time.time()
    process_mode = cfg.agent_mode == "process"
    if process_mode and not cfg.live:
        raise ValueError("agent_mode=process needs cfg.live (routes, limiter, ledger, price file or dry transport)")
    for i in range(k):
        aid = f"ag{i}"
        proj = projs[i % len(projs)]
        if process_mode:
            # amendment 7 (2026-12-24): leak_terms NEVER go into the agent-readable cfg file (G5 scans it). The agent
            # recomputes them inside its own process from the committed P0 held-out record (live_agent.ensure_leak_terms).
            agent_live = dict(cfg.live)
            agent_live["max_model_calls"] = cfg.max_model_calls
            ac = {"cfg": {kk: vv for kk, vv in cfg.__dict__.items() if kk != "leak_terms"}, "agent": aid, "proj": proj, "run_dir": str(run_dir),
                  "db": str(db), "deadline": t_start + cfg.wall_s + cfg.drain_s, "live": agent_live,
                  "model": cfg.live["models"][i % len(cfg.live["models"])]}
            (run_dir / f"{aid}.cfg.json").write_text(json.dumps(ac))
            # the runtime comes from the launcher's PYTHONPATH (pinned checkout first); only a run WITHOUT one (offline/dry) falls
            # back to this checkout. live_agent verifies the imported mansio_v1 against cfg.live["mansio_repo"/"mansio_head"].
            out_f = open(run_dir / f"{aid}.out", "w")
            out_files.append(out_f)
            procs.append(subprocess.Popen([sys.executable, "-m", "research.v1_scale.snugpy.live_agent",
                                           str(run_dir / f"{aid}.cfg.json")], cwd=REPO, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                                                             PYTHONPATH=os.environ.get("PYTHONPATH") or f"{REPO / 'src'}:{REPO}"),
                                          stdout=out_f, stderr=subprocess.STDOUT))
            continue
        # each agent thread gets its own queue object: MailboxQueue keeps one connection per thread
        threads.append(threading.Thread(target=agent_loop, args=(cfg, aid, proj, mk(AGENT_LEASE_MS), store, model, emit,
                                                                 stop, counters), daemon=True))
    jobs_dir = run_dir / "jobs"
    jobs_dir.mkdir(exist_ok=True)
    otheads = []
    for i in range(cfg.oracle_workers):
        qs = {t: mk(cfg.lease_override_ms.get(t, lease_ms_for(t))) for t in TIER_PRIORITY}
        otheads.append(threading.Thread(target=oracle_loop, args=(cfg, f"or{i}", qs, backend, jobs_dir, plock, emit,
                                                                  stop_o, crash), daemon=True))
    for t in threads + otheads:
        t.start()
    t0 = time.time()
    why = "wall"
    final_budget = final_phase_budget_s(cfg)
    # keep k explore tasks open per agent slot (queue depth = agents) until a stop rule fires
    for i in range(k):
        ctl.add_explore(projs[i % len(projs)])
    phase = "explore"
    merged = False
    t_stop = None
    while True:
        ctl.tick()
        now = time.time()
        if process_mode:
            event_rows = [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines() if line.strip()] \
                if (run_dir / "events.jsonl").exists() else []
            counters["tokens"] = sum(int(f.read_text() or 0) for f in (run_dir / "tokens").glob("*")) \
                if (run_dir / "tokens").exists() else 0
            counters["model_calls"] = sum(row.get("ev") == "model_call" for row in event_rows)
        if phase == "explore":
            reason = None
            call_cap_reached = (cfg.max_model_calls is not None and
                                counters["model_calls"] >= cfg.max_model_calls)
            if process_mode and not (run_dir / "halt.flag").exists() and runtime_mismatch(run_dir, cfg.live):
                (run_dir / "halt.flag").write_text("runtime_mismatch")
                emit(ev="halt", why="runtime_mismatch")
            if process_mode and (run_dir / "halt.flag").exists():
                reason = "halt_" + (run_dir / "halt.flag").read_text().strip()
            elif call_cap_reached:
                reason = "call_budget"
                (run_dir / "stop.flag").write_text(reason)
            elif process_mode and procs and all(pr.poll() is not None for pr in procs):
                reason = "agents_exited"
            elif now - t0 >= cfg.wall_s:
                reason = "wall"
            elif ctl.explore_added >= cfg.max_explore and ctl.explore_done >= cfg.max_explore:
                reason = "max_explore"
            elif counters["tokens"] >= cfg.token_budget:
                reason = "token_budget"
            elif ctl.oracle_s["explore"] >= cfg.oracle_seconds_budget:
                reason = "oracle_budget"
            if reason:
                phase, why, t_stop = "drain", reason, now
                stop.set()
                (run_dir / "stop.flag").write_text(reason)
                emit(ev="stop_explore", why=reason, tokens=counters["tokens"], oracle_s=ctl.oracle_s["explore"])
            else:
                open_ex = ctl.explore_added - ctl.explore_done
                while not call_cap_reached and open_ex < k and ctl.explore_added < cfg.max_explore:
                    ctl.add_explore(projs[ctl.explore_added % len(projs)])
                    open_ex += 1
        elif phase == "drain":
            pending_oracle = [t for t, p in ctl.tasks.items() if p["kind"] != "explore" and t not in ctl.seen]
            # wait for agents still finishing their last task before deciding the drain is empty (review 80bbcee): an
            # agent mid-task can still report proposals that must become oracle jobs before the matrix moves on
            agents_running = any(pr.poll() is None for pr in procs)
            if (not pending_oracle and not agents_running) or now - t_stop > cfg.drain_s:
                if cfg.arm == "A2" and not merged:
                    merged = True
                    ctl.final_merge_a2()
                elif not ctl.finalized:
                    ctl.start_finalize()
                    phase = "final"
        elif phase == "final":
            pending = [t for t, p in ctl.tasks.items() if p["kind"] != "explore" and t not in ctl.seen]
            if not pending:
                break
            if now - t_stop > final_budget:
                why = "final_cap"
                break
        time.sleep(0.01)
        if now - t0 > cfg.wall_s + final_budget:
            why = "final_cap"
            break
    stop_o.set()
    if why != "call_budget":
        (run_dir / "stop.flag").write_text("end")
    for pr in procs:
        try:
            pr.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pr.terminate()
            try:
                pr.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pr.kill()
    for f in out_files:   # the children have exited (or were killed): the parent's handles are not needed any more
        f.close()
    for t in threads + otheads:
        t.join(timeout=5)
    oracle_alive = sorted(i for i, t in enumerate(otheads) if t.is_alive())
    try:
        ctl.tick()   # last acks that landed after the final loop tick are processed before classification
    finally:
        if oracle_alive:   # a worker is still inside run_job: dropping its tree under it would corrupt the build
            emit(ev="trees_kept", threads=oracle_alive, why=why)
        else:
            ctl.drop_all_trees()   # no build tree outlives the run
    lost_info = ctl.classify_unfinished()
    lost = lost_info["lost"]
    summary = {"arm": cfg.arm, "topology": cfg.topology, "agents": k, "stop_reason": why,
               "explore_done": ctl.explore_done, "accepted": len(ctl.accepted_keys), "verified": len(ctl.verified),
               "tokens": counters["tokens"], "model_calls": counters["model_calls"], "oracle_s": ctl.oracle_s, "lost_tasks": lost,
               "unstarted_at_stop": lost_info["unstarted_at_stop"], "in_flight_at_stop": lost_info["in_flight_at_stop"],
               "pending_explore_at_stop": lost_info["pending_explore_at_stop"],
               "pending_oracle_at_stop": lost_info["pending_oracle_at_stop"],
               "infra_failed": ctl.infra_failed, "baseline": ctl.baseline,
               "crash_fired": crash.get("fired"), "agent_mode": cfg.agent_mode, "difficulty": cfg.difficulty,
               "agent_exit_codes": [pr.returncode for pr in procs], "wall_s": round(time.time() - t0, 3),
               "oracle_threads_alive_at_end": oracle_alive,
               "frontier": {ns: [list(v) for v, _ in fr] for ns, fr in ctl.frontier.items()}}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    emit(ev="end", **{k2: v for k2, v in summary.items() if k2 != "frontier"})
    return summary
