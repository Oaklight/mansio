"""Summarize captured native Claude Code capability traces into JSON evidence."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
TRACES = ROOT / "traces"
OUT = ROOT / "trace_summary.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def parse_stream(path: Path) -> dict[str, Any]:
    events = load_jsonl(path)
    init = next(
        (
            event
            for event in events
            if event.get("type") == "system" and event.get("subtype") == "init"
        ),
        {},
    )
    tool_uses = []
    texts = []
    result_events = []
    for event in events:
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    tool_uses.append(
                        {"name": block.get("name"), "input": block.get("input")}
                    )
                elif block.get("type") == "text":
                    texts.append(block.get("text", ""))
        elif event.get("type") == "result":
            result_events.append(
                {
                    key: event.get(key)
                    for key in (
                        "subtype",
                        "is_error",
                        "duration_ms",
                        "num_turns",
                        "total_cost_usd",
                        "usage",
                        "errors",
                        "result",
                        "session_id",
                    )
                    if key in event
                }
            )
    return {
        "init": {
            "session_id": init.get("session_id"),
            "model": init.get("model"),
            "cwd": init.get("cwd"),
            "permission_mode": init.get("permissionMode"),
            "tools": init.get("tools"),
            "mcp_servers": init.get("mcp_servers"),
            "messaging_socket_path_present": init.get("messaging_socket_path") is not None,
        },
        "tool_uses": tool_uses,
        "texts": texts,
        "result_events": result_events,
    }


def parse_interactive_session(path: Path) -> dict[str, Any]:
    events = load_jsonl(path)
    tool_uses = []
    pending: dict[str, dict[str, Any]] = {}
    tool_events = []
    for event in events:
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    item = {"name": block.get("name"), "input": block.get("input")}
                    tool_uses.append(item)
                    pending[str(block.get("id"))] = item
        elif event.get("type") == "user":
            content = event.get("message", {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        call = pending.get(str(block.get("tool_use_id")), {})
                        result = block.get("content")
                        if isinstance(result, list):
                            result = " ".join(
                                str(item.get("text", item))
                                if isinstance(item, dict)
                                else str(item)
                                for item in result
                            )
                        tool_events.append(
                            {
                                "name": call.get("name"),
                                "input": call.get("input"),
                                "result": str(result),
                            }
                        )
    return {"tool_uses": tool_uses, "tool_events": tool_events}


def parse_subagent_transcript(path: Path) -> dict[str, Any]:
    events = load_jsonl(path)
    tool_uses = []
    tool_results = []
    texts = []
    for event in events:
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    tool_uses.append(
                        {"name": block.get("name"), "input": block.get("input")}
                    )
                elif block.get("type") == "text":
                    texts.append(block.get("text", ""))
        elif event.get("type") == "user":
            content = event.get("message", {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tool_results.append(block.get("content"))
    return {
        "tool_uses": tool_uses,
        "tool_results": tool_results,
        "texts": texts,
    }


def main() -> None:
    headless1 = TRACES / "headless_agent_teams_probe.jsonl"
    headless2 = TRACES / "headless_agent_teams_probe2.jsonl"
    session_sanitized = (
        TRACES
        / "interactive_team_probe2"
        / "transcript"
        / "session.sanitized.jsonl"
    )
    team_config = (
        TRACES / "interactive_team_probe2" / "team_live" / "config.json"
    )
    team_config_live = json.loads(team_config.read_text(encoding="utf-8"))
    subagents_dir = TRACES / "interactive_team_probe2" / "transcript" / "subagents"
    interactive_subagents = {}
    for path in sorted(subagents_dir.glob("agent-*.jsonl")):
        meta_path = path.with_suffix(".meta.json")
        interactive_subagents[path.name] = {
            "meta": json.loads(meta_path.read_text(encoding="utf-8"))
            if meta_path.exists()
            else None,
            **parse_subagent_transcript(path),
        }
    headless2_subagents = {}
    headless2_subagents_dir = TRACES / "headless_agent_teams_probe2_subagents"
    for meta_path in sorted(headless2_subagents_dir.glob("*.meta.json")):
        headless2_subagents[meta_path.name] = json.loads(
            meta_path.read_text(encoding="utf-8")
        )
    headless1_sid = (parse_stream(headless1).get("init") or {}).get("session_id") or ""
    headless2_parsed = parse_stream(headless2)
    headless2_meta = json.loads(
        (TRACES / "headless_agent_teams_probe2.meta.json").read_text(encoding="utf-8")
    )
    headless2_sid = headless2_meta.get("session_id") or ""
    headless2_team_dir = Path.home() / ".claude" / "teams" / f"session-{str(headless2_sid)[:8]}"
    summary = {
        "headless_probe1": {
            "description": "claude -p with CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1, default tool config, prompt asking Agent(name alpha/beta)",
            "meta": json.loads(
                (TRACES / "headless_agent_teams_probe.meta.json").read_text(
                    encoding="utf-8"
                )
            ),
            **parse_stream(headless1),
            "team_directory_observed": (
                Path.home()
                / ".claude"
                / "teams"
                / f"session-{str(headless1_sid)[:8]}"
            ).exists(),
            "note": "Init tools exposed ListAgents/SendMessage/Task; TaskCreate/TaskList/TaskUpdate absent without opt-in; Agent was deferred behind ToolSearch and the model hit max-turns before calling it. Absence of a session team directory was checked against ~/.claude/teams at summarize time.",
        },
        "headless_probe2": {
            "description": "claude -p with CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1 and --tools including Agent/SendMessage/ListAgents/TaskCreate/TaskGet/TaskList/TaskUpdate",
            "meta": headless2_meta,
            **headless2_parsed,
            "subagent_metas": headless2_subagents,
            "session_id": headless2_meta.get("session_id"),
            "team_directory_observed": headless2_team_dir.exists(),
            "transcript_paths": headless2_meta.get("transcript_paths", []),
            "note": "Agent calls launched ordinary background general-purpose subagents (requestNonInteractive=true, requestShape=background); no native team directory was present. The model omitted Agent.name despite the prompt; the docs explicitly say a named subagent in -p runs as an ordinary subagent, while this observed trace did not supply Agent.name.",
        },
        "interactive_probe2": {
            "description": "Interactive Claude Code TUI driven through an isolated tmux PTY, with CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1, --teammate-mode in-process, --tools including Agent/SendMessage/ListAgents/Task*",
            "team_config_live": team_config_live,
            "session_transcript": str(session_sanitized.relative_to(ROOT)),
            "session_transcript_sha256": sha256(session_sanitized),
            "session_tool_uses": parse_interactive_session(session_sanitized)[
                "tool_uses"
            ],
            "session_tool_events": parse_interactive_session(session_sanitized)[
                "tool_events"
            ],
            "subagent_transcripts": interactive_subagents,
            "pane_final_path": str(
                (
                    TRACES
                    / "interactive_team_probe2"
                    / "pane_final_before_exit.txt"
                ).relative_to(ROOT)
            ),
            "notes": [
                "Native Agent Teams spawned in-process teammates alpha and beta with native Agent(name=...).",
                "Teammates used shared TaskList/TaskUpdate, Bash printf TRACE_BASH (succeeded under lead bypassPermissions), and SendMessage alpha<->beta.",
                "Lead TaskList returned 'No tasks found' after alpha completed task #1; the task JSON observed during the run was no longer present in ~/.claude/tasks/session-4c1a3f30 after completion.",
                "Team config directory was removed on clean /exit; tasks directory retained only .lock/.highwatermark.",
                "tmux was used only as a PTY driver for the interactive TUI; coordination was through native Agent Teams tools, not tmux prompt dispatch.",
            ],
        },
        "bg_help_probe": {
            "description": "claude --bg --help in trusted cwd $HOME/projects",
            "stdout_path": str(
                (TRACES / "bg_help_probe.stdout.txt").relative_to(ROOT)
            ),
            "stderr_path": str(
                (TRACES / "bg_help_probe.stderr.txt").relative_to(ROOT)
            ),
            "stdout": (TRACES / "bg_help_probe.stdout.txt").read_text(
                encoding="utf-8"
            ),
            "stderr": (TRACES / "bg_help_probe.stderr.txt").read_text(
                encoding="utf-8"
            ),
            "note": "It did not print help; it started background session 82ffc489 idle. It was stopped with claude stop and removed with claude rm; cleanup confirmed absent.",
        },
        "current_session_observation": {
            "tools_available_in_current_session": [
                "ListAgents",
                "SendMessage (cross-session over local UDS inbox socket)",
            ],
            "behavior_observed": [
                "ListAgents enumerated peer Claude Code sessions on this machine.",
                "SendMessage delivered plain-text cross-session messages to peer sessions by name or uds socket address; replies arrived.",
                "No shared task list across separate sessions was observed; docs state shared task list is for agents that have the Task tools within an agent team session.",
            ],
            "docs_source": "https://code.claude.com/docs/en/cross-session-messaging.md",
        },
    }
    OUT.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {OUT} sha256={sha256(OUT)}")


if __name__ == "__main__":
    main()
