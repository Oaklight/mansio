"""SnugPy flagship run: agents (threads here; one process per agent in live mode is a documented gap), oracle workers
(per-tier MailboxQueue with the tier lease), and the deterministic controller. Arms A1-A4, topologies intra/inter.

Task kinds in the queue (all in one SQLite WAL file):
  explore            recipient `proj:<p>`        claimed by agents (short lease; the agent runs model turns only)
  oracle T1..T4      recipient `oracle-<tier>`   claimed by oracle workers (lease = tier cap + margin, idempotent jobs)
The controller reads acked results (single source of truth), writes evidence, applies the fixed spawn rules
(T1->T2->T3->replicate, integrate, bisect, finalize) and enforces the stop rules."""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.oracle_backend import (BASELINE, SimBackend, improved_dims, lease_ms_for,
                                                     make_candidate)
from research.v1_scale.snugpy.phaselock import PhaseLock
from research.v1_scale.snugpy.tools_snugpy import SnugTools, parse_tool

ARMS = ("A1", "A2", "A3", "A4")
TOPOLOGIES = ("intra", "inter")
TIER_PRIORITY = ("T4", "T3", "T2", "T1")
AGENT_LEASE_MS = 120000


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
    audit_frac: float = 0.25
    max_turns: int = 6
    seed: int = 1
    drain_s: float = 30.0
    lease_override_ms: dict = field(default_factory=dict)
    crash_once: bool = False
    base_dir: str | None = None


def run_job(backend, jobs_dir: Path, tier: str, cand: dict, ctx: dict, emit=None) -> dict:
    """Content-addressed idempotent job: a finished result is reused; a partial directory is discarded."""
    scope = hashlib.sha256(ctx.get("scope", "").encode()).hexdigest()[:6] if ctx.get("scope") else ""
    key = f"{tier.lower()}-{cand['hash']}-{ctx.get('session', '')}-r{ctx.get('rerun', 0)}" + (f"-{scope}" if scope else "")
    d = jobs_dir / key
    res_path = d / "result.json"
    if res_path.exists():
        r = json.loads(res_path.read_text())
        r.setdefault("extra", {})["reused"] = True
        return r
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    r = backend.run(tier, cand, ctx)
    tmp = d / "result.json.tmp"
    tmp.write_text(json.dumps(r))
    tmp.replace(res_path)
    return r


class Emitter:
    def __init__(self, path: Path):
        self.f, self.lock = open(path, "a", buffering=1), threading.Lock()

    def __call__(self, **kw):
        kw.setdefault("t", time.time())
        with self.lock:
            self.f.write(json.dumps(kw, sort_keys=True) + "\n")


# -- agent --------------------------------------------------------------------------------------------------------------
def build_prompt(task_id, ns, tools: SnugTools, transcript, turn, cfg: Cfg, arm: str) -> str:
    digest, _ = tools.store.digest(tools.readable, allow_negatives=tools.allow_negatives)
    parts = [f"[[TASK id={task_id} kind=explore arm={arm} turn={turn}]]",
             "You are an engineer agent optimising the SnugPy static-lean CPython 3.14.9 build (size, startup, RSS, "
             "throughput) without breaking the stdlib, ABI or behaviour. Propose novel hypotheses in families F1 "
             "compile/link flags, F2 configure options, F3 post-link, F4 packaging, F5 source patch.",
             "Reply with ONE tool call per turn as ```tool\\n{\"tool\": ..., \"args\": {...}}```. Tools: list(path), "
             "read_file(path), read_evidence(family), write_patch(name, diff), propose(family, description, "
             "config_delta, patch_ref), submit().", "EVIDENCE:", digest or "(none)"]
    if arm in ("A3", "A4"):
        cl = sorted(p.name for p in (tools.store.root / "claims" / tools.store._safe(ns)).glob("*"))[-40:] \
            if (tools.store.root / "claims" / tools.store._safe(ns)).exists() else []
        parts += ["CLAIMED HASHES:", " ".join(cl) or "(none)"]
    parts.append("TRANSCRIPT:")
    return "\n".join(parts + transcript)


