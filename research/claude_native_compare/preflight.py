#!/usr/bin/env python3
"""Pre-live capability/model-equality/permission preflight gate."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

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
    model_equal = bool(print_models) and print_models == interactive_models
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
    result = {
        "preflight_date": "2026-12-21",
        "source_state": source_state,
        "tree_clean_gate_pass": tree_clean,
        "print": print_result,
        "interactive": interactive_result,
        "authoritative_message_models": {
            "print": print_models,
            "interactive": interactive_models,
            "equal": model_equal,
        },
        "banner_identity_fields": {
            "print_model_usage": print_result.get("banner_model_usage"),
            "interactive_transcript_message_models": interactive_models,
        },
        "permission_gate_pass": permission_pass,
        "trust_dialog_seen": interactive_result.get("trust_dialog_seen"),
        "pass": bool(model_equal and permission_pass and tree_clean),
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
                "trust_dialog_seen": result["trust_dialog_seen"],
                "raw_local_root": str(raw_root),
            },
            sort_keys=True,
        )
    )
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
