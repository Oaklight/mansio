#!/usr/bin/env python3
"""Pre-live capability/model-equality/permission preflight gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from research.background.swarm import real_claude_call
from research.claude_native_compare.common import (
    RESULTS,
    collect_native_metrics,
    env_with_pythonpath,
    save_json,
)
from research.claude_native_compare.native_session import (
    cleanup_session,
    run_native_arm_once,
)
from research.claude_native_compare.redact import redact_tree, sanitize_text
from research.claude_native_compare.workload import OUTPUT_SCHEMA


def _sanitize_metadata(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, list):
        return [_sanitize_metadata(item) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_metadata(item) for key, item in value.items()}
    return value


def _source_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(Path(__file__).resolve().parents[2]), *args],
                text=True,
                timeout=10,
            ).strip()
        except Exception:  # noqa: BLE001
            return "unknown"

    status = git("status", "--porcelain")
    return {"head": git("rev-parse", "HEAD"), "dirty": bool(status), "status": status}


def print_probe(base_dir: Path) -> dict[str, Any]:
    work = base_dir / "print_work"
    work.mkdir(parents=True, exist_ok=True)
    session_id = str(uuid.uuid4())
    cmd = [
        "claude",
        "-p",
        "Reply exactly OK",
        "--output-format",
        "json",
        "--max-turns",
        "2",
        "--tools",
        "Bash",
        "--allowedTools",
        "Bash",
        "--permission-mode",
        "dontAsk",
        "--safe-mode",
        "--strict-mcp-config",
        "--model",
        "sonnet",
        "--max-budget-usd",
        "0.5",
        "--session-id",
        session_id,
    ]
    started = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=str(work),
        env=env_with_pythonpath(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    wall_ms = round((time.monotonic() - started) * 1000, 3)
    parsed: dict[str, Any] = {}
    try:
        candidate = json.loads(proc.stdout)
        if isinstance(candidate, dict):
            parsed = candidate
    except json.JSONDecodeError:
        pass
    metrics = collect_native_metrics(work, session_id)
    return {
        "session_id": session_id,
        "returncode": proc.returncode,
        "wall_ms": wall_ms,
        "is_error": parsed.get("is_error"),
        "subtype": parsed.get("subtype"),
        "banner_model_usage": sorted((parsed.get("modelUsage") or {}).keys()),
        "message_models": metrics.get("models", []),
        "transcript_exists": metrics.get("transcript_exists"),
        "transcript_path": metrics.get("lead_transcript"),
        "assistant_turns": metrics.get("assistant_turns"),
        "tokens_total": metrics.get("tokens_total"),
        "permission_denials": parsed.get("permission_denials"),
        "raw_stdout": proc.stdout[:4000],
        "stderr": proc.stderr[:2000],
    }


def persistent_session_probe(base_dir: Path) -> dict[str, Any]:
    """Verify B worker persistent claude -p session reuse and cost deltas."""
    import argparse as _argparse

    calls = base_dir / "persistent_calls"
    events = base_dir / "persistent_events.jsonl"
    ns = _argparse.Namespace(
        claude_bin="claude",
        model="sonnet",
        max_turns=2,
        max_budget_usd=0.5,
        call_timeout_s=120.0,
    )
    first = real_claude_call(
        "Reply with exactly OK",
        agent_id="worker-1",
        task_id="preflight-1",
        args=ns,
        attempt=1,
        calls_dir=calls,
        events_path=events,
        persist_session=True,
    )
    second = real_claude_call(
        "Reply with exactly OK-2",
        agent_id="worker-1",
        task_id="preflight-2",
        args=ns,
        attempt=1,
        calls_dir=calls,
        events_path=events,
        persist_session=True,
    )
    return {
        "first": {k: first.get(k) for k in (
            "session_id", "session_mode", "cost_usd", "cost_usd_cumulative",
            "message_models", "returncode", "is_error", "subtype",
            "transcript_exists", "raw_path",
        )},
        "second": {k: second.get(k) for k in (
            "session_id", "session_mode", "cost_usd", "cost_usd_cumulative",
            "message_models", "returncode", "is_error", "subtype",
            "transcript_exists", "raw_path",
        )},
        "transcript_path": second.get("transcript_path"),
        "pass": bool(
            first.get("session_mode") == "new"
            and second.get("session_mode") == "resume"
            and first.get("session_id") == second.get("session_id")
            and isinstance(first.get("cost_usd_cumulative"), (int, float))
            and isinstance(second.get("cost_usd_cumulative"), (int, float))
            and second["cost_usd_cumulative"] >= first["cost_usd_cumulative"]
            and isinstance(second.get("cost_usd"), (int, float))
            and second["cost_usd"] >= 0
            and first.get("returncode") == 0
            and second.get("returncode") == 0
            and not first.get("is_error")
            and not second.get("is_error")
        ),
    }


def interactive_probe(base_dir: Path) -> dict[str, Any]:
    run_dir = base_dir / "native_run"
    work_dir = run_dir / "work"
    session_id = str(uuid.uuid4())
    prompt = (
        "First run a Bash command yourself: `echo lead-preflight-ok`. "
        "Then use the Agent tool with name `alpha` to spawn one native teammate. "
        "Ask alpha to run the Bash command: "
        "curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "
        "https://raw.githubusercontent.com/openai/swarm/"
        "6af0b4caf37dca4526dfd98e9fbd8ce36e7eeb22/README.md"
        " and report the status code to you via SendMessage. "
        "Then reply with one short JSON object containing lead_ok, alpha_status "
        "and stop."
    )
    tmux_name = f"mansio-preflight-{session_id[:8]}"
    result = run_native_arm_once(
        run_dir=run_dir,
        work_dir=work_dir,
        session_id=session_id,
        prompt=prompt,
        tmux_name=tmux_name,
        timeout_s=180,
        stable_s=10,
    )
    metrics = result.get("metrics") or {}
    cleanup_session(tmux_name, session_id)
    per_file_tools = {
        name: info.get("tools", {})
        for name, info in (metrics.get("per_file") or {}).items()
    }
    alpha_bash = any(
        "agent-" in name and tools.get("Bash", 0) > 0
        for name, tools in per_file_tools.items()
    )
    lead_bash = any(
        "agent-" not in name and tools.get("Bash", 0) > 0
        for name, tools in per_file_tools.items()
    )
    pane = (result.get("wait") or {}).get("pane_tail", "")
    return {
        "session_id": session_id,
        "wait": result.get("wait"),
        "message_models": metrics.get("models", []),
        "tool_calls": metrics.get("tool_calls", {}),
        "per_file_tools": per_file_tools,
        "alpha_bash_observed": alpha_bash,
        "lead_bash_observed": lead_bash,
        "trust_dialog_seen": "trust" in pane.lower(),
        "send_message_count": len(metrics.get("send_messages", [])),
        "api_turns": metrics.get("assistant_turns"),
        "tokens_total": metrics.get("tokens_total"),
        "gateway_cost_usd": metrics.get("gateway_cost_usd"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-root", default="/tmp/mansio-claude-native-raw/preflight")
    parser.add_argument("--out-dir", default=str(RESULTS / "preflight"))
    args = parser.parse_args(argv)
    source_state = _source_state()
    raw_root = Path(args.raw_root) / uuid.uuid4().hex[:8]
    base = Path("/tmp") / f"mansio-preflight-{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=True)
    raw_root.mkdir(parents=True, exist_ok=True)
    raw_root.chmod(0o700)
    print_result = print_probe(base)
    interactive_result = interactive_probe(base)
    persistent_result = persistent_session_probe(base)
    persistent_transcript = persistent_result.get("transcript_path")
    if persistent_transcript and Path(persistent_transcript).is_file():
        shutil.copy2(
            Path(persistent_transcript), raw_root / "persistent_transcript.jsonl"
        )
    native_raw = base / "native_run" / "native_raw"
    if native_raw.is_dir():
        shutil.copytree(native_raw, raw_root / "native_raw", dirs_exist_ok=True)
    print_transcript = print_result.get("transcript_path")
    if print_transcript and Path(print_transcript).is_file():
        shutil.copy2(Path(print_transcript), raw_root / "print_transcript.jsonl")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sanitized = out_dir / "sanitized"
    manifest = redact_tree(raw_root, sanitized, out_dir / "redaction_manifest.json")
    print_models = sorted(set(print_result.get("message_models") or []))
    interactive_models = sorted(set(interactive_result.get("message_models") or []))
    persistent_models = sorted(
        set((persistent_result.get("first") or {}).get("message_models") or [])
        | set((persistent_result.get("second") or {}).get("message_models") or [])
    )
    model_equal = (
        bool(print_models)
        and print_models == interactive_models
        and print_models == persistent_models
    )
    permission_pass = bool(
        interactive_result.get("alpha_bash_observed")
        and interactive_result.get("lead_bash_observed")
        and not print_result.get("permission_denials")
        and not interactive_result.get("trust_dialog_seen")
    )
    tree_clean = bool(
        source_state.get("head") not in (None, "", "unknown")
        and source_state.get("dirty") is False
    )
    print_gate = bool(
        print_result.get("returncode") == 0
        and print_result.get("is_error") is False
        and not print_result.get("permission_denials")
    )
    interactive_wait = interactive_result.get("wait") or {}
    interactive_gate = bool(
        interactive_wait.get("timeout") is False
        and interactive_wait.get("budget_exceeded") is False
        and permission_pass
    )
    contract_file = Path(__file__).resolve().parent / "evidence_contract.py"
    protocol_file = Path(__file__).resolve().parent / "iteration2" / "PROTOCOL.md"
    contract_hashes = {
        "output_schema_sha256": hashlib.sha256(
            OUTPUT_SCHEMA.encode("utf-8")
        ).hexdigest(),
        "evidence_contract_sha256": hashlib.sha256(
            contract_file.read_bytes()
        ).hexdigest()
        if contract_file.is_file()
        else None,
        "protocol_v3_sha256": hashlib.sha256(
            protocol_file.read_bytes()
        ).hexdigest()
        if protocol_file.is_file()
        else None,
    }
    result = {
        "preflight_date": "2026-12-21",
        "source_state": source_state,
        "tree_clean_gate_pass": tree_clean,
        "print": print_result,
        "interactive": interactive_result,
        "persistent_session": persistent_result,
        "authoritative_message_models": {
            "print": print_models,
            "interactive": interactive_models,
            "persistent_worker": persistent_models,
            "equal": model_equal,
        },
        "banner_identity_fields": {
            "print_model_usage": print_result.get("banner_model_usage"),
            "interactive_transcript_message_models": interactive_models,
        },
        "permission_gate_pass": permission_pass,
        "trust_dialog_seen": interactive_result.get("trust_dialog_seen"),
        "persistent_session_gate_pass": bool(persistent_result.get("pass")),
        "print_gate_pass": print_gate,
        "interactive_gate_pass": interactive_gate,
        "contract_hashes": contract_hashes,
        "pass": bool(
            model_equal
            and permission_pass
            and print_gate
            and interactive_gate
            and persistent_result.get("pass")
            and tree_clean
        ),
        "sanitized_files": len(manifest.get("files", [])),
        "redaction_counts": manifest.get("counts"),
        "raw_local_root": str(raw_root),
    }
    save_json(out_dir / "preflight_result.json", _sanitize_metadata(result))
    shutil.rmtree(base, ignore_errors=True)
    print(
        json.dumps(
            {
                "pass": result["pass"],
                "model_equal": model_equal,
                "print_models": print_models,
                "interactive_models": interactive_models,
                "alpha_bash_observed": permission_pass,
                "persistent_session_pass": result["persistent_session_gate_pass"],
                "trust_dialog_seen": result["trust_dialog_seen"],
                "raw_local_root": str(raw_root),
            },
            sort_keys=True,
        )
    )
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