def agent_loop(cfg: Cfg, aid: str, proj: str, q: MailboxQueue, store: EvidenceStore, model, emit, stop: threading.Event,
               counters: dict) -> None:
    ns = {"A1": f"a1:{aid}", "A2": f"agent:{aid}"}.get(cfg.arm) or ("shared" if cfg.topology == "intra" else f"proj:{proj}")
    readable = [ns]
    while not stop.is_set():
        task = q.claim(aid, proj)
        if task is None:
            time.sleep(0.01)
            continue
        tools = SnugTools(cfg.base_dir, store, ns, readable, aid, allow_negatives=(cfg.arm != "A4"))
        transcript: list[str] = []
        t0 = time.time()
        failed = False
        for turn in range(1, cfg.max_turns + 1):
            text = build_prompt(task.id, ns, tools, transcript, turn, cfg, cfg.arm)
            try:
                r = model(text, aid=aid, task=task.id, turn=turn)
            except Exception as e:  # failed call: release, never an empty ack
                emit(ev="call_error", agent=aid, task=task.id, err=str(e)[:100])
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
            transcript.append(f"[turn {turn}] {tool[0]} -> {res}")
            if tools.submitted:
                break
        if failed:
            q.release(aid, task.id, claim=task.claim)
            time.sleep(0.05)
            continue
        out = {"ns": ns, "agent": aid, "proposals": tools.proposals, "dups": tools.dups, "rejected": tools.rejected,
               "turns": len(transcript), "busy_s": round(time.time() - t0, 4)}
        q.done(aid, task.id, json.dumps(out), claim=task.claim)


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
        held = plock.exclusive() if p["tier"] == "T3" else plock.shared()
        t_run = time.time()
        try:
            res = run_job(backend, jobs_dir, p["tier"], p["cand"], p["ctx"])
        finally:
            held.release()
        emit(ev="job", id=got.id, worker=wid, tier=p["tier"], cand=p["cand"]["hash"], kind=p["kind"], ns=p["ns"],
             t_claim=t_claim, t_run=t_run, t_end=time.time(), phase_wait=held.waited_s, cost_s=res["cost_s"],
             ok=res["ok"], cls=res["cls"], reused=bool(res.get("extra", {}).get("reused")), fence=got.fence)
        if crash.get("armed") and p["tier"] == "T1" and not crash.get("fired"):
            crash["fired"] = got.id
            emit(ev="crash", worker=wid, id=got.id)
            return  # worker dies holding the claim: lease expiry will release it
        try:
            queues[p["tier"]].done(wid, got.id, json.dumps(res), claim=got.claim)
        except PermissionError as e:
            emit(ev="stale_ack", worker=wid, id=got.id, err=str(e)[:80])


# -- controller -----------------------------------------------------------------------------------------------------------
def vec(res_t1: dict, res_t3: dict) -> tuple[float, float, float]:
    t = res_t3.get("timing", {})
    sz = res_t1["metrics"]["core_stripped_bytes"]
    st = BASELINE["startup_ms"] + (t["startup_ms"]["delta"] if t.get("startup_ms", {}).get("significant") else 0.0)
    rs = BASELINE["rss_kib"] + (t["rss_kib"]["delta"] if t.get("rss_kib", {}).get("significant") else 0.0)
    return (sz, st, rs)


def dominates(a, b) -> bool:
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


