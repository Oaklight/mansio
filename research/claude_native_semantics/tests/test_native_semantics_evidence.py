"""Consistency, privacy, and secret checks for native semantics evidence."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence.json"
TRACE_SUMMARY = ROOT / "trace_summary.json"
TRACES = ROOT / "traces"

SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
    re.compile(r"ANTHROPIC_API_KEY\s*="),
    re.compile(r"ROSETTA_API_KEY\s*="),
    re.compile(r"CLAUDE_CODE_MESSAGING_TOKEN\s*="),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_installed_version_and_hidden_flags_evidence() -> None:
    data = _load(EVIDENCE)
    assert data["version"]["returncode"] == 0
    assert data["version"]["stdout"].strip().startswith("2.1.352")
    assert data["flag_probes"]["agent_teams_flag_accepted_with_version"]["returncode"] == 0
    assert (
        data["flag_probes"]["teammate_mode_flag_accepted_with_version"]["returncode"]
        == 0
    )
    assert data["help"]["mentions_agent_teams_flag"] is False
    assert data["help"]["mentions_teammate_mode_flag"] is False
    assert data["help"]["mentions_bg"] is True
    assert "package.json" in data["package"]
    assert data["package"]["package.json"]["sha256"]
    assert "sdk-tools.d.ts" in data["package"]
    assert "bin/claude.exe" in data["package"]


def test_sdk_schemas_and_documentation_quotes() -> None:
    data = _load(EVIDENCE)
    sdk = data["sdk_types"]
    assert "name?: string" in sdk["AgentInput"]
    assert "Deprecated; ignored" in sdk["AgentInput"]
    assert "team_name?: string" in sdk["AgentInput"]
    assert "addBlocks?: string[]" in sdk["TaskUpdateInput"]
    assert "addBlockedBy?: string[]" in sdk["TaskUpdateInput"]
    assert "owner?: string" in sdk["TaskUpdateInput"]
    assert "blockedBy: string[]" in sdk["TaskListOutput"]

    docs = data["docs"]
    agent_teams = docs["agent-teams"]
    assert agent_teams["error"] is None
    texts = "\n".join(item["text"] for item in agent_teams["findings"])
    assert "experimental and disabled by default" in texts
    assert "Spawning teammates also requires an interactive session" in texts
    assert "mailbox is a JSON file" in texts
    assert "One team per session" in texts
    assert "No nested teams" in texts
    assert "Lead is fixed" in texts
    assert "Task status can lag" in texts

    cross = docs["cross-session-messaging"]
    cross_texts = "\n".join(item["text"] for item in cross["findings"])
    assert "Plain text only" in cross_texts
    assert "Message loops are throttled" in cross_texts
    assert "queues at most 50" in cross_texts
    assert "A `-p` session can't show the approval dialog" in cross_texts

    tools = docs["tools-reference"]
    tools_texts = "\n".join(item["text"] for item in tools["findings"])
    assert "TaskCreate" in tools_texts
    assert "background sessions" in tools_texts

    for name, entry in docs.items():
        assert entry["error"] is None, (name, entry["error"])
        assert entry["sha256"]
        assert entry["line_count"] > 100


def test_trace_summary_captures_observed_native_behavior() -> None:
    summary = _load(TRACE_SUMMARY)

    headless1 = summary["headless_probe1"]
    assert headless1["meta"]["returncode"] == 1
    assert "ListAgents" in headless1["init"]["tools"]
    assert "SendMessage" in headless1["init"]["tools"]
    assert "TaskCreate" not in headless1["init"]["tools"]
    assert headless1["team_directory_observed"] is False

    headless2 = summary["headless_probe2"]
    assert headless2["meta"]["returncode"] == 0
    for required in ("TaskCreate", "TaskList", "TaskUpdate", "SendMessage", "ListAgents"):
        assert required in headless2["init"]["tools"]
    agent_calls = [
        item for item in headless2["tool_uses"] if item["name"] == "Agent"
    ]
    assert len(agent_calls) == 2
    assert all("name" not in call["input"] for call in agent_calls)
    assert headless2["team_directory_observed"] is False
    assert len(headless2["subagent_metas"]) == 2
    for meta in headless2["subagent_metas"].values():
        assert meta["requestNonInteractive"] is True
        assert meta["requestShape"] == "background"
        assert meta["agentType"] == "general-purpose"

    interactive = summary["interactive_probe2"]
    members = {member["name"]: member for member in interactive["team_config_live"]["members"]}
    assert set(members) == {"team-lead", "alpha", "beta"}
    assert members["alpha"]["backendType"] == "in-process"
    assert members["beta"]["backendType"] == "in-process"
    session_events = interactive["session_tool_events"]
    task_create = [event for event in session_events if event["name"] == "TaskCreate"]
    assert task_create and "trace-alpha" in task_create[0]["input"]["subject"]
    spawn = [
        event
        for event in session_events
        if event["name"] == "Agent" and event["input"].get("name") in {"alpha", "beta"}
    ]
    assert {event["input"]["name"] for event in spawn} == {"alpha", "beta"}
    task_lists = [
        event
        for event in session_events
        if event["name"] == "TaskList" and "No tasks found" in event["result"]
    ]
    assert task_lists, "expected observed lead TaskList No tasks found after completion"

    subagents = interactive["subagent_transcripts"]
    by_name = {
        item["meta"]["name"]: item for item in subagents.values() if item["meta"]
    }
    assert set(by_name) == {"alpha", "beta"}
    alpha_tools = {call["name"] for call in by_name["alpha"]["tool_uses"]}
    assert {"TaskList", "TaskUpdate", "Bash", "SendMessage"} <= alpha_tools
    assert any(
        isinstance(result, str) and "TRACE_BASH" in result
        for result in by_name["alpha"]["tool_results"]
    )
    beta_tools = {call["name"] for call in by_name["beta"]["tool_uses"]}
    assert {"TaskList", "SendMessage"} <= beta_tools
    assert any(
        call["name"] == "SendMessage" and call["input"].get("to") == "alpha"
        for call in by_name["beta"]["tool_uses"]
    )
    assert any(
        call["name"] == "SendMessage" and call["input"].get("to") == "beta"
        for call in by_name["alpha"]["tool_uses"]
    )

    assert "backgrounded" in summary["bg_help_probe"]["stdout"]
    assert summary["bg_help_probe"]["stderr"] == ""


def test_sanitized_transcripts_and_no_secret_patterns() -> None:
    sanitized = (
        TRACES
        / "interactive_team_probe2"
        / "transcript"
        / "session.sanitized.jsonl"
    )
    text = sanitized.read_text(encoding="utf-8")
    assert "Peer sessions (redacted)" in text
    assert not re.search(r"Peer sessions \(\d+\):", text)
    assert not (sanitized.parent / "session.jsonl").exists()
    for path in TRACES.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            assert pattern.search(data) is None, (path, pattern.pattern)
