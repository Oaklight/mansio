"""Stage C0: bounded calibration pilot. Four ANL routes only; hard USD cap incl. probes; lambda10 only.

  python -m research.v1_scale.stage_c.run_c0 --price-file P --out DIR [--jobs 3] [--cap 1.0] [--dry]
Live runs refuse to start unless host == lambda10, a budget rate file is supplied, and the env key is set.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from research.v1_scale.stage_b.pipeline import extract_code, run_sandboxed
from research.v1_scale.stage_c import workload as W
from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices

ROUTES = {
    "luna": "mansio/gpt-6-luna",
    "haiku": "mansio/claude-haiku-5.5",
    "flashlite": "mansio/gemini-3.5-flash-lite",
    "flash38": "mansio/gemini-3.8-flash",  # comparator
}
SMOKE = {"mansio/gpt-6-luna": (14, 14), "mansio/claude-haiku-5.5": (18, 3),
         "mansio/gemini-3.5-flash-lite": (9, 2), "mansio/gemini-3.8-flash": (9, 2)}  # owner-reported tokens
# integrator options for later stages (not used in C0; owner-listed): routes only, no calls
INTEGRATOR_OPTIONS = ("mansio/gpt-6.2-sol", "mansio/claude-sonnet-5.5", "mansio/gemini-4-hydrogen")
MAX_TOKENS = 2048


def check(t, src, inputs):
    if not src:
        return False, "no code block"
    ok, out = run_sandboxed(src, W.fname(t), inputs)
    if not ok:
        return False, str(out)
    exp = W.expected(t, inputs)
    if out == exp:
        return True, ""
    i = next(k for k, (a, b) in enumerate(zip(out, exp)) if a != b)
    return False, f"input {json.dumps(inputs[i])[:200]} expected {json.dumps(exp[i])[:200]} got {json.dumps(out[i])[:200]}"


def solve(gov, model, t, arts, transport):
    rec = {"task": t["id"], "calls": 0, "usd": 0.0, "in": 0, "out": 0, "repair": False, "status": [], "lat_s": 0.0}
    p = W.prompt(t, [arts[d] for d in t["deps"]])
    r = governed_chat(gov, model, p, MAX_TOKENS, t["id"], transport)
    src = extract_code(r["text"])
    steps = [r]
    ok, err = check(t, src, W.public_inputs(t))
    if not ok and r["status"] == 200:
        rec["repair"] = True
        p2 = p + f"\n\nYour previous module failed a public check: {err}\nReply with the corrected full module."
        r2 = governed_chat(gov, model, p2, MAX_TOKENS, t["id"] + "-repair", transport)
        steps.append(r2)
        src = extract_code(r2["text"]) or src
    for s in steps:
        rec["calls"] += 1
        rec["usd"] += s["usd"]
        rec["in"] += s["in"] or 0
        rec["out"] += s["out"] or 0
        rec["status"].append(s["status"])
        rec["lat_s"] += s["lat_s"]
        rec.setdefault("finish", []).append(s["finish"])
    hid, herr = check(t, src, W.hidden_inputs(t)) if src else (False, "no code block")
    rec["verified"] = bool(hid)
    rec["fail"] = "" if hid else herr[:160]
    return rec, src if hid else None


def run_model(gov, model, tasks, transport, out, stop):
    arts: dict[str, str] = {}
    recs = []
    try:
        for t in tasks:
            if any(d not in arts for d in t["deps"]):
                recs.append({"task": t["id"], "verified": False, "fail": "dep_not_verified", "calls": 0, "usd": 0.0})
                continue
            if stop.is_set():
                recs.append({"task": t["id"], "verified": False, "fail": "stopped", "calls": 0, "usd": 0.0})
                continue
            rec, src = solve(gov, model, t, arts, transport)
            recs.append(rec)
            if src:
                arts[t["id"]] = src
            if any(s is not None and s >= 400 and s not in (429,) for s in rec.get("status", [])):
                stop_reason = f"http {rec['status']}"
                recs[-1]["halt"] = stop_reason
                break  # fail closed on first client/server error for this model
    except BudgetExceeded as exc:
        recs.append({"task": "-", "verified": False, "fail": "budget:" + str(exc)[:80], "calls": 0, "usd": 0.0})
    out[model] = recs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--price-file", required=True)
    ap.add_argument("--estimated-rates", action="store_true", help="Use planning rates and label USD as estimates")
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--cap", type=float, default=1.0)
    ap.add_argument("--ledger", default="")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--preload-smoke", action="store_true")
    ap.add_argument("--models", default=",".join(ROUTES))
    a = ap.parse_args()
    host = socket.gethostname()
    if not a.dry and host != "lambda10":
        raise SystemExit(f"live Stage C runs only on lambda10 (host={host})")
    if not a.dry and not (os.environ.get("MANSIO_ROSETTA_API_KEY") or os.environ.get("ROSETTA_API_KEY")):
        raise SystemExit("API key not in env")
    names = a.models.split(",")
    models = [ROUTES[n] for n in names]
    prices = load_prices(a.price_file, models, require_verified=not a.estimated_rates)
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = a.ledger or str(out_dir / "ledger.jsonl")
    gov = Governor(ledger, a.cap, prices)
    if a.preload_smoke and not any(r["k"] == "preload" for r in gov._rows()):
        from research.v1_scale.stage_c.ledger import cost_usd
        for m in models:
            i, o = SMOKE[m]
            gov.preload(m, i, o, cost_usd(prices[m], i, o), "owner-reported smoke call")
    tasks = W.build(jobs=a.jobs)
    transport = http_transport
    if a.dry:
        from research.v1_scale.stage_c.dry import fake_transport
        transport = fake_transport
    results: dict = {}
    stop = threading.Event()
    t0 = time.time()
    th = [threading.Thread(target=run_model, args=(gov, m, tasks, transport, results, stop)) for m in models]
    for t in th:
        t.start()
    for t in th:
        t.join()
    summ = gov.summary()
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    res = {
        "stage": "C0", "dry": a.dry, "host": host, "git_head": head, "wall_s": time.time() - t0,
        "jobs": a.jobs, "tasks": len(tasks), "max_tokens": MAX_TOKENS,
        "usd_basis": "estimate" if a.estimated_rates else "verified rates",
        "price_file_sha256": hashlib.sha256(Path(a.price_file).read_bytes()).hexdigest(),
        "ledger": summ, "per_model": {},
    }
    for m, recs in results.items():
        done = [r for r in recs if r.get("calls")]
        res["per_model"][m] = {
            "tasks_attempted": len(done), "verified": sum(1 for r in recs if r.get("verified")),
            "repairs": sum(1 for r in recs if r.get("repair")), "calls": sum(r.get("calls", 0) for r in recs),
            "usd": round(sum(r.get("usd", 0.0) for r in recs), 6), "records": recs,
        }
    (out_dir / "c0-result.json").write_text(json.dumps(res, indent=1))
    print(json.dumps({"total_usd": summ["total_usd"], "cap": a.cap,
                      "verified": {m: v["verified"] for m, v in res["per_model"].items()}}))


if __name__ == "__main__":
    main()