class Controller:
    def __init__(self, cfg: Cfg, run: Path, db: Path, store: EvidenceStore, emit, queues: dict, agent_qs: dict):
        self.cfg, self.run, self.store, self.emit, self.queues, self.agent_qs = cfg, run, store, emit, queues, agent_qs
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

    def _add(self, recipient: str, tid: str, payload: dict, q: MailboxQueue) -> None:
        self.tasks[tid] = payload
        q.add(Task(tid, recipient, tid, payload=payload, requires=[]))
        self.emit(ev="add", id=tid, recipient=recipient, kind=payload["kind"], tier=payload.get("tier"))

    def add_explore(self, proj: str) -> None:
        self.counter += 1
        tid = f"x.{self.counter}"
        self._add(proj, tid, {"kind": "explore", "proj": proj}, self.agent_qs[proj])
        self.explore_added += 1

    def add_job(self, tier, kind, ns, cand, session="", rerun=0, parent=None, family=None) -> None:
        self.counter += 1
        tid = f"o.{self.counter}"
        # independent arms must not share oracle work through the content-addressed job cache: scope the key by ns
        ctx = {"session": session, "rerun": rerun, "scope": ns if self.cfg.arm in ("A1", "A2") else ""}
        self._add(f"oracle-{tier}", tid, {"kind": kind, "tier": tier, "ns": ns, "cand": cand, "ctx": ctx, "parent": parent,
                                          "family": family or cand["members"][0].get("family")}, self.queues[tier])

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
            self.add_job("T1", "build", ns, cand, family=pr["member"]["family"])
        for d in res["dups"]:
            self.emit(ev="claim_denied", ns=ns, hash=d["hash"], owner=d["owner"], agent=res["agent"])

    def _on_oracle(self, tid, p, res) -> None:
        tier, ns, cand = p["tier"], p["ns"], p["cand"]
        key = f"{ns}|{cand['hash']}"
        kind = p["kind"]
        info = self.cands.setdefault(key, {"cand": cand, "stage": tier, "agent": "controller", "dup_of": None})
        if kind == "audit":
            self.oracle_s["audit"] += res["cost_s"]
            self.emit(ev="audit", hash=cand["hash"], tier=tier, rerun_ok=res["ok"], orig=p["parent"])
            return
        if tier == "T4":
            self.oracle_s["final"] += res["cost_s"]
            self._on_t4(key, info, res)
            return
        self.oracle_s["explore"] += res["cost_s"]
        if not res["ok"]:
            self._evidence(ns, cand, "negative", tier, res["cls"])
            info["stage"] = "failed:" + str(res["cls"])
            if tier == "T2" and random.Random(f"{self.cfg.seed}:{cand['hash']}").random() < self.cfg.audit_frac:
                self.add_job("T2", "audit", ns, cand, rerun=1, parent=res["cls"])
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

    def _on_t3(self, tid, p, key, info, res) -> None:
        ns, cand, sess = p["ns"], p["cand"], p["ctx"]["session"]
        imp = improved_dims(info["t1"]["metrics"], res["timing"])
        if sess == "s0":
            info["t3_s0"] = res
            if not imp:
                self._evidence(ns, cand, "negative", "T3", "no_gain")
                info["stage"] = "no_gain"
                return
            self.add_job("T3", "replicate", ns, cand, session="s1")
            return
        imp0 = improved_dims(info["t1"]["metrics"], info["t3_s0"]["timing"])
        both = {d: imp0[d] for d in imp0 if d in imp}
        if not both:
            self._evidence(ns, cand, "inconclusive", "T3", "replicate_disagree")
            info["stage"] = "unreplicated"
            return
        v = vec(info["t1"], res)
        fr = self.frontier.setdefault(ns, [])
        if any(dominates(f, v) or f == v for f, _ in fr):
            self._evidence(ns, cand, "negative", "T3", "dominated")
            info["stage"] = "dominated"
            return
        self.frontier[ns] = [(f, k) for f, k in fr if not dominates(v, f)] + [(v, key)]
        value = sum(abs(x) / abs(BASELINE.get(d, 1.0) or 1.0) for d, x in both.items())
        info.update(stage="accepted", vec=v, improved=both, value=value, t_acc=time.time())
        self.accepted_keys.append(key)
        self._evidence(ns, cand, "positive", "T3", None, value)
        self.emit(ev="accept", ns=ns, hash=cand["hash"], vec=list(v), value=value, members=len(cand["members"]))
        self.positives.setdefault(ns, []).append((value, key))
        self._maybe_integrate(ns)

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
        ranked = sorted((k for k in self.accepted_keys), key=lambda k: -self.cands[k]["value"])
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

    def _on_t4(self, key, info, res) -> None:
        cand = info["cand"]
        ns = key.split("|")[0]
        held = res.get("extra", {}).get("heldout", {})
        keeps = True
        if "throughput" in info.get("improved", {}):
            t = held.get("throughput", {})
            keeps = bool(t.get("significant") and t.get("delta", 0) > 0)
        ok = res["ok"] and keeps
        info["stage"] = "verified" if ok else ("heldout_flip" if res["ok"] else "t4_fail")
        info["t_ver"] = time.time()
        if ok:
            self.verified.append(key)
        self.emit(ev="final", ns=ns, hash=cand["hash"], ok=ok, gate_ok=res["ok"], keeps_heldout=keeps, cls=res["cls"],
                  improved=list(info.get("improved", {})))
        self._evidence(ns, cand, "positive" if ok else "negative", "T4", res["cls"] if not res["ok"] else
                       (None if keeps else "heldout_flip"), info.get("value", 0.0))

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


