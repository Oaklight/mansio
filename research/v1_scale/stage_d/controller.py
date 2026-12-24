"""Run controller: seeds the skeleton, reads attempt results from the queue (single source of truth), applies the
deterministic dynamic-spawn rules and writes unit gates. Agents never spawn work.

R1 repair   a failed impl attempt spawns attempt+1 (at most `max_repairs`).
R2 adapter  a contract failure naming package P on an integrate/release unit spawns adapter(P) (at most
            `max_adapters` per unit) and, if the adapter verifies, a new attempt of the unit.
A unit ends verified / failed / blocked; a gate task `g.<unit>` (recipient `_gates`, never claimed by agents) is
enqueued and acked by the controller with the unit's typed record. Dependants `require` gates, so a failed unit
never satisfies a dependency silently: the dependant sees the gate verdict and ends `blocked` without a model call."""

from __future__ import annotations

import json
import sqlite3

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.stage_d import spec as S
from research.v1_scale.stage_d.store import Store

GATES = "_gates"


class Controller:
    def __init__(self, pset: S.ProjectSet, q: MailboxQueue, store: Store, db_path, emit, lease_ms: int,
                 max_repairs: int = 2, max_adapters: int = 2):
        self.pset, self.q, self.store, self.emit = pset, q, store, emit
        self.lease_ms, self.max_repairs, self.max_adapters = lease_ms, max_repairs, max_adapters
        self.ro = sqlite3.connect(str(db_path), isolation_level=None, timeout=5)
        self.state = {u.id: {"state": "open", "next_attempt": 1, "adapters": 0, "final": None} for u in pset.units}
        self.tasks: dict[str, dict] = {}
        self.seen: set[str] = set()
        self.results: dict[str, dict] = {}

    # -- queue helpers ----------------------------------------------------------------------------------------------
    def _add(self, tid, unit: S.Unit, kind, attempt, target, requires, parent=None, prev=None):
        payload = {"kind": kind, "unit": unit.id, "target": target, "attempt": attempt, "weight": unit.weight}
        if prev:
            payload["prev"] = prev
        self.tasks[tid] = {"unit": unit.id, "kind": kind, "attempt": attempt, "target": target}
        self.q.add(Task(tid, unit.proj, tid, payload=payload, requires=requires))
        self.emit(ev="add", id=tid, unit=unit.id, kind=kind, attempt=attempt, proj=unit.proj, requires=requires,
                  parent=parent, weight=unit.weight, target=target)

    def seed(self) -> None:
        for u in self.pset.units:
            self._add(f"{u.id}.a0", u, u.kind, 0, u.target, [f"g.{d}" for d in u.deps])

    def _gate(self, unit_id: str, verdict: str, final_task: str, res: dict | None) -> None:
        rec = {"verdict": verdict, "unit": unit_id, "final_task": final_task}
        if res and verdict == "verified":
            rec.update({k: res.get(k) for k in ("hash", "module", "func", "sig", "public")})
        gid = f"g.{unit_id}"
        self.q.add(Task(gid, GATES, gid, payload={}, requires=[]))
        mb = self.q._mbox()
        claim = mb.claim_specific(gid, GATES, "controller", lease_ms=self.lease_ms)
        mb.ack(claim, result=json.dumps(rec, sort_keys=True))
        self.state[unit_id]["state"] = verdict
        self.state[unit_id]["final"] = final_task
        self.emit(ev="gate", unit=unit_id, verdict=verdict, final_task=final_task)

    # -- result processing ------------------------------------------------------------------------------------------
    def tick(self) -> int:
        try:
            rows = self.ro.execute("SELECT id, result FROM mailbox_messages WHERE status='acked' AND recipient != ?",
                                   (GATES,)).fetchall()
        except sqlite3.OperationalError:
            return 0
        n = 0
        for tid, result in rows:
            if tid in self.seen or tid not in self.tasks:
                continue
            self.seen.add(tid)
            try:
                res = json.loads(result) if result else None
            except ValueError:
                res = None
            if not res:
                self.emit(ev="empty_ack", task=tid)
                continue
            self.results[tid] = res
            self._process(tid, res)
            n += 1
        return n

    def _process(self, tid: str, res: dict) -> None:
        info = self.tasks[tid]
        unit = self.pset.unit(info["unit"])
        st = self.state[unit.id]
        v = res["verdict"]
        if info["kind"] == "adapter":
            if v == "verified":
                self.store.set_latest(info["target"], res["hash"])
                att = st["next_attempt"]
                st["next_attempt"] += 1
                self._add(f"{unit.id}.a{att}", unit, unit.kind, att, unit.target, [tid], parent=tid)
            else:
                self._gate(unit.id, "failed", tid, res)
            return
        if v == "verified":
            if info["kind"] == "impl":
                self.store.set_latest(info["target"], res["hash"])
            self._gate(unit.id, "verified", tid, res)
        elif v == "blocked":
            self._gate(unit.id, "blocked", tid, res)
        else:
            cls = res.get("cls")
            prev = {"cls": cls, "detail": res.get("detail", "")[:160]}
            if info["kind"] == "impl" and info["attempt"] < self.max_repairs:
                att = st["next_attempt"]
                st["next_attempt"] += 1
                self._add(f"{unit.id}.a{att}", unit, "impl", att, unit.target, [tid], parent=tid, prev=prev)
            elif info["kind"] in ("int", "release") and cls == "contract" and res.get("culprit") \
                    and st["adapters"] < self.max_adapters:
                st["adapters"] += 1
                aid = f"{unit.id}.ad{st['adapters']}"
                self._add(aid, unit, "adapter", st["adapters"], res["culprit"], [tid], parent=tid, prev=prev)
            elif info["kind"] in ("int", "release") and cls == "timeout" and info["attempt"] < 1:
                att = st["next_attempt"]
                st["next_attempt"] += 1
                self._add(f"{unit.id}.a{att}", unit, unit.kind, att, unit.target, [tid], parent=tid, prev=prev)
            else:
                self._gate(unit.id, "failed", tid, res)

    def all_terminal(self) -> bool:
        return all(s["state"] != "open" for s in self.state.values())

    def counts(self) -> dict:
        c = {"verified": 0, "failed": 0, "blocked": 0, "open": 0}
        for s in self.state.values():
            c[s["state"]] += 1
        return c
