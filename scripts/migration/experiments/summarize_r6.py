#!/usr/bin/env python3
"""Summarize an R6 multi-model result JSON as markdown tables."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _pct(value: float | None) -> str:
    return "" if value is None else f"{value * 100:.1f}%"


def _num(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.1f}" if abs(value) < 1000 else f"{value:.0f}"


def _roles(roles: dict[str, str]) -> str:
    return " / ".join(
        f"{role[:1]}={roles[role]}"
        for role in ("router", "planner", "worker", "verifier")
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True)
    parser.add_argument("--out")
    args = parser.parse_args()
    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    availability = data.get("model_availability", {})
    lines: list[str] = []
    lines.append(
        f"status={data.get('status')} configs={len(data.get('configs', []))}/"
        f"{data.get('configs_requested')} trials={data.get('trials_completed')}/"
        f"{data.get('trials_requested')} calls={data.get('model_calls_total')} "
        f"tokens={data.get('total_tokens_all_calls')} elapsed={data.get('elapsed_s')}s"
    )
    lines.append(
        "requested="
        + ", ".join(availability.get("requested", []))
        + " resolved="
        + json.dumps(availability.get("resolved_models", {}), sort_keys=True)
    )
    lines.append("")
    lines.append(
        "| config | type | roles (r/p/w/v) | trials | completion | oracle | verified yield | verifier agree | false acc/rej | calls | retries | timeouts | failures | latency p50/p95 ms | tokens (p/c/r/total) | tokens/verified | cost USD | cost/verified |"
    )
    lines.append(
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | --- | ---: | --- | --- |"
    )
    for agg in data.get("aggregates", []):
        lat = agg.get("latency_ms", {}).get("all_attempts", {})
        tok = agg.get("tokens", {})
        agree = (
            f"{agg['verifier_agreement_count']}/{agg['verifier_decisions']}"
            if agg.get("verifier_decisions")
            else ""
        )
        lines.append(
            "| {cid} | {team} | {roles} | {trials} | {comp} | {oracle} | {ver} | {agree} | {fa}/{fr} | {calls} | {retries} | {timeouts} | {failures} | {p50}/{p95} | {pt}/{ct}/{rt}/{tt} | {tpv} | {cost} | {cpv} |".format(
                cid=agg["config_id"],
                team=agg["team_type"],
                roles=_roles(agg["roles"]),
                trials=agg["trials"],
                comp=_pct(agg.get("completion_rate")),
                oracle=_pct(agg.get("oracle_correct_rate")),
                ver=_pct(agg.get("verified_yield_rate")),
                agree=agree,
                fa=agg.get("false_accepts", 0),
                fr=agg.get("false_rejects", 0),
                calls=agg.get("call_count", 0),
                retries=agg.get("retry_count", 0),
                timeouts=agg.get("timeout_count", 0),
                failures=agg.get("failure_count", 0),
                p50=_num(lat.get("p50")),
                p95=_num(lat.get("p95")),
                pt=tok.get("prompt_tokens", 0),
                ct=tok.get("completion_tokens", 0),
                rt=tok.get("reasoning_tokens", 0),
                tt=tok.get("total_tokens", 0),
                tpv=agg.get("tokens_per_verified_result")
                if agg.get("tokens_per_verified_result") is not None
                else "",
                cost="unavailable" if agg.get("cost_usd") is None else agg["cost_usd"],
                cpv="unavailable"
                if agg.get("cost_per_verified_result_usd") is None
                else agg["cost_per_verified_result_usd"],
            )
        )
    lines.append("")
    lines.append(
        "| config | scale | tasks | completion | oracle | verified | calls | tokens | wall ms | p50/p95 ms |"
    )
    lines.append(
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"
    )
    for agg in data.get("aggregates", []):
        for scale, row in sorted(
            agg.get("by_scale", {}).items(), key=lambda kv: int(kv[0])
        ):
            lat = row.get("latency_ms", {}).get("all_attempts", {})
            lines.append(
                f"| {agg['config_id']} | {scale} | {row['tasks_total']} | "
                f"{_pct(row.get('completion_rate'))} | {_pct(row.get('oracle_correct_rate'))} | "
                f"{_pct(row.get('verified_yield_rate'))} | {row.get('call_count', 0)} | "
                f"{row.get('tokens', {}).get('total_tokens', 0)} | "
                f"{_num(row.get('wall_ms', {}).get('p50'))} | "
                f"{_num(lat.get('p50'))}/{_num(lat.get('p95'))} |"
            )
    text = "\n".join(lines) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