# -- run ----------------------------------------------------------------------------------------------------------------
def run(cfg: Cfg, backend=None, model=None) -> dict:
    run_dir = Path(cfg.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    backend = backend or SimBackend(seed=cfg.seed)
    model = model or FakeModel(backend.universe(), cfg.seed)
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
    ctl = Controller(cfg, run_dir, db, store, emit, queues, agent_qs)
    stop, stop_o = threading.Event(), threading.Event()
    counters = {"tokens": 0}
    crash = {"armed": cfg.crash_once}
    plock = PhaseLock(run_dir / "phase")
    emit(ev="start", arm=cfg.arm, topology=cfg.topology, agents=k, cfg={kk: vv for kk, vv in cfg.__dict__.items()})
    threads = []
    for i in range(k):
        aid = f"ag{i}"
        proj = projs[i % len(projs)]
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
    # keep k explore tasks open per agent slot (queue depth = agents) until a stop rule fires
    for i in range(k):
        ctl.add_explore(projs[i % len(projs)])
    phase = "explore"
    merged = False
    t_stop = None
    while True:
        ctl.tick()
        now = time.time()
        if phase == "explore":
            reason = None
            if now - t0 >= cfg.wall_s:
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
                emit(ev="stop_explore", why=reason, tokens=counters["tokens"], oracle_s=ctl.oracle_s["explore"])
            else:
                open_ex = ctl.explore_added - ctl.explore_done
                while open_ex < k and ctl.explore_added < cfg.max_explore:
                    ctl.add_explore(projs[ctl.explore_added % len(projs)])
                    open_ex += 1
        elif phase == "drain":
            pending_oracle = [t for t, p in ctl.tasks.items() if p["kind"] != "explore" and t not in ctl.seen]
            if not pending_oracle or now - t_stop > cfg.drain_s:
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
            if now - t_stop > cfg.drain_s + 3600:
                break
        time.sleep(0.01)
        if now - t0 > cfg.wall_s + cfg.drain_s + 3600:
            break
    stop_o.set()
    for t in threads + otheads:
        t.join(timeout=5)
    lost = [t for t, p in ctl.tasks.items() if t not in ctl.seen]
    summary = {"arm": cfg.arm, "topology": cfg.topology, "agents": k, "stop_reason": why,
               "explore_done": ctl.explore_done, "accepted": len(ctl.accepted_keys), "verified": len(ctl.verified),
               "tokens": counters["tokens"], "oracle_s": ctl.oracle_s, "lost_tasks": lost,
               "crash_fired": crash.get("fired"), "wall_s": round(time.time() - t0, 3),
               "frontier": {ns: [list(v) for v, _ in fr] for ns, fr in ctl.frontier.items()}}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    emit(ev="end", **{k2: v for k2, v in summary.items() if k2 != "frontier"})
    return summary
