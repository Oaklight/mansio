"""Research/test-only POSIX file+flock queue comparator.

This module lives outside ``src/mansio_v1`` per the v1 three-layer boundary
rule; production L2 scheduling uses the SQLite mailbox public API only.
"""

from __future__ import annotations

import fcntl
import json
import threading
import time
from pathlib import Path
from typing import Any

from mansio_v1.scheduler import Task


class FlockQueue:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        for f in ("open.jsonl", "claimed.jsonl", "done.jsonl", "events.log"):
            (self.path / f).touch(exist_ok=True)
        self.lock = self.path / "lock"
        self.lock.touch(exist_ok=True)
        self._lk = open(self.lock, "a+")  # noqa: SIM115
        self._tlock = threading.Lock()

    def _atomic(self, fn: Any) -> Any:
        with self._tlock:
            fcntl.flock(self._lk, fcntl.LOCK_EX)
            try:
                return fn()
            finally:
                fcntl.flock(self._lk, fcntl.LOCK_UN)

    def add(self, task: Task) -> str:
        def _do() -> str:
            for line in open(self.path / "open.jsonl"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if r["project_id"] == task.project_id and r["title"].lower().strip() == task.title.lower().strip():
                        return str(r["id"])
                except (json.JSONDecodeError, KeyError):
                    continue
            for line in open(self.path / "claimed.jsonl"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if r["project_id"] == task.project_id and r["title"].lower().strip() == task.title.lower().strip():
                        return str(r["id"])
                except (json.JSONDecodeError, KeyError):
                    continue
            rec = {"id": task.id, "project_id": task.project_id, "title": task.title, "payload": task.payload, "requires": task.requires}
            open(self.path / "open.jsonl", "a").write(json.dumps(rec) + "\n")
            open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "add", "id": task.id, "project": task.project_id}) + "\n")
            return task.id

        return self._atomic(_do)

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        def _do() -> Task | None:
            lines = list(open(self.path / "open.jsonl"))
            done_ids = {json.loads(line)["id"] for line in open(self.path / "done.jsonl") if line.strip()}
            for i, line in enumerate(lines):
                if not line.strip():
                    continue
                r = json.loads(line)
                if project_id and r["project_id"] != project_id:
                    continue
                if any(d not in done_ids for d in r.get("requires", [])):
                    continue
                held = sum(1 for ln in open(self.path / "claimed.jsonl") if ln.strip() and json.loads(ln.strip()).get("agent") == agent_id)
                if held >= 2:
                    return None
                rec = {**r, "agent": agent_id}
                open(self.path / "claimed.jsonl", "a").write(json.dumps(rec) + "\n")
                remain = [ln for j, ln in enumerate(lines) if j != i]
                open(self.path / "open.jsonl", "w").writelines(remain)
                open(self.path / "events.log", "a").write(
                    json.dumps({"ts": time.time(), "op": "claim", "id": r["id"], "agent": agent_id, "project": r["project_id"]}) + "\n"
                )
                return Task(id=r["id"], project_id=r["project_id"], title=r["title"], payload=r["payload"], requires=r["requires"], fence=0)
            return None

        return self._atomic(_do)

    def done(self, agent_id: str, task_id: str, outcome: str, fence: int | None = None, *, claim: Any = None) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            for ln in lines:
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r["id"] == task_id:
                    if r["agent"] != agent_id:
                        raise PermissionError("not holder")
                    remain = [x for x in lines if not x.strip() or json.loads(x.strip())["id"] != task_id]
                    open(self.path / "claimed.jsonl", "w").writelines(remain)
                    open(self.path / "done.jsonl", "a").write(json.dumps({**r, "outcome": outcome}) + "\n")
                    open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "done", "id": task_id, "agent": agent_id}) + "\n")
                    return
            lines2 = list(open(self.path / "open.jsonl"))
            for ln in lines2:
                if not ln.strip():
                    continue
                if json.loads(ln)["id"] == task_id:
                    open(self.path / "open.jsonl", "w").writelines([x for x in lines2 if not x.strip() or json.loads(x.strip())["id"] != task_id])
                    open(self.path / "done.jsonl", "a").write(json.dumps({"id": task_id, "project_id": json.loads(ln)["project_id"], "outcome": outcome, "agent": agent_id}) + "\n")
                    return
            raise KeyError(task_id)

        return self._atomic(_do)

    def release(self, agent_id: str, task_id: str, fence: int | None = None, *, claim: Any = None) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            for ln in lines:
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r["id"] == task_id and r["agent"] == agent_id:
                    open(self.path / "claimed.jsonl", "w").writelines([x for x in lines if not x.strip() or json.loads(x.strip())["id"] != task_id])
                    open(self.path / "open.jsonl", "a").write(json.dumps({k: v for k, v in r.items() if k != "agent"}) + "\n")
                    open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "release", "id": task_id, "agent": agent_id}) + "\n")
                    return
            raise KeyError(task_id)

        return self._atomic(_do)

    def crash_release(self, agent_id: str) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            held = [json.loads(ln) for ln in lines if ln.strip() and json.loads(ln)["agent"] == agent_id]
            open(self.path / "claimed.jsonl", "w").writelines([ln for ln in lines if not ln.strip() or json.loads(ln.strip())["agent"] != agent_id])
            for r in held:
                open(self.path / "open.jsonl", "a").write(json.dumps({k: v for k, v in r.items() if k != "agent"}) + "\n")
                open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "release", "id": r["id"], "agent": agent_id, "why": "crash"}) + "\n")

        return self._atomic(_do)

