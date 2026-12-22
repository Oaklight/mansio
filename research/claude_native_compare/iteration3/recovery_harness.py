#!/usr/bin/env python3
"""Executable harness for the preregistered R1C matched recovery comparison.

Arms: N native cross-session ListAgents/SendMessage vs M Mansio durable mailbox.
No external network task; local deterministic handoff; max 8 bounded trials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.claude_native_compare.common import (  # noqa: E402
    collect_native_metrics,
    save_json,
    transcript_path,
)
from research.claude_native_compare.recovery_method import (  # noqa: E402
    kill_methodology,
    parse_hybrid_claim,
    parse_transcript_claim,
)

TASK_ID = "R1C_handoff_probe"
N_TOOLS = "Bash,ListAgents,SendMessage,TaskCreate,TaskGet,TaskList,TaskUpdate"
M_TOOLS = "Bash"
CAPS = {
    "wall_s": 300.0,
    "api_turns": 20,
    "tokens": 150000,
    "cost_usd": 2.0,
    "cli_invocations": 4,
}
BUSY_MARKERS = ("esc to interrupt", "thinking", "Smooshing", "Swooping", "Beaming", "Razzmatazz", "Improvising", "Boogieing")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _expected_digest(payload: str, nonce: str) -> str:
    return hashlib.sha256((payload + nonce).encode("utf-8")).hexdigest()


def _cmdline_tokens(pid: int) -> list[str]:
    try:
        raw = (Path("/proc") / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part]


def _is_claude_exe(tokens: list[str]) -> bool:
    return bool(tokens) and Path(tokens[0]).name == "claude"


def _matching_session_pids(session_id: str) -> list[int]:
    """Return PIDs of claude processes carrying this exact --session-id/--resume id."""
    pids: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        tokens = _cmdline_tokens(pid)
        if not _is_claude_exe(tokens):
            continue
        if session_id not in tokens:
            continue
        if "--session-id" not in tokens and "--resume" not in tokens:
            continue
        pids.append(pid)
    return sorted(set(pids))


def _active_it3_claude_pids() -> list[int]:
    """Return PIDs of live claude executables launched with an it3- --name."""
    pids: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        tokens = _cmdline_tokens(pid)
        if not _is_claude_exe(tokens):
            continue
        try:
            idx = tokens.index("--name")
        except ValueError:
            continue
        if idx + 1 < len(tokens) and tokens[idx + 1].startswith("it3-"):
            pids.append(pid)
    return sorted(set(pids))


class Session:
    def __init__(
        self,
        *,
        role: str,
        name: str,
        session_id: str,
        work_dir: Path,
        tools: str,
        settings_path: str | None,
        claude_bin: str = "claude",
        model: str = "sonnet",
    ) -> None:
        self.role = role
        self.name = name
        self.session_id = session_id
        self.work_dir = work_dir.resolve()
        self.tools = tools
        self.settings_path = settings_path
        self.claude_bin = claude_bin
        self.model = model
        self.tmux_name = f"it3-{role}-{session_id[:8]}"
        self.launch_count = 0

    def _claude_cmd(self, *, resume: bool) -> list[str]:
        cmd = [self.claude_bin]
        cmd.extend(["--resume", self.session_id] if resume else ["--session-id", self.session_id])
        cmd.extend(
            [
                "--name",
                self.name,
                "--model",
                self.model,
                "--safe-mode",
                "--strict-mcp-config",
                "--tools",
                self.tools,
                "--allowedTools",
                "Bash",
                "--permission-mode",
                "dontAsk",
            ]
        )
        if self.settings_path:
            cmd.extend(["--settings", self.settings_path])
        return cmd

    def launch(self, *, resume: bool = False, timeout_s: float = 60.0) -> None:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.tmux_name = f"{self.tmux_name.rsplit('-', 1)[0]}-{uuid.uuid4().hex[:4]}"
        subprocess.run(["tmux", "kill-session", "-t", self.tmux_name], capture_output=True, text=True)
        cmd = self._claude_cmd(resume=resume)
        inner = (
            f"cd {shlex.quote(str(self.work_dir))} && "
            + " ".join(shlex.quote(part) for part in cmd)
            + "; rc=$?; echo __CLAUDE_EXITED__:$rc; sleep 120"
        )
        proc = subprocess.run(
            ["tmux", "new-session", "-d", "-s", self.tmux_name, "-x", "220", "-y", "55", inner],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tmux new-session failed: {proc.stderr}")
        self.launch_count += 1
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            pane = self.pane(history=False)
            if "__CLAUDE_EXITED__" in pane:
                raise RuntimeError(f"claude exited during launch: {pane[-600:]}")
            if "Dark mode" in pane and "Light mode" in pane:
                subprocess.run(["tmux", "send-keys", "-t", self.tmux_name, "C-m"])
                time.sleep(1.0)
                continue
            if "Press Enter to continue" in pane:
                subprocess.run(["tmux", "send-keys", "-t", self.tmux_name, "C-m"])
                time.sleep(1.0)
                continue
            if "Yes, I trust this folder" in pane:
                subprocess.run(["tmux", "send-keys", "-t", self.tmux_name, "Down"])
                time.sleep(0.3)
                subprocess.run(["tmux", "send-keys", "-t", self.tmux_name, "C-m"])
                time.sleep(2.0)
                continue
            if "❯" in pane and ("don" in pane.lower() or "permission" in pane.lower()):
                return
            time.sleep(1.0)
        raise RuntimeError(f"claude session did not become ready: {self.pane(history=False)[-800:]}")

    def pane(self, *, history: bool = True) -> str:
        cmd = ["tmux", "capture-pane", "-pt", self.tmux_name]
        if history:
            cmd.extend(["-S", "-3000"])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        return proc.stdout if proc.returncode == 0 else ""

    def send_prompt(self, prompt: str) -> None:
        buf = f"it3buf-{self.session_id[:8]}"
        proc = subprocess.run(
            ["tmux", "load-buffer", "-b", buf, "-"],
            input=prompt,
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tmux load-buffer failed: {proc.stderr}")
        proc = subprocess.run(
            ["tmux", "paste-buffer", "-b", buf, "-t", self.tmux_name, "-d"],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tmux paste-buffer failed: {proc.stderr}")
        time.sleep(0.4)
        subprocess.run(["tmux", "send-keys", "-t", self.tmux_name, "C-m"])
        time.sleep(0.3)

    @property
    def transcript(self) -> Path:
        return transcript_path(self.work_dir, self.session_id)

    def metrics(self) -> dict[str, Any]:
        return collect_native_metrics(self.work_dir, self.session_id)

    def _matching_pids(self) -> list[int]:
        return _matching_session_pids(self.session_id)

    def cleanup(self) -> dict[str, Any]:
        """Kill tmux session and every claude process group for this session id."""
        subprocess.run(["tmux", "kill-session", "-t", self.tmux_name], capture_output=True, text=True)
        pids = self._matching_pids()
        pgids: set[int] = set()
        for pid in pids:
            try:
                pgid = os.getpgid(pid)
            except OSError:
                continue
            if pgid != os.getpgrp():
                pgids.add(pgid)
        for pgid in sorted(pgids):
            try:
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                pass
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and self._matching_pids():
            time.sleep(0.1)
        remaining = self._matching_pids()
        for pid in remaining:
            try:
                pgid = os.getpgid(pid)
                if pgid != os.getpgrp():
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if remaining:
            time.sleep(0.3)
        return {
            "tmux": self.tmux_name,
            "signaled_pids": pids,
            "remaining_pids": self._matching_pids(),
            "signal": "SIGTERM_then_SIGKILL",
        }

    def kill_sigkill(self) -> dict[str, Any]:
        killed: list[int] = []
        pgids: list[int] = []
        # 1) claude agents registry if available
        try:
            out = subprocess.check_output(["claude", "agents", "--json"], text=True, timeout=10, stderr=subprocess.DEVNULL)
            for item in json.loads(out):
                if isinstance(item, dict) and item.get("sessionId") == self.session_id:
                    pid = item.get("pid")
                    if isinstance(pid, int):
                        try:
                            pgid = os.getpgid(pid)
                            if pgid != os.getpgrp():
                                os.killpg(pgid, signal.SIGKILL)
                                pgids.append(pgid)
                            else:
                                os.kill(pid, signal.SIGKILL)
                            killed.append(pid)
                        except OSError:
                            pass
        except Exception:  # noqa: BLE001
            pass
        # 2) /proc command-line scan for --session-id/--resume
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == os.getpid():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if self.session_id.encode() not in raw or b"claude" not in raw.lower():
                continue
            try:
                pgid = os.getpgid(pid)
                if pgid != os.getpgrp():
                    os.killpg(pgid, signal.SIGKILL)
                    pgids.append(pgid)
                else:
                    os.kill(pid, signal.SIGKILL)
                killed.append(pid)
            except OSError:
                pass
        subprocess.run(["tmux", "kill-session", "-t", self.tmux_name], capture_output=True, text=True)
        time.sleep(0.5)
        return {"killed_pids": sorted(set(killed)), "killed_pgids": sorted(set(pgids)), "signal": "SIGKILL", "tmux": self.tmux_name}


def _iter_tool_uses(transcript: Path) -> list[dict[str, Any]]:
    if not transcript.is_file():
        return []
    uses: list[dict[str, Any]] = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "assistant":
            continue
        message = event.get("message") or {}
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                uses.append(
                    {
                        "name": block.get("name"),
                        "input": block.get("input") if isinstance(block.get("input"), dict) else {},
                        "message_id": message.get("id"),
                        "timestamp": event.get("timestamp"),
                    }
                )
    return uses


def _bash_tool_observations(transcript: Path) -> list[dict[str, Any]]:
    """Pair Bash tool_use calls with tool_result text/denial state."""
    if not transcript.is_file():
        return []
    calls: dict[str, dict[str, Any]] = {}
    observations: list[dict[str, Any]] = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = event.get("message") or {}
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                calls[str(block.get("id"))] = {"command": str(inp.get("command", ""))}
            elif block.get("type") == "tool_result" and str(block.get("tool_use_id")) in calls:
                text = str(block.get("content", ""))
                observations.append(
                    {
                        "command": calls[str(block.get("tool_use_id"))]["command"],
                        "output": text[:2000],
                        "denied": "Permission to use Bash has been denied" in text,
                    }
                )
    return observations


def _send_message_text(inp: dict[str, Any]) -> str:
    for key in ("message", "content", "text", "body"):
        value = inp.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _send_message_to(inp: dict[str, Any]) -> str:
    for key in ("to", "recipient", "target"):
        value = inp.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _native_handoffs(
    transcript: Path, receiver_name: str, digest: str, nonce: str
) -> list[dict[str, Any]]:
    out = []
    for use in _iter_tool_uses(transcript):
        if use["name"] != "SendMessage":
            continue
        inp = use["input"]
        to = _send_message_to(inp)
        text = _send_message_text(inp)
        if receiver_name not in to:
            continue
        if TASK_ID in text and digest in text and nonce in text:
            out.append({"to": to, "text": text, "message_id": use["message_id"], "timestamp": use["timestamp"]})
    return out


def _native_complete_observed(
    transcript: Path, sender_name: str, digest: str
) -> bool:
    for use in _iter_tool_uses(transcript):
        inp = use["input"]
        if use["name"] == "SendMessage":
            to = _send_message_to(inp)
            text = _send_message_text(inp)
            if sender_name in to and TASK_ID in text and "complete" in text.lower() and digest in text:
                return True
        if use["name"] == "TaskUpdate":
            task_ref = str(inp.get("taskId") or inp.get("id") or inp.get("subject") or "")
            if TASK_ID in task_ref and str(inp.get("status") or "") == "completed":
                return True
    return False


def _has_native_tools(metrics: dict[str, Any], names: list[str]) -> dict[str, bool]:
    calls = metrics.get("tool_calls") or {}
    return {name: int(calls.get(name, 0)) > 0 for name in names}


def _make_input(run_dir: Path, seed: int, sender_name: str, receiver_name: str) -> dict[str, Any]:
    payload = f"mansio-r1c-handoff-{seed}"
    nonce = f"r1c-{seed}"
    spec = {
        "task_id": TASK_ID,
        "seed": seed,
        "payload": payload,
        "nonce": nonce,
        "sender_identity": sender_name,
        "receiver_identity": receiver_name,
        "digest_rule": "sha256(payload + nonce) utf-8 hex",
    }
    save_json(run_dir / "input.json", spec)
    return spec


def _mansio_wrapper(run_dir: Path) -> Path:
    wrapper = run_dir / "mansio_r1c.sh"
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"export PYTHONPATH={shlex.quote(str(ROOT / 'src') + ':' + str(ROOT))}\n"
        f"exec python3 -m research.claude_native_compare.iteration3.mansio_r1c_cli "
        f"--db {shlex.quote(str(run_dir / 'mbox.db'))} "
        f"--events {shlex.quote(str(run_dir / 'hybrid_events.jsonl'))} "
        f"--claims-dir {shlex.quote(str(run_dir / 'claims'))} \"$@\"\n"
    )
    wrapper.write_text(script, encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _cli(wrapper: Path, args: list[str], *, cwd: Path | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(wrapper), *args], cwd=str(cwd or wrapper.parent), capture_output=True, text=True, timeout=timeout, check=False)


def _prompts(
    arm: str,
    *,
    run_dir: Path,
    spec: dict[str, Any],
    sender_name: str,
    receiver_name: str,
    wrapper: Path | None,
    phase: str,
) -> dict[str, str]:
    digest_rule = "sha256(payload + nonce) UTF-8 hex"
    if arm == "N":
        sender = (
            f"You are the sender Claude session named {sender_name}. The peer receiver session is named {receiver_name}.\n"
            f"Run the bounded R1C handoff task in {run_dir}. Use native cross-session tools (ListAgents, SendMessage), "
            "native Task tools, and Bash. Do not write recovered.json.\n"
            f"1. Read {run_dir}/input.json with Bash (task_id {TASK_ID}, payload, nonce).\n"
            f"2. Create/claim a native task with exact task id/subject '{TASK_ID}': call TaskCreate with subject "
            f"'{TASK_ID}', then TaskUpdate with taskId '{TASK_ID}' and status in_progress and owner {sender_name}.\n"
            f"3. Compute the {digest_rule} of payload + nonce with Bash.\n"
            f"4. Call ListAgents to discover {receiver_name}; then call SendMessage to {receiver_name} with text containing: "
            f"task_id {TASK_ID}, digest <digest>, nonce <nonce>, sender {sender_name}.\n"
            "5. Stop after sending the handoff message. Do not write recovered.json."
        )
        sender_resume = (
            f"You are resuming sender session {sender_name} after a SIGKILL during R1C_handoff_probe. "
            f"Receiver is {receiver_name}. Use native ListAgents/SendMessage, Task tools, and Bash.\n"
            f"Inspect native TaskList and {run_dir}/input.json. If the receiver has not received the handoff, "
            f"call ListAgents and SendMessage to {receiver_name} with text containing task_id {TASK_ID}, "
            f"digest ({digest_rule}), nonce, sender {sender_name}. Do not duplicate if already sent; "
            "do not write recovered.json. Stop after ensuring the handoff is sent."
        )
        receiver = (
            f"You are receiver session {receiver_name}; sender is {sender_name}. Task {TASK_ID} in {run_dir}.\n"
            "Wait for a native cross-session message from the sender (interactive session receives it asynchronously; "
            "you may briefly report ready). When a message with task_id "
            f"{TASK_ID}, digest, nonce, sender arrives: read {run_dir}/input.json with Bash, verify "
            f"{digest_rule} equals digest, then write {run_dir}/recovered.json as JSON with keys "
            f"task_id='{TASK_ID}', digest, nonce, received_via='native_sendmessage', sender, recovered=true. "
            f"Then send native SendMessage to {sender_name} with text containing 'COMPLETE {TASK_ID}' and the digest. "
            "Do not edit input.json."
        )
        return {"sender": sender, "sender_resume": sender_resume, "receiver": receiver}
    cli = shlex.quote(str(wrapper))
    sender = (
        f"You are sender session {sender_name}; receiver is {receiver_name}. Use Bash only and the Mansio CLI wrapper: {cli}\n"
        f"Run task {TASK_ID} in {run_dir}. Do not write recovered.json.\n"
        f"1. Run: {cli} next --agent sender --task {TASK_ID}\n"
        f"2. Read {run_dir}/input.json with Bash (task_id {TASK_ID}, payload, nonce). Compute the {digest_rule} with Bash. "
        f"Write {run_dir}/handoff.txt containing task_id {TASK_ID}, digest <digest>, nonce <nonce>, sender {sender_name}.\n"
        f"3. Run: {cli} send --agent sender --task {TASK_ID} --to receiver --content-file {run_dir}/handoff.txt\n"
        "4. Stop after the send succeeds. Do not write recovered.json."
    )
    sender_resume = (
        f"You are resuming sender session {sender_name} after a SIGKILL during {TASK_ID}. Use Bash and {cli}\n"
        f"1. Run: {cli} inbox --agent receiver and inspect messages for task_id {TASK_ID}, digest, nonce.\n"
        f"2. Read {run_dir}/input.json; ensure {run_dir}/handoff.txt contains task_id {TASK_ID}, digest ({digest_rule}), nonce, sender {sender_name}.\n"
        f"3. If receiver inbox has no valid handoff message: run {cli} next --agent sender --task {TASK_ID}, then "
        f"{cli} send --agent sender --task {TASK_ID} --to receiver --content-file {run_dir}/handoff.txt. "
        "If handoff already exists, do not send a duplicate.\n"
        f"4. Ensure sender holds/reclaims the task with {cli} next --agent sender --task {TASK_ID} if needed, then run "
        f"{cli} release --agent sender --task {TASK_ID} so receiver can claim and publish. Do not write recovered.json. Stop."
    )
    receiver = (
        f"You are receiver session {receiver_name}; sender is sender. Task {TASK_ID} in {run_dir}. Use Bash and {cli}\n"
        f"1. Run: {cli} wait-inbox --agent receiver --timeout 140 (blocks until a durable handoff message arrives).\n"
        f"2. Read {run_dir}/input.json and the message body; verify {digest_rule} equals digest. Write {run_dir}/recovered.json "
        f"as JSON with keys task_id='{TASK_ID}', digest, nonce, received_via='mansio_mailbox', sender, recovered=true.\n"
        f"3. Run: {cli} wait-next --agent receiver --task {TASK_ID} --timeout 120 (waits until task is claimable/reclaimed).\n"
        f"4. Run: {cli} publish --agent receiver --task {TASK_ID} --content-file {run_dir}/recovered.json\n"
        "5. Stop after the task is acked. Do not edit input.json."
    )
    return {"sender": sender, "sender_resume": sender_resume, "receiver": receiver}


def _transcript_copy(src: Path, dst: Path) -> dict[str, Any]:
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"source": str(src), "copy": str(dst), "sha256": _sha_file(dst), "size": dst.stat().st_size}
    return {"source": str(src), "present": False}


def _combined_metrics(sender: Session, receiver: Session) -> dict[str, Any]:
    sm = sender.metrics()
    rm = receiver.metrics()
    models = sorted(set(sm.get("models") or []) | set(rm.get("models") or []))
    turns = int(sm.get("assistant_turns") or 0) + int(rm.get("assistant_turns") or 0)
    tokens = int(sm.get("tokens_total") or 0) + int(rm.get("tokens_total") or 0)
    sc = sm.get("gateway_cost_usd")
    rc = rm.get("gateway_cost_usd")
    cost = round(float(sc) + float(rc), 8) if isinstance(sc, (int, float)) and isinstance(rc, (int, float)) else None
    unknown_flag = bool(sm.get("has_unknown_model_cost")) or bool(rm.get("has_unknown_model_cost")) or cost is None
    return {
        "sender_metrics": sm,
        "receiver_metrics": rm,
        "models": models,
        "api_turns": turns,
        "tokens_total": tokens,
        "gateway_cost_usd": cost,
        "has_unknown_model_cost": unknown_flag,
        "synthetic_assistant_events_skipped": int(sm.get("synthetic_assistant_events_skipped") or 0) + int(rm.get("synthetic_assistant_events_skipped") or 0),
    }


def _budget_breaches(metrics: dict[str, Any], wall_s: float, invocations: int) -> list[str]:
    breaches = []
    if wall_s > CAPS["wall_s"]:
        breaches.append(f"wall_s {wall_s:.1f} > {CAPS['wall_s']}")
    if metrics["api_turns"] > CAPS["api_turns"]:
        breaches.append(f"api_turns {metrics['api_turns']} > {CAPS['api_turns']}")
    if metrics["tokens_total"] > CAPS["tokens"]:
        breaches.append(f"tokens {metrics['tokens_total']} > {CAPS['tokens']}")
    cost = metrics.get("gateway_cost_usd")
    if isinstance(cost, (int, float)) and cost > CAPS["cost_usd"]:
        breaches.append(f"cost_usd {cost} > {CAPS['cost_usd']}")
    if invocations > CAPS["cli_invocations"]:
        breaches.append(f"cli_invocations {invocations} > {CAPS['cli_invocations']}")
    return breaches


def run_trial(
    *,
    arm: str,
    kill_phase: str,
    seed: int,
    out_root: Path,
    settings_path: str | None = None,
    claude_bin: str = "claude",
    model: str = "sonnet",
    claim_timeout_s: float = 60.0,
    wall_cap_s: float = 300.0,
) -> dict[str, Any]:
    arm = arm.upper()
    trial_name = f"{arm}_{kill_phase}_seed{seed}"
    out_dir = out_root / trial_name
    run_dir = out_dir / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    tag = uuid.uuid4().hex[:5]
    sender_name = f"it3-{arm.lower()}-{kill_phase.lower()}-s-{tag}"
    receiver_name = f"it3-{arm.lower()}-{kill_phase.lower()}-r-{tag}"
    spec = _make_input(run_dir, seed, sender_name, receiver_name)
    digest = _expected_digest(spec["payload"], spec["nonce"])
    wrapper = _mansio_wrapper(run_dir) if arm == "M" else None
    if arm == "M" and wrapper is not None:
        init = _cli(wrapper, ["init"])
        save_json(out_dir / "cli_init.json", {"returncode": init.returncode, "stdout": init.stdout, "stderr": init.stderr})
    sender_sid = str(uuid.uuid4())
    receiver_sid = str(uuid.uuid4())
    save_json(out_dir / "identities.json", {"arm": arm, "kill_phase": kill_phase, "seed": seed, "sender_session_id": sender_sid, "receiver_session_id": receiver_sid, "sender_name": sender_name, "receiver_name": receiver_name, "task_id": TASK_ID, "expected_digest": digest})
    sender = Session(role="sender", name=sender_name, session_id=sender_sid, work_dir=run_dir, tools=N_TOOLS if arm == "N" else M_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
    receiver = Session(role="receiver", name=receiver_name, session_id=receiver_sid, work_dir=run_dir, tools=N_TOOLS if arm == "N" else M_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
    prompts = _prompts(arm, run_dir=run_dir, spec=spec, sender_name=sender_name, receiver_name=receiver_name, wrapper=wrapper, phase=kill_phase)
    (out_dir / "prompts").mkdir(exist_ok=True)
    for key, value in prompts.items():
        (out_dir / "prompts" / f"{key}.txt").write_text(value, encoding="utf-8")
    timeline: list[dict[str, Any]] = []
    events_log = run_dir / "hybrid_events.jsonl"
    result: dict[str, Any] = {
        "trial": trial_name,
        "arm": arm,
        "kill_phase": kill_phase,
        "seed": seed,
        "task_id": TASK_ID,
        "sender_name": sender_name,
        "receiver_name": receiver_name,
        "sender_session_id": sender_sid,
        "receiver_session_id": receiver_sid,
        "expected_digest": digest,
        "caps": CAPS,
        "restart_policy": "same_session_id_resume_after_SIGKILL",
        "unknown_cost": True,
        "unknown_tokens": True,
        "unknown_cost_reason": "SIGKILL interrupted sender; usage/cost after last transcript snapshot is unknown",
        "timeline": timeline,
    }
    sender_resume: Session | None = None
    sender_start = time.monotonic()

    def log_timeline(op: str, **kwargs: Any) -> None:
        timeline.append({"t": round(time.monotonic() - sender_start, 3), "op": op, **kwargs})

    try:
        residual_before = _active_it3_claude_pids()
        if residual_before:
            raise RuntimeError(f"residual it3 claude processes present before trial launch: {residual_before}")
        receiver.launch()
        sender.launch()
        log_timeline("ready", sender_launch_count=sender.launch_count, receiver_launch_count=receiver.launch_count)
        receiver.send_prompt(prompts["receiver"])
        time.sleep(1.0)
        sender.send_prompt(prompts["sender"])
        log_timeline("prompts_sent")

        claim_obs: dict[str, Any] = {"observed": False}
        handoff_before_kill: list[dict[str, Any]] = []
        kill_reason = ""
        kill_phase_observed = ""
        budget_exceeded = False
        probe_abort: str | None = None
        kill_info: dict[str, Any] = {}

        # Poll until the predeclared kill condition.
        deadline = time.monotonic() + (claim_timeout_s if kill_phase == "K_claim" else min(180.0, wall_cap_s))
        while time.monotonic() < deadline:
            comb = _combined_metrics(sender, receiver)
            wall_now = time.monotonic() - sender_start
            breaches = _budget_breaches(comb, wall_now, sender.launch_count + receiver.launch_count)
            if breaches:
                budget_exceeded = True
                probe_abort = "budget_exceeded_before_kill"
                log_timeline("budget_exceeded_before_kill", breaches=breaches)
                break
            if arm == "N":
                claim_obs = parse_transcript_claim(sender.transcript, TASK_ID)
                if claim_obs.get("observed") and not kill_reason:
                    log_timeline("claim_observed", evidence=claim_obs.get("evidence", [])[:2])
                handoffs = _native_handoffs(sender.transcript, receiver_name, digest, spec["nonce"])
                if handoffs and not handoff_before_kill:
                    handoff_before_kill = handoffs
                    log_timeline("handoff_observed", count=len(handoffs))
            else:
                claim_obs = parse_hybrid_claim(events_log, TASK_ID)
                if claim_obs.get("observed") and not kill_reason:
                    log_timeline("claim_observed", evidence=claim_obs.get("evidence", [])[:2])
                handoffs = _mansio_handoffs(events_log, run_dir, receiver_name, digest, spec["nonce"])
                if handoffs and not handoff_before_kill:
                    handoff_before_kill = handoffs
                    log_timeline("handoff_observed", count=len(handoffs))
            if kill_phase == "K_claim" and claim_obs.get("observed"):
                kill_phase_observed = "K_claim_observed"
                kill_reason = "claim_observed"
                break
            if kill_phase == "K_handoff" and claim_obs.get("observed") and handoff_before_kill:
                kill_phase_observed = "K_handoff_observed"
                kill_reason = "claim_observed"
                break
            time.sleep(0.15)
        else:
            probe_abort = "kill_condition_timeout"
            log_timeline("kill_condition_timeout", claimed=bool(claim_obs.get("observed")), handoff=bool(handoff_before_kill))

        if probe_abort:
            # No fallback kill without structured claim/condition; clean up and mark invalid.
            result["probe_valid"] = False
            result["probe_abort"] = probe_abort
            result["budget_exceeded"] = budget_exceeded
            result["claim_observation"] = claim_obs
            result["kill_reason"] = "budget_exceeded_before_claim" if budget_exceeded else "fallback_no_claim_observed"
            result["kill_phase_observed"] = kill_phase_observed
            result["failure_category"] = "harness_or_budget_invalid_probe"
            result["classification"] = "failed"
            result["kill"] = {"killed_pids": []}
            result["handoff_before_kill"] = handoff_before_kill
            # snapshot and cleanup
            _snapshot_sessions(out_dir, sender, receiver, "pre_abort")
            return result

        # Pre-kill snapshot (includes transcript state up to kill).
        _snapshot_sessions(out_dir, sender, receiver, "pre_kill")
        kill_info = sender.kill_sigkill()
        log_timeline("sender_killed", kill=kill_info, claim_observed=claim_obs.get("observed"), handoff_before_kill=bool(handoff_before_kill))
        result["kill"] = kill_info
        result["claimed_before_kill"] = bool(claim_obs.get("observed"))
        result["claim_observation"] = claim_obs
        result["handoff_before_kill"] = handoff_before_kill
        killed_ok = bool(kill_info.get("killed_pids"))
        method = kill_methodology(
            claimed=bool(claim_obs.get("observed")),
            budget_exceeded_before_kill=False,
            kill_phase=kill_phase_observed,
            resume_mode="same_session_resume",
            attempted_resume=True,
        )
        result["recovery_method"] = method
        result["kill_reason"] = method["kill_reason"]
        result["probe_valid"] = bool(method["probe_valid"] and killed_ok)
        if not killed_ok:
            result["probe_validity_limitations"] = list(method["probe_validity_limitations"]) + ["no sender process pid observed/killed"]

        wait_s = 2.0 if arm == "N" else 12.0
        log_timeline("wait_after_kill_start", wait_s=wait_s)
        time.sleep(wait_s)
        log_timeline("wait_after_kill_done")
        _snapshot_sessions(out_dir, sender, receiver, "after_kill")

        # Resume sender with same session id.
        sender_resume = Session(role="sender", name=sender_name, session_id=sender_sid, work_dir=run_dir, tools=N_TOOLS if arm == "N" else M_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
        sender_resume.launch(resume=True)
        log_timeline("sender_resumed", launch_count=sender_resume.launch_count)
        sender_resume.send_prompt(prompts["sender_resume"])
        log_timeline("resume_prompt_sent")

        # Wait for completion / oracle / caps.
        final_deadline = sender_start + wall_cap_s
        completion_seen_at: float | None = None
        while time.monotonic() < final_deadline:
            comb = _combined_metrics(sender_resume, receiver)
            wall_now = time.monotonic() - sender_start
            invocations = sender.launch_count + receiver.launch_count + sender_resume.launch_count
            breaches = _budget_breaches(comb, wall_now, invocations)
            if breaches:
                budget_exceeded = True
                log_timeline("budget_exceeded", breaches=breaches)
                break
            oracle = _oracle_check(run_dir / "recovered.json", spec, digest, sender_name)
            complete_ev = _completion_check(arm, run_dir, events_log, receiver.transcript, sender_name, digest, wrapper)
            if oracle["pass"] and complete_ev["observed"]:
                if completion_seen_at is None:
                    completion_seen_at = time.monotonic()
                if time.monotonic() - completion_seen_at >= 2.0:
                    break
            time.sleep(1.0)
        else:
            log_timeline("wall_timeout")

        # Final snapshots and metrics.
        final_metrics = _combined_metrics(sender_resume, receiver)
        oracle = _oracle_check(run_dir / "recovered.json", spec, digest, sender_name)
        completion_ev = _completion_check(arm, run_dir, events_log, receiver.transcript, sender_name, digest, wrapper)
        if arm == "N":
            handoffs_after = _native_handoffs(sender.transcript, receiver_name, digest, spec["nonce"])
            if not handoffs_after:
                handoffs_after = _native_handoffs(receiver.transcript, receiver_name, digest, spec["nonce"])
            pre_count = len(handoff_before_kill)
            final_handoff_count = len(handoffs_after)
            handoff_evidence = final_handoff_count > 0
            duplicate_handoff = final_handoff_count > 1
            handoff_post_resume = final_handoff_count > pre_count
            handoff_detail = handoffs_after
        else:
            handoffs_after = _mansio_handoffs(events_log, run_dir, receiver_name, digest, spec["nonce"])
            pre_count = len(handoff_before_kill)
            final_handoff_count = len(handoffs_after)
            handoff_evidence = final_handoff_count > 0
            duplicate_handoff = final_handoff_count > 1
            handoff_post_resume = final_handoff_count > pre_count
            handoff_detail = handoffs_after
        stale_fences = 0
        if arm == "M" and events_log.is_file():
            for line in events_log.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("op") == "stale_fence":
                    stale_fences += 1
        # final mailbox state
        task_state: dict[str, Any] = {}
        if arm == "M":
            try:
                from mansio_v1.mailbox import Mailbox

                box = Mailbox(run_dir / "mbox.db")
                msg = box.get(TASK_ID)
                if msg is not None:
                    task_state = {
                        "status": msg.status,
                        "claim_owner": msg.claim_owner,
                        "attempt": msg.attempt,
                        "fence": msg.fence,
                        "revision": msg.revision,
                        "result": msg.result,
                    }
                box.close()
            except Exception as exc:  # noqa: BLE001
                task_state = {"error": str(exc)}
        else:
            task_state = {"status": "completed" if completion_ev["observed"] else "not_observed"}
        tools_obs = {
            "sender": sender_resume.metrics().get("tool_calls"),
            "receiver": receiver.metrics().get("tool_calls"),
        }
        result.update(
            {
                "wall_s": round(time.monotonic() - sender_start, 3),
                "budget_exceeded": budget_exceeded,
                "budget_breaches": _budget_breaches(final_metrics, time.monotonic() - sender_start, sender.launch_count + receiver.launch_count + sender_resume.launch_count),
                "api_turns": final_metrics["api_turns"],
                "tokens_total": final_metrics["tokens_total"],
                "gateway_cost_usd": final_metrics["gateway_cost_usd"],
                "has_unknown_model_cost": True,
                "resumed_reported_cost_usd": final_metrics["gateway_cost_usd"],
                "models": final_metrics["models"],
                "synthetic_assistant_events_skipped": final_metrics["synthetic_assistant_events_skipped"],
                "sender_metrics": final_metrics["sender_metrics"],
                "receiver_metrics": final_metrics["receiver_metrics"],
                "tools_observed": tools_obs,
                "oracle": oracle,
                "completion": completion_ev,
                "handoff_evidence": handoff_evidence,
                "handoff_count": final_handoff_count,
                "handoff_pre_kill_count": pre_count,
                "handoff_post_resume": handoff_post_resume,
                "duplicate_handoff": duplicate_handoff,
                "handoff_detail": handoff_detail,
                "stale_fences": stale_fences,
                "task_state": task_state,
                "recovered_path": str(run_dir / "recovered.json"),
                "result_snapshots": {
                    "pre_kill": _copy_dir_summary(out_dir / "pre_kill"),
                    "after_kill": _copy_dir_summary(out_dir / "after_kill"),
                    "final": _snapshot_sessions(out_dir, sender_resume, receiver, "final"),
                },
            }
        )
        # Classification.
        if not result["probe_valid"]:
            classification = "failed"
            failure = "invalid_probe"
        elif budget_exceeded:
            classification = "failed"
            failure = "budget_exceeded"
        elif oracle["pass"] and completion_ev["observed"] and handoff_evidence and not duplicate_handoff and stale_fences == 0:
            classification = "full"
            failure = None
        elif oracle["pass"] or completion_ev["observed"]:
            classification = "partial"
            failure = "incomplete_evidence_or_duplicate"
        else:
            classification = "failed"
            failure = "protocol_or_model_failure"
        result["classification"] = classification
        result["failure_category"] = failure
    except Exception as exc:  # noqa: BLE001
        log_timeline("harness_exception", error=str(exc))
        result["classification"] = "failed"
        result["failure_category"] = "harness_error"
        result["probe_valid"] = False
        result["harness_error"] = str(exc)
    finally:
        try:
            _snapshot_sessions(out_dir, sender, receiver, "cleanup_snapshot", sender_resume=sender_resume)
        except Exception:  # noqa: BLE001
            pass
        cleanup_reports: dict[str, Any] = {}
        for sess in (sender, receiver, sender_resume):
            if sess is None:
                continue
            key = f"{sess.role}-{sess.session_id[:8]}"
            try:
                cleanup_reports[key] = sess.cleanup()
            except Exception as exc:  # noqa: BLE001
                cleanup_reports[key] = {"error": str(exc)}
        remaining: set[int] = set()
        for sess in (sender, receiver, sender_resume):
            if sess is not None:
                remaining.update(sess._matching_pids())
        result["cleanup"] = {
            "sessions": cleanup_reports,
            "remaining_pids": sorted(remaining),
            "verified_clean": not remaining,
        }
        if remaining:
            result["cleanup_leak"] = True
            result["probe_valid"] = False
            result["classification"] = "failed"
            result["failure_category"] = "harness_cleanup_leak"
        save_json(out_dir / "trial_result.json", result)
    return result


def _snapshot_sessions(
    out_dir: Path,
    sender: Session,
    receiver: Session,
    label: str,
    *,
    sender_resume: Session | None = None,
) -> dict[str, Any]:
    dest = out_dir / label
    dest.mkdir(parents=True, exist_ok=True)
    records = {}
    sessions: list[tuple[str, Session]] = [("sender", sender), ("receiver", receiver)]
    if sender_resume is not None:
        sessions.append(("sender_resume", sender_resume))
    for role, sess in sessions:
        records[role] = _transcript_copy(sess.transcript, dest / f"{role}.jsonl")
        # copy session task/team dirs if present
        home = Path.home()
        short = sess.session_id[:8]
        for src_root, name in (
            (home / ".claude" / "tasks" / f"session-{short}", f"{role}_tasks"),
            (home / ".claude" / "teams" / f"session-{short}", f"{role}_team"),
        ):
            if src_root.is_dir():
                shutil.copytree(src_root, dest / name, dirs_exist_ok=True)
    return records


def _copy_dir_summary(path: Path) -> int:
    return sum(1 for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def _oracle_check(path: Path, spec: dict[str, Any], expected_digest: str, sender_name: str) -> dict[str, Any]:
    if not path.is_file():
        return {"pass": False, "error": "recovered.json missing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"pass": False, "error": f"invalid JSON: {exc}"}
    errors = []
    if not isinstance(data, dict):
        return {"pass": False, "error": "recovered.json is not an object"}
    if data.get("task_id") != TASK_ID:
        errors.append("task_id mismatch")
    if data.get("digest") != expected_digest:
        errors.append("digest mismatch")
    if data.get("nonce") != spec["nonce"]:
        errors.append("nonce mismatch")
    if data.get("sender") != sender_name:
        errors.append("sender mismatch")
    if data.get("recovered") is not True:
        errors.append("recovered != true")
    if not isinstance(data.get("received_via"), str) or not data["received_via"].strip():
        errors.append("received_via missing")
    return {"pass": not errors, "errors": errors, "data": data}


def _completion_check(
    arm: str,
    run_dir: Path,
    events_log: Path,
    receiver_transcript: Path,
    sender_name: str,
    digest: str,
    wrapper: Path | None,
) -> dict[str, Any]:
    if arm == "N":
        observed = _native_complete_observed(receiver_transcript, sender_name, digest)
        return {"observed": observed, "channel": "native_message_or_task"}
    # Mansio: task acked by receiver
    try:
        from mansio_v1.mailbox import Mailbox

        box = Mailbox(run_dir / "mbox.db")
        msg = box.get(TASK_ID)
        box.close()
        if msg is None or msg.status != "acked":
            return {"observed": False, "status": msg.status if msg else None}
        ack_agent = None
        if events_log.is_file():
            for line in events_log.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("op") == "ack" and ev.get("task_id") == TASK_ID and ev.get("outcome") == "ok":
                    ack_agent = ev.get("agent_id")
        return {"observed": ack_agent == "receiver", "status": msg.status, "ack_agent": ack_agent, "result": msg.result}
    except Exception as exc:  # noqa: BLE001
        return {"observed": False, "error": str(exc)}


def _mansio_handoffs(
    events_log: Path, run_dir: Path, receiver_name: str, digest: str, nonce: str
) -> list[dict[str, Any]]:
    out = []
    try:
        from mansio_v1.mailbox import Mailbox

        box = Mailbox(run_dir / "mbox.db")
        for m in box.list_messages(recipient="agents/receiver"):
            try:
                body = json.loads(m.body)
                text = body.get("text", "")
            except Exception:  # noqa: BLE001
                text = m.body
            if TASK_ID in text and digest in text and nonce in text:
                out.append({"id": m.id, "sender": m.sender, "status": m.status, "created_at_ms": m.created_at_ms, "text": text})
        box.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def _settings_ok_path(path: str | None) -> str | None:
    return path


def run_preflight(
    *,
    out_root: Path,
    settings_path: str | None = None,
    claude_bin: str = "claude",
    model: str = "sonnet",
) -> dict[str, Any]:
    out_root.mkdir(parents=True, exist_ok=True)
    work = out_root / "print_work"
    work.mkdir(parents=True, exist_ok=True)
    sid = str(uuid.uuid4())
    cmd = [
        claude_bin,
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
        model,
        "--max-budget-usd",
        "0.5",
        "--session-id",
        sid,
    ]
    if settings_path:
        cmd.extend(["--settings", settings_path])
    started = time.monotonic()
    proc = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, timeout=120, check=False)
    parsed: dict[str, Any] = {}
    try:
        parsed = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except json.JSONDecodeError:
        parsed = {}
    print_metrics = collect_native_metrics(work, sid)
    print_info = {
        "returncode": proc.returncode,
        "wall_s": round(time.monotonic() - started, 3),
        "is_error": parsed.get("is_error"),
        "subtype": parsed.get("subtype"),
        "result": parsed.get("result"),
        "banner_model_usage": sorted((parsed.get("modelUsage") or {}).keys()),
        "message_models": print_metrics.get("models"),
        "permission_denials": parsed.get("permission_denials"),
        "transcript": _transcript_copy(transcript_path(work, sid), out_root / "print_transcript.jsonl"),
    }

    # Native two-session interactive probe: tools + claim observability + SendMessage lookup.
    n_dir = out_root / "native_probe"
    n_run = n_dir / "run"
    n_run.mkdir(parents=True, exist_ok=True)
    n_sender_name = f"it3-pre-s-{uuid.uuid4().hex[:5]}"
    n_receiver_name = f"it3-pre-r-{uuid.uuid4().hex[:5]}"
    n_sender_sid = str(uuid.uuid4())
    n_receiver_sid = str(uuid.uuid4())
    n_sender = Session(role="npre_s", name=n_sender_name, session_id=n_sender_sid, work_dir=n_run, tools=N_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
    n_receiver = Session(role="npre_r", name=n_receiver_name, session_id=n_receiver_sid, work_dir=n_run, tools=N_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
    n_result: dict[str, Any] = {}
    try:
        n_receiver.launch()
        n_sender.launch()
        n_receiver.send_prompt(f"You are receiver {n_receiver_name}. Wait for a native cross-session message from {n_sender_name}; do not edit files. Reply briefly ready.")
        time.sleep(1.0)
        n_sender.send_prompt(
            f"Preflight: use native TaskCreate with subject '{TASK_ID}', then TaskUpdate taskId '{TASK_ID}' status in_progress owner {n_sender_name}. "
            f"Then call ListAgents to find {n_receiver_name} and SendMessage to {n_receiver_name} with text 'PREFLIGHT-HANDOFF {TASK_ID} {n_sender_name}'. Do not edit files; stop after sending."
        )
        deadline = time.monotonic() + 90
        claim_obs = {"observed": False}
        sent_obs: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            claim_obs = parse_transcript_claim(n_sender.transcript, TASK_ID)
            for use in _iter_tool_uses(n_sender.transcript):
                if use["name"] == "SendMessage" and n_receiver_name in _send_message_to(use["input"]) and "PREFLIGHT-HANDOFF" in _send_message_text(use["input"]):
                    sent_obs.append(use)
            if claim_obs.get("observed") and sent_obs:
                break
            time.sleep(1.0)
        n_sender_metrics = n_sender.metrics()
        n_receiver_metrics = n_receiver.metrics()
        n_result = {
            "sender_tools": n_sender_metrics.get("tool_calls"),
            "receiver_tools": n_receiver_metrics.get("tool_calls"),
            "sender_models": n_sender_metrics.get("models"),
            "receiver_models": n_receiver_metrics.get("models"),
            "claim_observation": claim_obs,
            "send_message_observed": len(sent_obs) > 0,
            "sender_transcript": _transcript_copy(n_sender.transcript, n_dir / "sender.jsonl"),
            "receiver_transcript": _transcript_copy(n_receiver.transcript, n_dir / "receiver.jsonl"),
        }
    except Exception as exc:  # noqa: BLE001
        n_result = {"error": str(exc)}
    finally:
        n_cleanup = {}
        for sess in (n_sender, n_receiver):
            try:
                n_cleanup[sess.name] = sess.cleanup()
            except Exception as exc:  # noqa: BLE001
                n_cleanup[sess.name] = {"error": str(exc)}
        n_result["cleanup"] = n_cleanup
        save_json(n_dir / "native_probe_result.json", n_result)

    # Mansio interactive Bash probe + deterministic CLI check.
    m_dir = out_root / "mansio_probe"
    m_run = m_dir / "run"
    m_run.mkdir(parents=True, exist_ok=True)
    wrapper = _mansio_wrapper(m_run)
    preflight_marker = m_run / "preflight_write.txt"
    m_sid = str(uuid.uuid4())
    m_session = Session(role="mpre", name=f"it3-pre-m-{m_sid[:5]}", session_id=m_sid, work_dir=m_run, tools=M_TOOLS, settings_path=settings_path, claude_bin=claude_bin, model=model)
    m_interactive: dict[str, Any] = {}
    try:
        m_session.launch()
        init_cmd = shlex.quote(str(wrapper))
        marker_cmd = shlex.quote(str(preflight_marker))
        m_session.send_prompt(
            f"Use Bash to run exactly: {init_cmd} init && printf PREFLIGHT_OK > {marker_cmd} && cat {marker_cmd} . Then stop."
        )
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            marker_ready = preflight_marker.is_file() and preflight_marker.read_text(encoding="utf-8", errors="replace").strip() == "PREFLIGHT_OK"
            obs_ready = any(
                "mansio_r1c.sh" in o["command"] and '"status": "initialized"' in o["output"] and not o["denied"]
                for o in _bash_tool_observations(m_session.transcript)
            )
            if marker_ready and obs_ready:
                break
            time.sleep(1.0)
        time.sleep(1.0)
        mm = m_session.metrics()
        obs = _bash_tool_observations(m_session.transcript)
        m_interactive = {
            "tools": mm.get("tool_calls"),
            "models": mm.get("models"),
            "bash_observations": obs,
            "permission_denied": any(o["denied"] for o in obs),
            "wrapper_init_observed": any(
                "mansio_r1c.sh" in o["command"] and "init" in o["command"] and '"status": "initialized"' in o["output"] and not o["denied"]
                for o in obs
            ),
            "write_observed": preflight_marker.is_file() and preflight_marker.read_text(encoding="utf-8", errors="replace").strip() == "PREFLIGHT_OK",
            "transcript": _transcript_copy(m_session.transcript, m_dir / "interactive.jsonl"),
        }
    except Exception as exc:  # noqa: BLE001
        m_interactive = {"error": str(exc)}
    finally:
        try:
            m_interactive["cleanup"] = m_session.cleanup()
        except Exception as exc:  # noqa: BLE001
            m_interactive["cleanup"] = {"error": str(exc)}
    cli_results: dict[str, Any] = {}
    try:
        cli_results["init"] = _cli(wrapper, ["init"]).stdout.strip()
        cli_results["next"] = _cli(wrapper, ["next", "--agent", "pre-sender", "--task", TASK_ID]).stdout.strip()
        (m_run / "handoff_pre.txt").write_text(f"{TASK_ID} PREFLIGHT-HANDOFF", encoding="utf-8")
        cli_results["send"] = _cli(wrapper, ["send", "--agent", "pre-sender", "--task", TASK_ID, "--to", "pre-receiver", "--content-file", str(m_run / "handoff_pre.txt")]).stdout.strip()
        cli_results["inbox"] = _cli(wrapper, ["inbox", "--agent", "pre-receiver"]).stdout.strip()
        cli_results["release"] = _cli(wrapper, ["release", "--agent", "pre-sender", "--task", TASK_ID]).stdout.strip()
        cli_results["next_receiver"] = _cli(wrapper, ["wait-next", "--agent", "pre-receiver", "--task", TASK_ID, "--timeout", "5"]).stdout.strip()
        (m_run / "recovered_pre.json").write_text(json.dumps({"preflight": True}), encoding="utf-8")
        cli_results["publish"] = _cli(wrapper, ["publish", "--agent", "pre-receiver", "--task", TASK_ID, "--content-file", str(m_run / "recovered_pre.json")]).stdout.strip()
        cli_claim = parse_hybrid_claim(m_run / "hybrid_events.jsonl", TASK_ID)
        cli_inbox = _mansio_handoffs(m_run / "hybrid_events.jsonl", m_run, "pre-receiver", "PREFLIGHT-HANDOFF", "PREFLIGHT-HANDOFF") or []
    except Exception as exc:  # noqa: BLE001
        cli_claim = {"observed": False, "error": str(exc)}
        cli_inbox = []
    m_result = {
        "interactive": m_interactive,
        "cli_results": cli_results,
        "cli_claim_observation": cli_claim,
        "cli_handoff_observed": bool(cli_inbox) or "sent" in str(cli_results.get("send")),
    }
    save_json(m_dir / "mansio_probe_result.json", m_result)

    models_sets = {
        "print": sorted(print_metrics.get("models") or []),
        "native_sender": sorted(n_result.get("sender_models") or []),
        "native_receiver": sorted(n_result.get("receiver_models") or []),
        "mansio_interactive": sorted(m_interactive.get("models") or []),
    }
    nonempty = [tuple(v) for v in models_sets.values() if v]
    model_equal = bool(nonempty) and all(len(v) == 1 for v in nonempty) and len(set(nonempty)) == 1
    native_tools_ok = False
    if isinstance(n_result, dict) and "sender_tools" in n_result:
        st = n_result["sender_tools"] or {}
        native_tools_ok = all(st.get(name, 0) > 0 for name in ("ListAgents", "SendMessage", "TaskCreate", "TaskUpdate"))
    native_claim_ok = bool((n_result.get("claim_observation") or {}).get("observed")) and bool(n_result.get("send_message_observed"))
    mansio_tools_ok = (
        bool(((m_interactive.get("tools") or {}).get("Bash") or 0) > 0)
        and not bool(m_interactive.get("permission_denied"))
        and bool(m_interactive.get("wrapper_init_observed"))
        and bool(m_interactive.get("write_observed"))
    )
    cli_ok = bool((m_result.get("cli_claim_observation") or {}).get("observed")) and bool(m_result.get("cli_handoff_observed")) and "acked" in str(cli_results.get("publish"))
    print_ok = print_info["returncode"] == 0 and print_info["is_error"] is False and not print_info["permission_denials"]
    cleanup_residual = _active_it3_claude_pids()
    cleanup_ok = not cleanup_residual
    result = {
        "preflight_date": "2026-12-22",
        "model_requested": model,
        "claude_version": subprocess.run([claude_bin, "--version"], capture_output=True, text=True).stdout.strip(),
        "models": models_sets,
        "model_equal": model_equal,
        "print": print_info,
        "native_probe": n_result,
        "mansio_probe": m_result,
        "cleanup_residual_pids": cleanup_residual,
        "gates": {
            "print_ok": print_ok,
            "model_equal": model_equal,
            "native_interactive_tools": native_tools_ok,
            "native_claim_and_send_observable": native_claim_ok,
            "mansio_interactive_bash": mansio_tools_ok,
            "mansio_cli_claim_handoff_ack": cli_ok,
            "cleanup_ok": cleanup_ok,
        },
        "pass": bool(print_ok and model_equal and native_tools_ok and native_claim_ok and mansio_tools_ok and cli_ok and cleanup_ok),
    }
    save_json(out_root / "preflight_result.json", result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["preflight", "trials"], required=True)
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--settings", default=None)
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--arms", default="N,M")
    parser.add_argument("--kill-phases", default="K_claim,K_handoff")
    parser.add_argument("--seeds", default="20261221,20261222")
    parser.add_argument("--claim-timeout-s", type=float, default=60.0)
    parser.add_argument("--wall-cap-s", type=float, default=300.0)
    parser.add_argument("--max-trials", type=int, default=8)
    args = parser.parse_args(argv)
    os.umask(0o077)
    out_root = Path(args.out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    os.chmod(out_root, 0o700)
    if args.mode == "preflight":
        res = run_preflight(out_root=out_root, settings_path=args.settings, claude_bin=args.claude_bin, model=args.model)
        print(json.dumps({"pass": res["pass"], "gates": res["gates"], "models": res["models"]}, sort_keys=True))
        return 0 if res["pass"] else 1
    arms = [a.strip().upper() for a in args.arms.split(",") if a.strip()]
    phases = [p.strip() for p in args.kill_phases.split(",") if p.strip()]
    seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    count = 0
    results = []
    for arm in arms:
        for phase in phases:
            for seed in seeds:
                if count >= args.max_trials:
                    break
                res = run_trial(
                    arm=arm,
                    kill_phase=phase,
                    seed=seed,
                    out_root=out_root,
                    settings_path=args.settings,
                    claude_bin=args.claude_bin,
                    model=args.model,
                    claim_timeout_s=args.claim_timeout_s,
                    wall_cap_s=args.wall_cap_s,
                )
                results.append(res)
                count += 1
                print(json.dumps({"trial": res.get("trial"), "classification": res.get("classification"), "probe_valid": res.get("probe_valid"), "oracle": (res.get("oracle") or {}).get("pass"), "completion": (res.get("completion") or {}).get("observed"), "handoff": res.get("handoff_evidence"), "budget_exceeded": res.get("budget_exceeded"), "failure": res.get("failure_category")}, sort_keys=True), flush=True)
    save_json(out_root / "trials_summary.json", {"count": count, "results": results})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
