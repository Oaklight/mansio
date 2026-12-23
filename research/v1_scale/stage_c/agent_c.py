"""Stage C agent process (governed). A failed model call never produces an ack: the task is released."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue

from research.v1_scale.stage_b.pipeline import extract_code
from research.v1_scale.stage_c import workload as W
from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_c.run_c0 import check

MAX_TOKENS = 4096  # frozen for C0b (C0 used 2048 and truncated reasoning-heavy calls)

PROJECTS = ["p0", "p1", "p2"]


def make_transport(cfg: dict):
    if not cfg.get("dry"):
        return http_transport
    from research.v1_scale.stage_c.dry import fake_transport

    d = cfg["dry"]
    wd = Path(cfg["wd"])

    def tr(model, text, max_tokens, timeout):
        time.sleep(d.get("latency", 0.2))
        m = re.search(r"Write `j(\d+)_(\w+)\(", text)
        tid = f"j{m.group(1)}-s{ {'parse': 0, 'normalize': 1, 'summarize': 2, 'report': 3}[m.group(2)] }"
        ne = d.get("empty200_calls", 0)  # global: first N calls answer 200 with no usage/choices
        if ne:
            marker = wd / "empty200-count"
            n = int(marker.read_text()) if marker.exists() else 0
            if n < ne:
                marker.write_text(str(n + 1))
                return 200, {"id": "x", "error": {"type": "dry_test", "code": "empty"}}
        k = d.get("fail_first_calls", {}).get(tid, 0)
        if k:
            marker = wd / f"fails-{tid}"
            n = int(marker.read_text()) if marker.exists() else 0
            if n < k:
                marker.write_text(str(n + 1))
                return 500, None
        return fake_transport(model, text, max_tokens, timeout)

    return tr


def main(cfg_path: str) -> None:
    cfg = json.load(open(cfg_path))
    tasks = {t["id"]: t for t in W.build(cfg["seed"], cfg["jobs"])}
    q = MailboxQueue(Path(cfg["db"]), lease_ms=cfg["lease_ms"])
    aid, model = cfg["agent"], cfg["model"]
    prices = load_prices(cfg["price_file"], [model], require_verified=not cfg["estimated_rates"])
    gov = Governor(cfg["ledger"], cfg["cap_usd"], prices, max_in_tokens=cfg["max_in_tokens"],
                   max_out_tokens=cfg["max_out_tokens"])
    transport = make_transport(cfg)
    log = open(cfg["log"], "a", buffering=1)
    stop = {"flag": False}

    def emit(**kw):
        kw.update(agent=aid, model=model, t=time.time())
        log.write(json.dumps(kw) + "\n")

    def call(text, tid, kind):
        r = None
        for attempt in range(2):
            t0 = time.time()
            r = governed_chat(gov, model, text, MAX_TOKENS, tid + ":" + kind, transport)
            emit(ev="call", task=tid, kind=kind, attempt=attempt, t0=t0, t1=time.time(), status=r["status"],
                 n_in=r["in"], n_out=r["out"], usd=r["usd"], finish=r["finish"], anomaly=r.get("anomaly"))
            if r.get("anomaly"):
                stop["consec"] = stop.get("consec", 0) + 1
                stop["anomalies"] = stop.get("anomalies", 0) + 1
                # fail closed: 3 in a row, or 8 in total (an every-other-call pattern must not run unbounded)
                if stop["consec"] >= 3 or stop["anomalies"] >= 8:
                    emit(ev="anomaly_halt", consecutive=stop["consec"], total=stop["anomalies"])
                    stop["flag"] = True
                return r
            stop["consec"] = 0
            if r["status"] == 200:
                return r
            if r["status"] == 429:
                stop["flag"] = True
                return r
            if r["status"] is not None and r["status"] < 500:
                return r
        return r

    rot = 0
    while time.time() < cfg["deadline"] and not stop["flag"]:
        got = None
        for k in range(len(PROJECTS)):
            got = q.claim(aid, PROJECTS[(rot + k) % len(PROJECTS)])
            if got:
                rot = (rot + k + 1) % len(PROJECTS)
                break
        if not got:
            time.sleep(cfg["poll_s"])
            continue
        t = tasks[got.id]
        emit(ev="claim", task=got.id, attempt=got.claim.attempt, fence=got.fence)
        arts = []
        for d in got.requires:
            m = q._mbox().get(d)
            arts.append(m.result if m is not None and m.status == "acked" else "")
        code = None
        try:
            if all(arts):
                text = W.prompt(t, arts)
                r = call(text, got.id, "main")
                code = extract_code(r["text"]) if r["status"] == 200 else None
                ok, why = check(t, code, W.public_inputs(t)) if code else (False, "no code")
                # no repair after an anomalous 200 (no usage/content): give the task back instead of paying twice
                if not ok and r["status"] == 200 and not r.get("anomaly") and not stop["flag"]:
                    r2 = call(text + f"\n\nYour previous module failed a public check: {why}\nReply with the "
                              "corrected full module.", got.id, "repair")
                    code = (extract_code(r2["text"]) if r2["status"] == 200 else None) or code
        except BudgetExceeded as exc:
            emit(ev="budget", why=str(exc)[:100])
            stop["flag"] = True
        if code:
            try:
                q.done(aid, got.id, code, claim=got.claim)
                emit(ev="ack", task=got.id, ok=True)
            except PermissionError as exc:
                emit(ev="ack", task=got.id, ok=False, why=str(exc)[:80])
        else:  # never ack an empty/failed result: give the task back
            try:
                q.release(aid, got.id, claim=got.claim)
                emit(ev="release", task=got.id)
            except PermissionError as exc:
                emit(ev="release", task=got.id, ok=False, why=str(exc)[:80])
            time.sleep(cfg["backoff_s"])
    emit(ev="exit", pid=os.getpid())


if __name__ == "__main__":
    main(sys.argv[1])
