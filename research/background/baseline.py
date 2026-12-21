#!/usr/bin/env python3
"""Single-agent manually dispatched baseline for the background study.

One Claude Code CLI invocation receives the full objective directly, without
Mansio mailbox/leases/CAS or worker decomposition.  This is a bounded n=1
comparison of direct manual dispatch vs the Mansio-coordinated swarm; it is
not a controlled performance benchmark.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from research.background.swarm import (
    _claude_version,
    _git_info,
    parse_json_object,
    sha256_text,
)

BASELINE_PROMPT = """\
You are a single manually dispatched research worker (no multi-agent
coordination).  Conduct a bounded, evidence-based literature and open-source
GitHub architecture review for Mansio v1.  Investigate actual repositories and
source/docs, not marketing pages: temporalio/temporal, Cadence,
nats-io/nats-server (JetStream), rabbitmq/rabbitmq-server, ray-project/ray,
akka/akka, microsoft/autogen, langchain-ai/langgraph, OpenAI Swarm,
crewAIInc/crewAI, google-a2a/A2A, modelcontextprotocol/specification, plus
verified GitHub-search comparators.  Prioritize 5-8 deep dives; pin verified
commit SHA/tag and code paths; compare execution model, durable state,
claim/lease/ack, agent membership, delegation, dependency graph, crash
recovery, multi-host topology, agent communication, and gaps.  Use Bash curl
or git only to fetch/verify every cited source; never invent URLs, commits,
paths, dates, or claims.  Return ONLY one JSON object:
{{"summary": "...", "report_markdown": "...comparison matrix, citation table, design lessons, gaps...", "findings": [{{"source_title": "...", "url": "https://...", "date_text": "...", "claim": "...", "relevance": "..."}}]}}

Objective:
{objective}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--objective", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--max-budget-usd", type=float, default=2.5)
    parser.add_argument("--call-timeout-s", type=float, default=420.0)
    args = parser.parse_args(argv)

    source_info = _git_info(Path(__file__).resolve().parents[2])
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    prompt = BASELINE_PROMPT.format(objective=args.objective)
    work_dir = out_dir / "baseline_work"
    work_dir.mkdir(exist_ok=True)
    cmd = [
        args.claude_bin,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--max-turns",
        str(args.max_turns),
        "--tools",
        "Bash",
        "--allowedTools",
        "Bash",
        "--permission-mode",
        "dontAsk",
        "--safe-mode",
        "--strict-mcp-config",
        "--model",
        args.model,
        "--max-budget-usd",
        str(args.max_budget_usd),
        "--no-session-persistence",
    ]
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=args.call_timeout_s,
            check=False,
        )
        returncode = proc.returncode
        stdout = proc.stdout
        stderr = proc.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
    wall_ms = round((time.monotonic() - started) * 1000, 3)
    try:
        parsed = json.loads(stdout)
        if not isinstance(parsed, dict):
            parsed = {}
    except json.JSONDecodeError:
        parsed = {}
    result_text = parsed.get("result") if isinstance(parsed.get("result"), str) else ""
    result_json = parse_json_object(result_text) if result_text else None
    raw_record = {
        "command": cmd[:-1] + [prompt[:80] + "..."],
        "prompt": prompt,
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_ms": wall_ms,
        "stdout_text": stdout,
        "stderr_text": stderr,
    }
    (out_dir / "baseline_raw.json").write_text(
        json.dumps(raw_record, indent=2, sort_keys=True), encoding="utf-8"
    )
    usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    tokens_total = (
        int(usage.get("input_tokens", 0) or 0)
        + int(usage.get("output_tokens", 0) or 0)
        + int(usage.get("cache_creation_input_tokens", 0) or 0)
        + int(usage.get("cache_read_input_tokens", 0) or 0)
        if usage
        else 0
    )
    summary = {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": "single_agent_manual_dispatch",
        "host": os.uname().nodename,
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "source": source_info,
        "objective_sha256": sha256_text(args.objective),
        "model_requested": args.model,
        "model_reported": sorted(
            (parsed.get("modelUsage") or {}).keys()
            if isinstance(parsed.get("modelUsage"), dict)
            else []
        ),
        "claude_cli_version": _claude_version(args.claude_bin),
        "max_turns": args.max_turns,
        "max_budget_usd": args.max_budget_usd,
        "num_turns": parsed.get("num_turns"),
        "is_error": parsed.get("is_error"),
        "subtype": parsed.get("subtype"),
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_ms": wall_ms,
        "usage": usage,
        "tokens_total": tokens_total,
        "cost_usd": parsed.get("total_cost_usd"),
        "json_parse_ok": result_json is not None,
        "findings_count": (
            len(result_json.get("findings") or [])
            if isinstance(result_json, dict) and isinstance(result_json.get("findings"), list)
            else 0
        ),
        "report_markdown_chars": (
            len(str(result_json.get("report_markdown") or ""))
            if isinstance(result_json, dict)
            else 0
        ),
        "report_markdown": (
            str(result_json.get("report_markdown") or "")
            if isinstance(result_json, dict)
            else ""
        ),
        "findings": (
            result_json.get("findings") if isinstance(result_json, dict) else None
        ),
    }
    (out_dir / "baseline_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "out_dir": str(out_dir),
                "wall_ms": wall_ms,
                "cost_usd": summary["cost_usd"],
                "tokens_total": tokens_total,
                "json_parse_ok": summary["json_parse_ok"],
                "findings_count": summary["findings_count"],
                "report_markdown_chars": summary["report_markdown_chars"],
            },
            sort_keys=True,
        )
    )
    return 0 if (returncode == 0 and not timed_out and result_json is not None) else 1


if __name__ == "__main__":
    raise SystemExit(main())
