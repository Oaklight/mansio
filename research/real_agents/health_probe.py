"""Bounded native-unpriced upstream health probe; no price file, rates, fallback, or content logging."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path

from research.v1_scale.stage_c.client import BudgetExceeded, governed_chat, http_transport
from research.v1_scale.stage_c.ledger import Governor

PROMPT = "Reply with the single word: ok"
MAX_TOKENS = 256
MAX_CALLS = 6


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--models", required=True, help="exactly one model ID; no fallback")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--calls", type=int, default=MAX_CALLS, help=f"1..{MAX_CALLS} sequential calls")
    ap.add_argument("--max-in-tokens", type=int, default=20000)
    ap.add_argument("--max-out-tokens", type=int, default=20000)
    ap.add_argument("--wall-cap-s", type=float, default=900.0)
    ap.add_argument("--backoff-s", type=float, default=0.25, help="base delay between calls and after errors")
    return ap


def _positive(ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not 1 <= args.calls <= MAX_CALLS:
        ap.error(f"--calls must be in 1..{MAX_CALLS}")
    if len(args.models.split(",")) != 1 or not args.models.strip():
        ap.error("--models must name exactly one model; fallback is forbidden")
    for name in ("max_in_tokens", "max_out_tokens"):
        if getattr(args, name) <= 0:
            ap.error(f"--{name.replace('_', '-')} must be positive")
    if args.wall_cap_s <= 0 or args.backoff_s <= 0:
        ap.error("--wall-cap-s and --backoff-s must be positive")


def main(argv: list[str] | None = None) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    _positive(ap, args)
    out, ledger_path = Path(args.out), Path(args.ledger)
    if out.resolve() == ledger_path.resolve():
        raise SystemExit("health result and ledger must be distinct files")
    if out.exists() or ledger_path.exists():
        raise SystemExit("refusing to overwrite health-probe evidence; use fresh output and ledger paths")
    out.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    from research.v1_scale.hostguard import require_lambda10
    require_lambda10("real_agents health probe")
    if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
        raise SystemExit("live health probe needs MANSIO_STAGE_D_APPROVAL=1 from the assigned A7 window")
    key = os.environ.get("MANSIO_ROSETTA_API_KEY") or os.environ.get("ROSETTA_API_KEY") or ""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", key):
        raise SystemExit("ROSETTA_API_KEY missing or invalid (value not shown)")
    model = args.models.strip()
    gov = Governor(str(ledger_path), 0.0, {}, max_in_tokens=args.max_in_tokens,
                   max_out_tokens=args.max_out_tokens, unpriced=True)
    started_wall, started = time.time(), time.monotonic()
    deadline = started + args.wall_cap_s
    records: list[dict] = []
    errors: list[dict] = []
    halt = None
    consecutive_errors = 0
    for index in range(args.calls):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            halt = "wall_cap"
            break
        t0 = time.time()
        call_started = time.monotonic()
        try:
            result = governed_chat(gov, model, PROMPT, MAX_TOKENS, tag=f"health:{index + 1}",
                                   transport=http_transport, timeout=min(60.0, remaining))
            status = result["status"]
            record = {"model": model, "call": index + 1, "status": status,
                      "lat_s": time.monotonic() - call_started, "in": result["in"], "out": result["out"],
                      "empty": not result["text"], "anomaly": result["anomaly"],
                      "cached": result.get("cached"), "reasoning": result.get("reasoning"),
                      "usd_basis": result.get("usd_basis"), "finish": result["finish"], "t": t0}
            records.append(record)
            clean = (status == 200 and result["in"] is not None
                     and isinstance(result["out"], int) and result["out"] > 0
                     and result["text"] and not result["anomaly"])
            if not clean:
                consecutive_errors += 1
                errors.append({"call": index + 1, "status": status, "anomaly": bool(result["anomaly"]),
                               "empty": not result["text"], "usage_missing": result["in"] is None, "t": t0})
                recent = [e for e in errors if t0 - e.get("t", t0) <= 60]
                if status is None or (isinstance(status, int) and status >= 500) or len(recent) >= 3:
                    halt = "provider_error" if status is None or status != 200 else "error_burst"
                    break
            else:
                consecutive_errors = 0
        except BudgetExceeded:
            halt = "token_cap"
            errors.append({"call": index + 1, "error": "BudgetExceeded"})
            break
        except Exception as exc:  # noqa: BLE001 - record class only; exception text can contain credentials
            halt = f"transport:{type(exc).__name__}"
            errors.append({"call": index + 1, "error": type(exc).__name__})
            break
        if time.monotonic() >= deadline:
            halt = "wall_cap"
            break
        if index + 1 < args.calls and args.backoff_s:
            delay = min(30.0, args.backoff_s * (2 ** max(0, consecutive_errors - 1)))
            time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
    wall_s = time.monotonic() - started
    summary = gov.summary()
    by_model = summary.get("by_model", {}).get(model, {})
    tokens_in = sum(r["in"] or 0 for r in records)
    tokens_out = sum(r["out"] or 0 for r in records)
    clean = sum(r["status"] == 200 and r["in"] is not None and (r["out"] or 0) > 0
                and not r["empty"] and not r["anomaly"] for r in records)
    metrics_complete = (by_model.get("calls") == len(records) and by_model.get("in") == tokens_in
                        and by_model.get("out") == tokens_out
                        and by_model.get("reasoning") == sum(r.get("reasoning") or 0 for r in records)
                        and by_model.get("cached") == sum(r.get("cached") or 0 for r in records))
    passed = (halt is None and len(records) == args.calls and clean == args.calls and metrics_complete
              and tokens_in > 0 and tokens_out > 0
              and summary.get("unpriced") is True and summary.get("usd_budget_enforced") is False
              and summary.get("usd_basis") == "unpriced_scientific"
              and all(r.get("usd_basis") == "unpriced_scientific" for r in records)
              and wall_s <= args.wall_cap_s)
    result = {"models": [model], "passed": passed, "halt": halt, "calls": len(records),
              "requested_calls": args.calls, "clean_calls": clean, "wall_s": wall_s,
              "usd_basis": "unpriced_scientific", "records": records, "errors": errors,
              "scientific_metrics": {
                  "calls": len(records), "tokens_in": tokens_in, "tokens_out": tokens_out,
                  "reasoning_tokens": by_model.get("reasoning", 0),
                  "cached_input_tokens": by_model.get("cached", 0),
                  "non200": by_model.get("non200", 0),
                  "max_call_latency_s": max((r["lat_s"] for r in records), default=0.0),
                  "wall_s": wall_s, "token_caps": summary.get("token_caps"),
                  "metrics_complete": metrics_complete,
                  "unpriced": summary.get("unpriced"), "usd_basis": summary.get("usd_basis"),
                  "usd_budget_enforced": summary.get("usd_budget_enforced")},
              "t": time.strftime("%FT%TZ", time.gmtime(started_wall))}
    with out.open("x") as f:
        json.dump(result, f, indent=1)
        f.write("\n")
    print(json.dumps({k: result[k] for k in ("passed", "halt", "calls", "clean_calls", "wall_s",
                                               "scientific_metrics")}, indent=1))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
