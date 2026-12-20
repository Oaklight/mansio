"""Agent×Project bipartite scheduler + TaskQueue adapters (research/v1-overlap-baseline).

Simple TaskQueue protocol shared by both adapters so the experiment matrix
compares them under equal budgets. Scheduler enforces per-agent single-flight
across projects, per-project context isolation, and records provenance.
"""
from __future__ import annotations
import json, os, sqlite3, time, uuid, threading, queue
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

@dataclass
class Task:
    id: str
    project_id: str
    title: str
    payload: dict = field(default_factory=dict)
    requires: list[str] = field(default_factory=list)

@dataclass
class TaskQueue(Protocol):
    def add(self, task: Task) -> str: ...
    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None: ...
    def done(self, agent_id: str, task_id: str, outcome: str) -> None: ...
    def release(self, agent_id: str, task_id: str) -> None: ...

# --- A: mini-swarm-style flock queue (file+flock) ---
import fcntl
class FlockQueue:
    def __init__(self, path: Path):
        self.path=Path(path); self.path.mkdir(parents=True, exist_ok=True)
        for f in ("open.jsonl","claimed.jsonl","done.jsonl","events.log"): (self.path/f).touch(exist_ok=True)
        self.lock=self.path/"lock"
        self.lock.touch(exist_ok=True)
        self._lk=open(self.lock,"a+")
        self._tlock=threading.Lock()
    def _atomic(self, fn):
        with self._tlock:
            fcntl.flock(self._lk, fcntl.LOCK_EX)
            try: return fn()
            finally: fcntl.flock(self._lk, fcntl.LOCK_UN)
    def add(self, task: Task) -> str:
        def _do():
            # dedup by project+title
            for line in open(self.path/"open.jsonl"):
                if not line.strip(): continue
                try:
                    r=json.loads(line)
                    if r["project_id"]==task.project_id and r["title"].lower().strip()==task.title.lower().strip():
                        return r["id"]
                except: pass
            for line in open(self.path/"claimed.jsonl"):
                if not line.strip(): continue
                try:
                    r=json.loads(line)
                    if r["project_id"]==task.project_id and r["title"].lower().strip()==task.title.lower().strip():
                        return r["id"]
                except: pass
            rec={"id":task.id,"project_id":task.project_id,"title":task.title,"payload":task.payload,"requires":task.requires}
            open(self.path/"open.jsonl","a").write(json.dumps(rec)+"\n")
            open(self.path/"events.log","a").write(json.dumps({"ts":time.time(),"op":"add","id":task.id,"project":task.project_id})+"\n")
            return task.id
        return self._atomic(_do)
    def claim(self, agent_id: str, project_id: str | None = None):
        def _do():
            lines=list(open(self.path/"open.jsonl"))
            # respect deps: only claim if requires all in done
            done_ids={json.loads(l)["id"] for l in open(self.path/"done.jsonl") if l.strip()}
            for i,line in enumerate(lines):
                r=json.loads(line)
                if project_id and r["project_id"]!=project_id: continue
                if any(d not in done_ids for d in r.get("requires",[])): continue
                # check per-agent cap 2 across all projects
                held=sum(1 for l in open(self.path/"claimed.jsonl") if l.strip() and json.loads(l.strip()).get("agent")==agent_id)
                if held>=2: return None
                rec={**r,"agent":agent_id}
                open(self.path/"claimed.jsonl","a").write(json.dumps(rec)+"\n")
                # remove from open
                remain=[l for j,l in enumerate(lines) if j!=i]
                open(self.path/"open.jsonl","w").writelines(remain)
                open(self.path/"events.log","a").write(json.dumps({"ts":time.time(),"op":"claim","id":r["id"],"agent":agent_id,"project":r["project_id"]})+"\n")
                return Task(id=r["id"],project_id=r["project_id"],title=r["title"],payload=r["payload"],requires=r["requires"])
            return None
        return self._atomic(_do)
    def done(self, agent_id: str, task_id: str, outcome: str):
        def _do():
            lines=list(open(self.path/"claimed.jsonl"))
            for l in lines:
                r=json.loads(l)
                if r["id"]==task_id:
                    if r["agent"]!=agent_id: raise PermissionError("not holder")
                    remain=[x for x in lines if json.loads(x)["id"]!=task_id]
                    open(self.path/"claimed.jsonl","w").writelines(remain)
                    open(self.path/"done.jsonl","a").write(json.dumps({**r,"outcome":outcome})+"\n")
                    open(self.path/"events.log","a").write(json.dumps({"ts":time.time(),"op":"done","id":task_id,"agent":agent_id})+"\n")
                    return
            # allow closing open directly (skip)
            lines2=list(open(self.path/"open.jsonl"))
            for l in lines2:
                if json.loads(l)["id"]==task_id:
                    open(self.path/"open.jsonl","w").writelines([x for x in lines2 if json.loads(x)["id"]!=task_id])
                    open(self.path/"done.jsonl","a").write(json.dumps({"id":task_id,"project_id":json.loads(l)["project_id"],"outcome":outcome,"agent":agent_id})+"\n")
                    return
            raise KeyError(task_id)
        return self._atomic(_do)
    def release(self, agent_id: str, task_id: str):
        def _do():
            lines=list(open(self.path/"claimed.jsonl"))
            for l in lines:
                r=json.loads(l)
                if r["id"]==task_id and r["agent"]==agent_id:
                    open(self.path/"claimed.jsonl","w").writelines([x for x in lines if json.loads(x)["id"]!=task_id])
                    open(self.path/"open.jsonl","a").write(json.dumps({k:v for k,v in r.items() if k!="agent"})+"\n")
                    open(self.path/"events.log","a").write(json.dumps({"ts":time.time(),"op":"release","id":task_id,"agent":agent_id})+"\n")
                    return
            raise KeyError(task_id)
        return self._atomic(_do)
    def crash_release(self, agent_id: str):
        """Harness releases all claims held by agent (simulates process exit)."""
        def _do():
            lines=list(open(self.path/"claimed.jsonl"))
            held=[json.loads(l) for l in lines if json.loads(l)["agent"]==agent_id]
            open(self.path/"claimed.jsonl","w").writelines([l for l in lines if json.loads(l)["agent"]!=agent_id])
            for r in held:
                open(self.path/"open.jsonl","a").write(json.dumps({k:v for k,v in r.items() if k!="agent"})+"\n")
                open(self.path/"events.log","a").write(json.dumps({"ts":time.time(),"op":"release","id":r["id"],"agent":agent_id,"why":"crash"})+"\n")
        return self._atomic(_do)

