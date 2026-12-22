"""Capture installed Claude Code native-coordination semantics evidence.

This script performs read-only inspection of the installed Claude Code CLI,
its package files, and official documentation.  It does not make model calls
and does not record credentials or other session data.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "evidence.json"

DOC_URLS = {
    "agent-teams": "https://code.claude.com/docs/en/agent-teams.md",
    "tools-reference": "https://code.claude.com/docs/en/tools-reference.md",
    "cross-session-messaging": "https://code.claude.com/docs/en/cross-session-messaging.md",
    "headless": "https://code.claude.com/docs/en/headless.md",
    "sub-agents": "https://code.claude.com/docs/en/sub-agents.md",
    "agent-view": "https://code.claude.com/docs/en/agent-view.md",
    "cli-reference": "https://code.claude.com/docs/en/cli-reference.md",
}

DOC_PATTERNS = {
    "agent-teams": [
        r"Agent teams are experimental and disabled by default.*",
        r"Spawning teammates also requires an interactive session.*",
        r"Each agent's mailbox is a JSON file.*",
        r"Teams and tasks are stored locally.*",
        r"Team config.*",
        r"Task list.*",
        r"Claude Code removes the team config directory.*",
        r"\*\*Exiting and resuming leaves in-process teammates stopped\*\*.*",
        r"\*\*Task status can lag\*\*.*",
        r"\*\*One team per session\*\*.*",
        r"\*\*No nested teams\*\*.*",
        r"\*\*Lead is fixed\*\*.*",
        r"\*\*No background subagents from in-process teammates\*\*.*",
        r"Agents \[without the Task tools\].*",
    ],
    "tools-reference": [
        r"\| `Agent` \|.*",
        r"\| `ListAgents` \|.*",
        r"\| `SendMessage` \|.*",
        r"\| `TaskCreate` \|.*",
        r"\| `TaskUpdate` \|.*",
        r"The task-tracking tools, `TaskCreate`.*",
        r"A subagent has the task-tracking tools only when.*",
        r"An in-process \[agent team\].*",
        r"In \[background sessions\].*Claude Code provides the same tools on every model.*",
    ],
    "cross-session-messaging": [
        r"Cross-session messaging requires Claude Code.*",
        r"Claude discovers the target with `ListAgents` and sends with `SendMessage`.*",
        r"NOTE:\n\n> To let an \[Agent SDK\].*",
        r"A `-p` session can't show the approval dialog.*",
        r"Claude Code binds an inbox socket for a \[`claude -p`\].*",
        r"\* \*\*Plain text only\*\*.*",
        r"\* \*\*Same-machine message size is capped\*\*.*",
        r"\* \*\*Rapid bursts to one session are refused.*",
        r"\* \*\*Message loops are throttled\*\*.*",
        r"\* \*\*Sending can pause after a long exchange\*\*.*",
        r"Set [`crossSessionInbound`].*",
    ],
    "headless": [
        r"To run Claude Code in non-interactive mode, pass `-p`.*",
        r"`--max-budget-usd`.*",
        r"`--max-turns`.*",
        r"Choose a `--tools` list.*",
        r"Add `--bare`.*",
    ],
    "sub-agents": [
        r"### Subagent names.*",
        r"Claude uses the `SendMessage` tool with the agent's ID or name.*",
        r"`SendMessage` doesn't require \[agent teams\].*",
    ],
    "agent-view": [
        r"Pass `--bg` or its long form `--background`.*",
        r"Claude Code rejects `--bg` combined with `-p`.*",
        r"Checks \[workspace trust\].*",
        r"In \[background sessions\].*",
    ],
    "cli-reference": [
        r"\| `--bg`, `--background` \|.*",
        r"\| `--teammate-mode` \|.*",
        r"\| `--tools` \|.*",
        r"\| `--settings` \|.*",
    ],
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(cmd: list[str], *, timeout: float = 30.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "argv": cmd,
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
    except Exception as exc:  # noqa: BLE001
        return {"argv": cmd, "error": f"{type(exc).__name__}: {exc}"}


def package_root(claude_bin: str) -> Path | None:
    resolved = Path(shutil.which(claude_bin) or claude_bin).resolve()
    # bin/claude.exe -> package root
    for parent in resolved.parents:
        if (parent / "package.json").is_file() and (parent / "sdk-tools.d.ts").is_file():
            return parent
    return None


def parse_sdk_types(text: str, names: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in names:
        match = re.search(
            rf"(export interface {re.escape(name)}\s*\{{.*?\n\}})", text, re.S
        )
        result[name] = match.group(1) if match else ""
    return result


def fetch_doc(url: str) -> tuple[str | None, str | None]:
    request = urllib.request.Request(
        url, headers={"Accept": "text/markdown", "User-Agent": "mansio-native-semantics-audit"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return raw.decode("utf-8", errors="replace"), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def extract_patterns(text: str, patterns: list[str], limit_per_pattern: int = 3) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    lines = text.splitlines()
    for pattern in patterns:
        matched = 0
        for line_no, line in enumerate(lines, 1):
            if re.search(pattern, line):
                findings.append(
                    {"pattern": pattern, "line": line_no, "text": line.strip()}
                )
                matched += 1
                if matched >= limit_per_pattern:
                    break
    return findings


def main() -> None:
    claude = shutil.which("claude") or "claude"
    version = run([claude, "--version"])
    help_cmd = run([claude, "--help"])
    agent_teams_probe = run([claude, "--agent-teams", "--version"])
    teammate_mode_probe = run([claude, "--teammate-mode", "in-process", "--version"])
    agents_json_help = run([claude, "agents", "--help"])
    pkg = package_root(claude)
    package_meta: dict[str, Any] = {}
    sdk_types: dict[str, str] = {}
    if pkg is not None:
        pkg_files = {
            name: pkg / name
            for name in ("package.json", "sdk-tools.d.ts", "README.md", "bin/claude.exe")
        }
        for name, path in pkg_files.items():
            if path.is_file():
                digest = sha256_bytes(path.read_bytes())
                package_meta[name] = {
                    "path": str(path),
                    "size": path.stat().st_size,
                    "sha256": digest,
                }
        sdk_path = pkg / "sdk-tools.d.ts"
        if sdk_path.is_file():
            sdk_text = sdk_path.read_text(encoding="utf-8")
            sdk_types = parse_sdk_types(
                sdk_text,
                [
                    "AgentInput",
                    "TaskCreateInput",
                    "TaskGetInput",
                    "TaskUpdateInput",
                    "TaskListInput",
                    "TaskCreateOutput",
                    "TaskGetOutput",
                    "TaskUpdateOutput",
                    "TaskListOutput",
                ],
            )
    docs: dict[str, Any] = {}
    for name, url in DOC_URLS.items():
        text, error = fetch_doc(url)
        entry: dict[str, Any] = {"url": url, "error": error}
        if text is not None:
            entry["sha256"] = sha256_bytes(text.encode("utf-8"))
            entry["line_count"] = len(text.splitlines())
            entry["findings"] = extract_patterns(text, DOC_PATTERNS.get(name, []))
            # Record availability of explicit team-related identifiers in docs.
            entry["contains"] = {
                term: (text.find(term) >= 0)
                for term in (
                    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
                    "SendMessage",
                    "ListAgents",
                    "TaskCreate",
                    "TaskList",
                    "teammateMode",
                    "crossSessionInbound",
                    "--teammate-mode",
                    "--agent-teams",
                )
            }
        docs[name] = entry

    evidence = {
        "observed_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "host": platform.node(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "claude_bin": shutil.which("claude") or "claude",
        "version": version,
        "help": {
            "returncode": help_cmd.get("returncode"),
            "sha256": sha256_bytes((help_cmd.get("stdout") or "").encode("utf-8")),
            "mentions_agent_teams_flag": "--agent-teams" in (help_cmd.get("stdout") or ""),
            "mentions_teammate_mode_flag": "--teammate-mode" in (help_cmd.get("stdout") or ""),
            "mentions_bg": "--bg" in (help_cmd.get("stdout") or ""),
            "mentions_agents_command": "agents [options]" in (help_cmd.get("stdout") or ""),
            "mentions_agents_json": "--json" in (agents_json_help.get("stdout") or ""),
            "relevant_lines": [
                line
                for line in (help_cmd.get("stdout") or "").splitlines()
                if any(
                    token in line
                    for token in (
                        "--agents",
                        "--agent ",
                        "--bg",
                        "--tools",
                        "--allowedTools",
                        "--settings",
                        "--max-budget-usd",
                        "--max-turns",
                        "agents [options]",
                    )
                )
            ],
        },
        "flag_probes": {
            "agent_teams_flag_accepted_with_version": {
                "returncode": agent_teams_probe.get("returncode"),
                "stdout": (agent_teams_probe.get("stdout") or "").strip(),
                "stderr": (agent_teams_probe.get("stderr") or "").strip(),
            },
            "teammate_mode_flag_accepted_with_version": {
                "returncode": teammate_mode_probe.get("returncode"),
                "stdout": (teammate_mode_probe.get("stdout") or "").strip(),
                "stderr": (teammate_mode_probe.get("stderr") or "").strip(),
            },
        },
        "agents_command_help": {
            "returncode": agents_json_help.get("returncode"),
            "mentions_json": "--json" in (agents_json_help.get("stdout") or ""),
            "sha256": sha256_bytes((agents_json_help.get("stdout") or "").encode("utf-8")),
        },
        "package": package_meta,
        "sdk_types": sdk_types,
        "docs": docs,
        "notes": [
            "No model calls were made by this capture script.",
            "Documentation is external and may change; URLs and hashes are recorded at capture time.",
            "The installed package contains no credentials; only file hashes and sizes are recorded.",
        ],
    }
    OUT.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {OUT} sha256={sha256_bytes(OUT.read_bytes())}")


if __name__ == "__main__":
    main()
