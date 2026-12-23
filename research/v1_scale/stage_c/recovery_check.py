"""C0b2 recovery gate: a few tiny consecutive calls; every call must be HTTP 200 WITH usage (no anomaly).
Live mode: host lambda10 + MANSIO_C0B_OWNER_APPROVAL=1. Exit 0 = pass, 1 = fail (then no arm may run).
Records call shapes and token counts only (no content, no key)."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from pathlib import Path

from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_c.run_c0 import ROUTES

PROMPT = "Reply with the single word OK."
PLAN = [ROUTES["luna"]] * 8 + [ROUTES["haiku"]] * 2 + [ROUTES["flashlite"]] * 2
MAX_TOKENS = 512


def run_check(gov: Governor, plan: list[str], transport, max_tokens: int = MAX_TOKENS) -> dict:
    calls = []
    for i, m in enumerate(plan):
        try:
            r = governed_chat(gov, m, PROMPT, max_tokens, tag=f"recovery{i}", transport=transport, timeout=60.0)
        except BudgetExceeded as e:
            calls.append({"i": i, "model": m, "status": None, "ok": False, "error": f"budget:{e}"[:80]})
            break
        ok = r["status"] == 200 and r["in"] is not None and r["anomaly"] is None
        calls.append({"i": i, "model": m, "status": r["status"], "ok": ok, "in": r["in"], "out": r["out"],
                      "lat_s": round(r["lat_s"], 3), "empty_text": not r["text"], "anomaly": r["anomaly"]})
    luna = [c["ok"] for c in calls if c["model"] == ROUTES["luna"]]
    passed = len(calls) == len(plan) and all(c["ok"] for c in calls)
    return {"passed": passed, "n_calls": len(calls), "n_planned": len(plan),
            "luna_pattern": "".join("O" if x else "X" for x in luna), "calls": calls}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--price-file", required=True)
    ap.add_argument("--preload-usd", type=float, default=0.0)
    ap.add_argument("--cap", type=float, default=1.0)
    ap.add_argument("--max-in-tokens", type=int, default=25000)
    ap.add_argument("--max-out-tokens", type=int, default=56000)
    a = ap.parse_args()
    if socket.gethostname() != "lambda10":
        raise SystemExit("live Stage C runs only on lambda10")
    if os.environ.get("MANSIO_C0B_OWNER_APPROVAL") != "1":
        raise SystemExit("needs MANSIO_C0B_OWNER_APPROVAL=1")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if (out / "recovery.json").exists():
        sys.exit("recovery result exists; not rerunning")
    prices = load_prices(a.price_file, sorted(set(PLAN)), require_verified=False)
    gov = Governor(a.ledger, a.cap, prices, max_in_tokens=a.max_in_tokens, max_out_tokens=a.max_out_tokens)
    if a.preload_usd and not any(r["k"] == "preload" for r in gov._rows()):
        gov.preload(ROUTES["luna"], 0, 0, a.preload_usd, "spend already counted from C0 + invalid C0b")
    res = run_check(gov, PLAN, http_transport)
    res["ledger_after"] = gov.summary()
    res["t"] = time.strftime("%FT%TZ", time.gmtime())
    (out / "recovery.json").write_text(json.dumps(res, indent=1, default=str))
    print(f"recovery passed={res['passed']} luna={res['luna_pattern']} calls={res['n_calls']}/{res['n_planned']}")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