# --- B: Mansio mailbox-backed queue (SQLite WAL lease/fence) ---
class MailboxQueue:
    def __init__(self, db_path: Path):
        from mansio_v1.mailbox import Mailbox
        self.db_path=Path(db_path)
        self.mbox=Mailbox(str(db_path))
        self._leases: dict[str, Any] = {}  # task_id -> claim
    def add(self, task: Task) -> str:
        self.mbox.enqueue(task.project_id, json.dumps({"title":task.title,"payload":task.payload,"requires":task.requires}), sender=task.project_id, message_id=task.id)
        return task.id
    def claim(self, agent_id: str, project_id: str | None = None):
        # poll pending for project
        for pid in ([project_id] if project_id else ["P1","P2","P3"]):
            c=self.mbox.claim(pid, agent_id, lease_ms=5000)
            if not c: continue
            body=json.loads(c.body)
            # dep check via done tracking
            if any(d not in self._done_ids() for d in body.get("requires",[])):
                self.mbox.renew(c, lease_ms=5000)  # keep but requeue logic: release
                self.mbox.ack(c, owner_must_match=True)
                # re-send to back
                continue
            self._leases[c.message_id]=c
            return Task(id=c.message_id, project_id=pid, title=body["title"], payload=body["payload"], requires=body["requires"])
        return None
    def _done_ids(self):
        # scan DB for acked
        import sqlite3
        con=sqlite3.connect(str(self.db_path)); con.row_factory=sqlite3.Row
        try:
            return {r["message_id"] for r in con.execute("SELECT message_id FROM mailbox_messages WHERE status='acked'")}
        except: return set()
        finally: con.close()
    def done(self, agent_id: str, task_id: str, outcome: str):
        c=self._leases.pop(task_id, None)
        if not c: raise KeyError(task_id)
        self.mbox.ack(c)
    def release(self, agent_id: str, task_id: str):
        c=self._leases.pop(task_id, None)
        if c:
            # let lease expire; for test, explicitly re-send
            pass

# --- Scheduler: bipartite Agent×Project, single-flight per agent, isolated contexts ---
@dataclass
class AgentSpec:
    id: str
    projects: list[str]
    fn: Any  # callable(task)->outcome

@dataclass
class RunResult:
    project_id: str
    task_id: str
    agent_id: str
    outcome: str
    wall_ms: int
    ts: float

class BipartiteScheduler:
    """Runs agents as threads, each round-robin across its projects, single-flight."""
    def __init__(self, queue, agents: list[AgentSpec]):
        self.q=queue; self.agents=agents; self.results: list[RunResult]=[]; self._lock=threading.Lock()
    def run(self, timeout_s=10):
        stop=threading.Event()
        def worker(spec: AgentSpec):
            while not stop.is_set():
                claimed=False
                for proj in spec.projects:
                    t=self.q.claim(spec.id, proj)
                    if t:
                        claimed=True
                        start=time.monotonic()
                        try: out=spec.fn(t)
                        except Exception as e: out=f"error:{e}"
                        wall=int((time.monotonic()-start)*1000)
                        try: self.q.done(spec.id, t.id, out)
                        except: pass
                        with self._lock:
                            self.results.append(RunResult(t.project_id, t.id, spec.id, out, wall, time.time()))
                        break
                if not claimed:
                    time.sleep(0.02)
        threads=[threading.Thread(target=worker, args=(s,), daemon=True) for s in self.agents]
        for th in threads: th.start()
        time.sleep(timeout_s); stop.set()
        for th in threads: th.join(timeout=2)
        return self.results
