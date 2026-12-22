"""Drive a real interactive Claude Code session in tmux for native Agent Teams.

tmux is used only as an interactive PTY/display host for the official CLI TUI
(Agent Teams cannot spawn teammates in `claude -p` non-interactive mode).
Coordination within the session uses native Agent/TaskCreate/TaskList/
TaskUpdate/SendMessage tools; tmux send-keys/load-buffer only delivers the
initial or resume prompt and captures the screen.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from research.claude_native_compare.common import (
    collect_native_metrics,
    env_with_pythonpath,
    transcript_path,
)
from research.claude_native_compare.watchdog import (
    CAPS_MAIN,
    Watchdog,
    log_watchdog,
    native_usage,
)


def kill_claude_session(session_id: str) -> dict[str, Any]:
    """SIGKILL the Claude process(es) for a session and return pid info."""
    killed: list[int] = []
    try:
        out = subprocess.check_output(
            ["claude", "agents", "--json"], text=True, timeout=10, stderr=subprocess.DEVNULL
        )
        agents = json.loads(out)
    except Exception:  # noqa: BLE001
        agents = []
    for item in agents:
        if not isinstance(item, dict):
            continue
        if item.get("sessionId") == session_id:
            pid = item.get("pid")
            if isinstance(pid, int):
                try:
                    pgid = os.getpgid(pid)
                    if pgid != os.getpgrp():
                        os.killpg(pgid, signal.SIGKILL)
                    else:
                        os.kill(pid, signal.SIGKILL)
                    killed.append(pid)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
    return {"killed_pids": killed}

NATIVE_TOOLS = "Bash,Agent,TaskCreate,TaskGet,TaskList,TaskUpdate,SendMessage"
SPINNER_MARKERS = (
    "esc to interrupt",
    "Razzmatazzing",
    "Improvising",
    "Boogieing",
    "thinking with",
    "running 1 shell",
)


def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, **kwargs)


class NativeTeamSession:
    def __init__(
        self,
        *,
        tmux_name: str,
        work_dir: Path,
        run_dir: Path,
        session_id: str,
        tools: str = NATIVE_TOOLS,
    ) -> None:
        self.tmux_name = tmux_name
        self.work_dir = work_dir.resolve()
        self.run_dir = run_dir.resolve()
        self.session_id = session_id
        self.tools = tools
        self.settings = json.dumps(
            {
                "permissions": {"allow": ["Bash"]},
                "env": {"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"},
            },
            separators=(",", ":"),
        )

    def _claude_cmd(self, *, resume: bool = False, prompt: str | None = None) -> list[str]:
        cmd = ["claude"]
        if resume:
            cmd.extend(["--resume", self.session_id])
        else:
            cmd.extend(["--session-id", self.session_id])
        cmd.extend(
            [
                "--model",
                "sonnet",
                "--teammate-mode",
                "in-process",
                "--safe-mode",
                "--strict-mcp-config",
                "--tools",
                self.tools,
                "--settings",
                self.settings,
                "--permission-mode",
                "dontAsk",
            ]
        )
        if prompt:
            cmd.append(prompt)
        return cmd

    def launch(self, *, resume: bool = False) -> None:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        _run(["tmux", "kill-session", "-t", self.tmux_name])
        env = env_with_pythonpath()
        env["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"] = "1"
        env_pairs = " ".join(
            f"{k}={shlex.quote(env.get(k, ''))}"
            for k in (
                "PYTHONPATH",
                "PYTHONDONTWRITEBYTECODE",
                "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
                "HOME",
                "PATH",
            )
        )
        inner = (
            f"cd {shlex.quote(str(self.work_dir))} && env {env_pairs} "
            + " ".join(shlex.quote(part) for part in self._claude_cmd(resume=resume))
            + "; rc=$?; echo __CLAUDE_EXITED__:$rc; sleep 60"
        )
        proc = _run(
            [
                "tmux",
                "new-session",
                "-d",
                "-s",
                self.tmux_name,
                "-x",
                "240",
                "-y",
                "60",
                inner,
            ]
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tmux new-session failed: {proc.stderr}")
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            pane = self.capture()
            if "❯" in pane and ("don't ask" in pane or "permission" in pane.lower()):
                return
            if "__CLAUDE_EXITED__" in pane:
                raise RuntimeError(f"claude exited during launch: {pane[-1000:]}")
            time.sleep(1)
        raise RuntimeError("native Claude session did not become ready")

    def send_prompt(self, prompt: str) -> None:
        buf = f"mansio-{self.tmux_name}"
        proc = subprocess.run(
            ["tmux", "load-buffer", "-b", buf, "-"],
            input=prompt,
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tmux load-buffer failed: {proc.stderr}")
        proc = _run(["tmux", "paste-buffer", "-b", buf, "-t", self.tmux_name, "-d"])
        if proc.returncode != 0:
            raise RuntimeError(f"tmux paste-buffer failed: {proc.stderr}")
        time.sleep(0.5)
        _run(["tmux", "send-keys", "-t", self.tmux_name, "Enter"])

    def capture(self, *, history: bool = True) -> str:
        cmd = ["tmux", "capture-pane", "-pt", self.tmux_name]
        if history:
            cmd.extend(["-S", "-3000"])
        proc = _run(cmd)
        if proc.returncode != 0:
            return ""
        return proc.stdout

    def wait_turn_complete(
        self,
        *,
        timeout_s: float = 900.0,
        stable_s: float = 12.0,
        poll_s: float = 5.0,
        watchdog: Watchdog | None = None,
    ) -> dict[str, Any]:
        """Wait until transcript is stable and tmux pane is idle, or timeout."""
        started = time.monotonic()
        deadline = started + timeout_s
        transcript = transcript_path(self.work_dir, self.session_id)
        last_mtime: float | None = None
        last_change = started
        last_pane = ""
        reasons: list[str] = []
        budget_breaches: list[str] = []
        while time.monotonic() < deadline:
            if watchdog is not None:
                budget_breaches = watchdog.check()
                if budget_breaches:
                    kill_info = kill_claude_session(self.session_id)
                    _run(["tmux", "kill-session", "-t", self.tmux_name])
                    log_watchdog(
                        self.run_dir / "watchdog.jsonl",
                        {
                            "op": "watchdog_kill",
                            "reasons": ["budget_exceeded"],
                            "breaches": budget_breaches,
                            "kill": kill_info,
                        },
                    )
                    reasons.append("budget_exceeded")
                    break
            pane = self.capture(history=False)
            last_pane = pane
            if "__CLAUDE_EXITED__" in pane:
                reasons.append("claude_exited")
                break
            mtime = transcript.stat().st_mtime if transcript.is_file() else None
            if mtime != last_mtime:
                last_mtime = mtime
                last_change = time.monotonic()
            nonempty = [line for line in pane.splitlines() if line.strip()]
            status_region = "\n".join(nonempty[-12:])
            visible_busy = any(marker in status_region for marker in SPINNER_MARKERS)
            stable = time.monotonic() - last_change >= stable_s
            if transcript.is_file() and stable and not visible_busy:
                reasons.append("idle_stable")
                break
            time.sleep(poll_s)
        else:
            reasons.append("timeout")
        return {
            "wall_s": round(time.monotonic() - started, 3),
            "timeout": reasons == ["timeout"],
            "budget_exceeded": "budget_exceeded" in reasons,
            "budget_breaches": budget_breaches,
            "reasons": reasons,
            "pane_tail": last_pane[-2500:],
        }

    def snapshot_raw(self, *, label: str = "native_raw") -> dict[str, Any]:
        dest = self.run_dir / label
        dest.mkdir(parents=True, exist_ok=True)
        copied: list[str] = []
        base = transcript_path(self.work_dir, self.session_id)
        if base.is_file():
            target = dest / base.name
            shutil.copy2(base, target)
            copied.append(str(target))
        lead_dir = base.with_suffix("")
        if lead_dir.is_dir():
            shutil.copytree(lead_dir, dest / lead_dir.name, dirs_exist_ok=True)
            for path in dest.rglob("*"):
                if path.is_file():
                    copied.append(str(path))
        short = self.session_id[:8]
        for src_root, name in (
            (Path.home() / ".claude" / "teams" / f"session-{short}", "team"),
            (Path.home() / ".claude" / "tasks" / f"session-{short}", "tasks"),
        ):
            if src_root.is_dir():
                shutil.copytree(src_root, dest / name, dirs_exist_ok=True)
                for path in (dest / name).rglob("*"):
                    if path.is_file():
                        copied.append(str(path))
        pane_path = dest / "tmux_capture.txt"
        pane_path.write_text(self.capture(), encoding="utf-8")
        copied.append(str(pane_path))
        return {
            "dest": str(dest),
            "files": sorted(set(copied)),
            "session_short": short,
        }

    def kill(self) -> None:
        _run(["tmux", "kill-session", "-t", self.tmux_name])
        time.sleep(1)


def run_native_arm_once(
    *,
    run_dir: Path,
    work_dir: Path,
    session_id: str,
    prompt: str,
    tmux_name: str,
    timeout_s: float = 900.0,
    resume: bool = False,
    stable_s: float = 12.0,
    caps: dict[str, Any] | None = None,
    wait_for_signal_file: Path | None = None,
) -> dict[str, Any]:
    session = NativeTeamSession(
        tmux_name=tmux_name,
        work_dir=work_dir,
        run_dir=run_dir,
        session_id=session_id,
    )
    watchdog = Watchdog(
        caps=caps or CAPS_MAIN,
        usage_fn=lambda: native_usage(work_dir, session_id),
        log_path=run_dir / "watchdog.jsonl",
    )
    launched_at = time.time()
    session.launch(resume=resume)
    session.send_prompt(prompt)
    if wait_for_signal_file is not None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and not wait_for_signal_file.exists():
            time.sleep(0.5)
    wait_info = session.wait_turn_complete(
        timeout_s=timeout_s, stable_s=stable_s, watchdog=watchdog
    )
    metrics = collect_native_metrics(work_dir, session_id)
    raw = session.snapshot_raw()
    return {
        "session_id": session_id,
        "work_dir": str(work_dir),
        "run_dir": str(run_dir),
        "launched_at": launched_at,
        "wait": wait_info,
        "metrics": metrics,
        "raw": raw,
    }


def cleanup_session(tmux_name: str, session_id: str) -> None:
    _run(["tmux", "kill-session", "-t", tmux_name])
    _run(["claude", "stop", session_id[:8]])
    _run(["claude", "rm", session_id[:8]])
