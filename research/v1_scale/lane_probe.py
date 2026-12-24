"""Free-lane throughput probe for named routes (Stage D / SnugPy P0 prerequisite).

Per model: 1 baseline call, 6 sequential calls, 8 calls at concurrency 2. Models are probed one after
another, never more than MAX_INFLIGHT requests in flight. No fallback: each call uses exactly the model id
given. Records status, latency, usage, empty content and anomaly shape only (no content). Key from env only.
Live mode needs host lambda10 and MANSIO_STAGE_D_APPROVAL=1."""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices

PROMPT = "Reply with the single word: ok"
MAX_TOKENS = 256
MAX_INFLIGHT = 2
CALL_CAP = 60
BURST = 3  # this many non-200 within 60 s halts the whole probe


def probe_model(gov, model, transport, state, per_model_conc=2):
    recs = []

    def call(wave):
        if state["halt"]:
            return None
        with state["lock"]:
            if state["calls"] >= CALL_CAP:
                state["halt"] = "call_cap"
                return None
            state["calls"] += 1
        try:
            r = governed_chat(gov, model, PROMPT, MAX_TOKENS, tag=f"lane:{wave}", transport=transport, timeout=60.0)
        except BudgetExceeded as e:
            state["halt"] = f"budget:{e}"
            return None
        except Exception as e:  # noqa: BLE001 - class name only: an http.client ValueError can quote the Authorization header
            state["halt"] = f"transport:{type(e).__name__}"
            return None
        rec = {"model": model, "wave": wave, "status": r["status"], "lat_s": round(r["lat_s"], 3), "in": r["in"],
               "out": r["out"], "empty": not r["text"], "anomaly": r["anomaly"], "finish": r["finish"], "t": time.time()}
        if r["status"] != 200:
            with state["lock"]:
                state["errs"].append(rec["t"])
                if len([x for x in state["errs"] if rec["t"] - x < 60]) >= BURST:
                    state["halt"] = "error_burst"
        return rec

    recs.append(call("base"))
    for _ in range(6):
        recs.append(call("seq"))
    with ThreadPoolExecutor(max_workers=min(per_model_conc, MAX_INFLIGHT)) as ex:
        recs.extend(ex.map(lambda _: call("c2"), range(8)))
    return [r for r in recs if r]


def summarize(recs):
    out = {}
    for m in sorted({r["model"] for r in recs}):
        rs = [r for r in recs if r["model"] == m]
        ok = [r for r in rs if r["status"] == 200 and r["in"] is not None and not r["empty"] and not r["anomaly"]]
        lat = [r["lat_s"] for r in ok]
        c2 = [r for r in rs if r["wave"] == "c2"]
        c2ok = [r for r in c2 if r in ok]
        seq = [r for r in rs if r["wave"] in ("base", "seq")]
        seqok = [r for r in seq if r in ok]
        out[m] = {"calls": len(rs), "clean": len(ok), "non200": sum(r["status"] != 200 for r in rs),
                  "empty": sum(bool(r["empty"]) for r in rs), "anomalies": sum(bool(r["anomaly"]) for r in rs),
                  "lat_median_s": round(statistics.median(lat), 3) if lat else None,
                  "lat_max_s": max(lat) if lat else None,
                  "seq_clean": f"{len(seqok)}/{len(seq)}", "c2_clean": f"{len(c2ok)}/{len(c2)}",
                  "lane_clean_c1": len(seqok) == len(seq) and bool(seq),
                  "lane_clean_c2": len(c2ok) == len(c2) and bool(c2)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="comma-separated exact route ids")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--price-file", required=True)
    a = ap.parse_args(argv)
    from research.v1_scale.hostguard import require_lambda10
    require_lambda10("lane_probe")
    if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
        raise SystemExit("needs MANSIO_STAGE_D_APPROVAL=1")
    key = os.environ.get("MANSIO_ROSETTA_API_KEY") or os.environ.get("ROSETTA_API_KEY") or ""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", key):
        raise SystemExit("ROSETTA_API_KEY missing or has characters outside [A-Za-z0-9._-] (value not shown)")
    models = [m for m in a.models.split(",") if m]
    prices = load_prices(a.price_file, models, require_verified=False)
    gov = Governor(a.ledger, 1.0, prices, max_in_tokens=20000, max_out_tokens=20000)
    state = {"lock": threading.Lock(), "calls": 0, "halt": None, "errs": []}
    recs = []
    for m in models:
        if state["halt"]:
            break
        recs.extend(probe_model(gov, m, http_transport, state))
    res = {"models": models, "halt": state["halt"], "calls": state["calls"], "summary": summarize(recs), "records": recs,
           "t": time.strftime("%FT%TZ", time.gmtime())}
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({"halt": res["halt"], "calls": res["calls"], "summary": res["summary"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
