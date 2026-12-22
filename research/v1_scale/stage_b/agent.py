"""One real-model agent OS process: claim -> read artifacts -> LLM -> public test -> ack."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.stage_b import pipeline as pl


def main(cfg_path: str) -> None:
    cfg = json.load(open(cfg_path))
    tasks, consts = pl.build(cfg["seed"], cfg["jobs"])
    by_id = {t["id"]: t for t in tasks}
    q = MailboxQueue(Path(cfg["db"]), lease_ms=cfg["lease_ms"])
    log = open(cfg["log"], "a", buffering=1)
    aid, model, projects = cfg["agent"], cfg["model"], cfg["projects"]
    stop_at = cfg["deadline"]
    rot = 0
    stats = {"stop": False}

    def emit(**kw):
        kw.update(agent=aid, model=model, t=time.time())
        log.write(json.dumps(kw) + "\n")

    def call(text: str, task_id: str, kind: str):
        for attempt in range(2):
            r = pl.chat(model, text)
            emit(
                ev="call",
                task=task_id,
                kind=kind,
                attempt=attempt,
                t0=r["t0"],
                t1=r["t1"],
                status=r["status"],
                err=r["err"],
                tokens=r["tokens"],
            )
            if r["status"] == 200:
                return r
            if r["status"] == 429:
                stats["stop"] = True
                return r
            if r["status"] not in (None, 500, 502, 503, 504):
                return r
        return r

    while time.time() < stop_at and not stats["stop"]:
        got = None
        for k in range(len(projects)):
            p = projects[(rot + k) % len(projects)]
            got = q.claim(aid, p)
            if got:
                rot = (rot + k + 1) % len(projects)
                break
        if not got:
            time.sleep(cfg["poll_s"])
            continue
        t = by_id[got.id]
        emit(ev="claim", task=got.id, attempt=got.claim.attempt, fence=got.fence)
        deps = []
        for d in got.requires:
            m = q._mbox().get(d)
            deps.append(m.result if m is not None and m.status == "acked" else "")
        text = pl.prompt(t, [d for d in deps if d])
        r = call(text, got.id, "main")
        code = pl.extract_code(r["text"]) if r["status"] == 200 else None
        ok_pub, why = pl.check(t, consts, code, pl.public_tests(t))
        if not ok_pub and not stats["stop"]:
            r2 = call(
                text
                + f"\n\nYour previous module failed a public check: {why}\nReturn the corrected full module.",
                got.id,
                "repair",
            )
            c2 = pl.extract_code(r2["text"]) if r2["status"] == 200 else None
            if c2:
                code = c2
        t0 = time.time()
        try:
            q.done(aid, got.id, code or "", claim=got.claim)
            emit(ev="ack", task=got.id, ok=True, empty=not code)
        except PermissionError as exc:
            emit(ev="ack", task=got.id, ok=False, why=str(exc)[:80])
    emit(ev="exit")


if __name__ == "__main__":
    main(sys.argv[1])
