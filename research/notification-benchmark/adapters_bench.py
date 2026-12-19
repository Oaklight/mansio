#!/usr/bin/env python3
"""Measure actual Mansio runtime adapter code paths (no LLM calls).

Exercises the real adapter entry points in this worktree against the
instrumented real Mansio server:

* ``mansio-agent poll --format claude``      (Claude Code SessionStart hook)
* ``mansio-agent watch --format claude``     (Claude Code Stop asyncRewake)
* ``mansio-agent poll --format codex``       (Codex SessionStart hook)
* ``mansio-agent codex-stop-hook``           (Codex Stop hook; ``codex queue``
                                               is a stub that only logs the
                                               enqueue call)
* ``opencode_wake.js`` plugin on a synthetic ``session.idle`` event (the host
  ``client.session.prompt`` is a stub that only logs the call)

The final model turn is never started. After each wake/enqueue we run a
fixed 5 ms synthetic processing step and then claim + explicitly ACK the queue
message over HTTP, so processed and ACK are measured separately from wake.
Results are written to ``results/adapters.json`` plus a markdown row summary
is emitted to stdout for the report.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import _bootstrap  # noqa: E402,F401
from common import seed_database, start_bench_server, stop_process  # noqa: E402
from reconnect import Client  # noqa: E402
from sim import iso_epoch, summarize  # noqa: E402

WORK_MS = 5.0
CLK_TCK = os.sysconf("SC_CLK_TCK")


def _proc_cpu(pid: int) -> float:
    raw = Path(f"/proc/{pid}/stat").read_text()
    tail = raw[raw.rfind(")") + 2 :].split()
    return (float(tail[11]) + float(tail[12])) / CLK_TCK


def _proc_mem_mib(pid: int) -> tuple[float, float]:
    text = Path(f"/proc/{pid}/status").read_text()
    rss = hwm = 0.0
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key == "VmRSS":
            rss = float(value.split()[0]) / 1024.0
        elif key == "VmHWM":
            hwm = float(value.split()[0]) / 1024.0
    return rss, hwm


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _make_wrappers(work: Path) -> tuple[Path, Path]:
    bin_dir = work / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    py_paths = ":".join(
        str(REPO_ROOT / "packages" / name / "src")
        for name in ("mansio-core", "mansio", "mansio-client")
    )
    wrapper = bin_dir / "mansio-agent"
    _write_executable(
        wrapper,
        "#!/bin/sh\n"
        f'export PYTHONPATH="{py_paths}${{PYTHONPATH:+:$PYTHONPATH}}"\n'
        f'exec "{sys.executable}" -c "from mansio_client.agent.cli import main; main()" "$@"\n',
    )
    fake_codex = bin_dir / "codex"
    _write_executable(
        fake_codex,
        '#!/bin/sh\nprintf \'%s %s\\n\' "$(date +%s.%N)" "$*" >> "$CODEX_FAKE_LOG"\nexit 0\n',
    )
    return bin_dir, wrapper


def _base_env(work: Path, agent: dict[str, Any], base_url: str, bin_dir: Path) -> dict[str, str]:
    temp_home = work / "home"
    temp_home.mkdir(exist_ok=True)
    locks = work / "locks"
    locks.mkdir(exist_ok=True)
    xdg = work / "xdg"
    xdg.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "MANSIO_URL": base_url,
            "MANSIO_USER_ID": agent["user"],
            "MANSIO_TOKEN": agent["token"],
            "MANSIO_SESSION_ID": f"session-{agent['user']}",
            "MANSIO_WATCH_LOCK_DIR": str(locks),
            "XDG_RUNTIME_DIR": str(xdg),
            "XDG_STATE_HOME": str(xdg / "state"),
            "HOME": str(temp_home),
            "PYTHONPATH": ":".join(
                str(REPO_ROOT / "packages" / name / "src")
                for name in ("mansio-core", "mansio", "mansio-client")
            ),
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        }
    )
    return env


class AdapterBench:
    def __init__(
        self, base_url: str, seed_data: dict[str, Any], work: Path, server_pid: int
    ) -> None:
        self.base_url = base_url
        self.seed = seed_data
        self.work = work
        self.server_pid = server_pid
        self._mark = (time.time(), _proc_cpu(server_pid), _proc_mem_mib(server_pid))
        self.client = Client(base_url, seed_data["host_token"], seed_data["host_user"])
        self.bin_dir, self.wrapper = _make_wrappers(work)
        self.host_token = seed_data["host_token"]
        self.agents = seed_data["agents"]

    def _resource_delta(self) -> dict[str, Any]:
        now = time.time()
        cpu = _proc_cpu(self.server_pid)
        rss, hwm = _proc_mem_mib(self.server_pid)
        t0, cpu0, mem0 = self._mark
        wall = max(0.001, now - t0)
        out = {
            "wall_s": round(wall, 3),
            "server_cpu_percent": round(100.0 * (cpu - cpu0) / wall, 2),
            "server_rss_mib": round(rss, 3),
            "server_peak_rss_mib": round(max(mem0[1], hwm), 3),
        }
        self._mark = (now, cpu, (rss, hwm))
        return out

    # ── HTTP helpers ─────────────────────────────────────────────

    async def _stats(self) -> dict[str, Any]:
        return await self.client.stats()

    async def _query_count(self) -> int:
        stats = await self._stats()
        return int(stats.get("requests", {}).get("GET /v1/query", {}).get("count", 0))

    async def _advance_events_for(self, user: str) -> list[dict[str, Any]]:
        stats = await self._stats()
        return [e for e in stats.get("advance_events", []) if e.get("user") == user]

    async def _wait_for_query_increase(self, before: int, timeout: float = 4.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if await self._query_count() > before:
                return True
            await asyncio.sleep(0.03)
        return False

    async def _message_timestamp(self, channel: str, msg_id: str) -> float:
        msgs = await self.client.query(self.host_token, channel, after=None, limit=10000)
        for m in msgs:
            if m.get("id") == msg_id:
                return iso_epoch(m["timestamp"])
        raise RuntimeError(f"message {msg_id} not found in {channel}")

    async def _process_and_ack(self, agent: dict[str, Any], msg_id: str) -> dict[str, Any]:
        status, body = await self.client.request(
            "POST",
            "/v1/queue/claim",
            agent["token"],
            {"channel": agent["channel"], "message_id": msg_id, "lease_seconds": 60},
        )
        claim_ts = time.time()
        if status != 200 or not isinstance(body, dict) or not body.get("claimed"):
            return {"claim_ok": False, "claim_ts": claim_ts, "processed_ts": None, "ack_ts": None}
        await asyncio.sleep(WORK_MS / 1000.0)
        processed_ts = time.time()
        status2, body2 = await self.client.request(
            "POST", "/v1/queue/ack", agent["token"], {"message_id": msg_id}
        )
        ack_ts = time.time()
        return {
            "claim_ok": True,
            "claim_ts": claim_ts,
            "processed_ts": processed_ts,
            "ack_ts": ack_ts,
            "acked": status2 == 200 and bool(isinstance(body2, dict) and body2.get("acked")),
        }

    async def _detect_from_advance(
        self, user: str, before_count: int, start_ts: float
    ) -> float | None:
        events = await self._advance_events_for(user)
        fresh = [e for e in events[before_count:] if e["ts"] >= start_ts - 0.05]
        if not fresh:
            fresh = [e for e in events if e["ts"] >= start_ts - 0.05]
        return fresh[0]["ts"] if fresh else None

    # ── process helpers ──────────────────────────────────────────

    async def _run_simple(
        self,
        argv: list[str],
        env: dict[str, str],
        *,
        stdin_data: bytes | None = None,
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        t0 = time.time()
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(self.work),
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin_data), timeout=timeout)
            timed_out = False
        except asyncio.TimeoutError:
            proc.kill()
            out, err = await proc.communicate()
            timed_out = True
        end = time.time()
        return {
            "spawn_ts": t0,
            "exit_ts": end,
            "wall_ms": round((end - t0) * 1000, 2),
            "rc": proc.returncode,
            "timed_out": timed_out,
            "stdout": out.decode("utf-8", errors="replace"),
            "stderr": err.decode("utf-8", errors="replace"),
        }

    # ── trials ───────────────────────────────────────────────────

    async def _poll_hook_trial(
        self, agent: dict[str, Any], poll_format: str, runtime: str, *, pending: bool = True
    ) -> dict[str, Any]:
        env = _base_env(self.work, agent, self.base_url, self.bin_dir)
        env["MANSIO_SESSION_ID"] = f"poll-{agent['user']}"
        before_adv = len(await self._advance_events_for(agent["user"]))
        t_start = time.time()
        payload_text = f"poll-{poll_format}-{t_start}"
        mid = await self.client.publish(agent["channel"], payload_text)
        persist_ts = await self._message_timestamp(agent["channel"], mid)
        argv = [
            str(self.wrapper),
            "poll",
            "--format",
            poll_format,
            "--runtime",
            runtime,
            "--channels",
            agent["channel"],
        ]
        run = await self._run_simple(argv, env, timeout=10.0)
        detect_ts = await self._detect_from_advance(agent["user"], before_adv, t_start)
        proc_res = await self._process_and_ack(agent, mid)
        stdout_json = None
        with contextlib.suppress(Exception):
            stdout_json = json.loads(run["stdout"].strip())
        rendered = (
            stdout_json.get("hookSpecificOutput", {}).get("additionalContext", "")
            if isinstance(stdout_json, dict)
            else run["stdout"]
        )
        sample: dict[str, Any] = {
            "trial_kind": "safe_point_pending",
            "rc": run["rc"],
            "timed_out": run["timed_out"],
            "wall_ms": run["wall_ms"],
            "persist_ts": persist_ts,
            "detect_ts": detect_ts,
            "safe_point_ts": run["spawn_ts"],
            "delivery_ts": run["exit_ts"],
            "payload_delivered": payload_text in rendered,
            "wake_text_present": "[mansio]" in rendered and payload_text in rendered,
            "rendered_len": len(rendered),
            **proc_res,
            "process_spawn_ms": round((run["exit_ts"] - run["spawn_ts"]) * 1000, 2),
        }
        return sample

    async def _watcher_armed_trial(
        self,
        agent: dict[str, Any],
        *,
        argv: list[str],
        env: dict[str, str],
        idle_window_s: float = 2.5,
        delivery_log: Path | None = None,
        delivery_kind: str = "exit2",
    ) -> dict[str, Any]:
        before_adv = len(await self._advance_events_for(agent["user"]))
        before_queries = await self._query_count()
        if delivery_log is not None and delivery_log.exists():
            delivery_log.write_text("")
        t_start = time.time()
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE
            if delivery_kind == "codex"
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(self.work),
        )
        out_task = asyncio.create_task(proc.stdout.read())  # type: ignore[union-attr]
        err_task = asyncio.create_task(proc.stderr.read())  # type: ignore[union-attr]
        if delivery_kind == "codex" and proc.stdin is not None:
            # The Codex Stop hook reads the hook payload from stdin first and
            # only then starts its watcher; deliver the Stop event at arm time.
            payload = json.dumps(
                {
                    "session_id": env["MANSIO_SESSION_ID"],
                    "cwd": str(self.work),
                    "hook_event_name": "Stop",
                }
            ).encode()
            proc.stdin.write(payload)
            await proc.stdin.drain()
            proc.stdin.close()
        armed = await self._wait_for_query_increase(before_queries, timeout=5.0)
        q0 = await self._query_count()
        t_idle0 = time.time()
        await asyncio.sleep(idle_window_s)
        q1 = await self._query_count()
        idle_empty_rate = (q1 - q0) / max(0.001, time.time() - t_idle0)
        # Arm time is when the watcher is polling; publish after the idle window.
        mid = await self.client.publish(agent["channel"], f"armed-{agent['user']}-{t_start}")
        persist_ts = await self._message_timestamp(agent["channel"], mid)
        try:
            await asyncio.wait_for(proc.wait(), timeout=10.0)
            timed_out = False
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            timed_out = True
        exit_ts = time.time()
        out = (await out_task).decode("utf-8", errors="replace")
        err = (await err_task).decode("utf-8", errors="replace")
        detect_ts = await self._detect_from_advance(agent["user"], before_adv, t_start)
        delivery_ts = exit_ts
        delivery_extra: dict[str, Any] = {}
        if delivery_kind == "codex" and delivery_log is not None and delivery_log.exists():
            lines = [ln for ln in delivery_log.read_text().splitlines() if ln.strip()]
            if lines:
                parts = lines[-1].split(" ", 1)
                delivery_ts = float(parts[0])
                delivery_extra["queue_args"] = parts[1] if len(parts) > 1 else ""
        proc_res = await self._process_and_ack(agent, mid)
        return {
            "trial_kind": "armed_idle",
            "rc": proc.returncode,
            "timed_out": timed_out,
            "armed": armed,
            "empty_polls_per_sec": round(idle_empty_rate, 3),
            "idle_window_s": idle_window_s,
            "persist_ts": persist_ts,
            "detect_ts": detect_ts,
            "safe_point_ts": detect_ts if detect_ts else (persist_ts if persist_ts else t_start),
            "delivery_ts": delivery_ts,
            "process_exit_ts": exit_ts,
            "persist_to_deliver_ms": round((delivery_ts - persist_ts) * 1000, 2)
            if delivery_ts and persist_ts
            else None,
            "stderr_len": len(err),
            "stdout_len": len(out),
            "wake_text_present": ("[mansio]" in err)
            or ("[mansio]" in out)
            or bool(delivery_extra.get("queue_args")),
            **delivery_extra,
            **proc_res,
        }

    async def _watcher_pending_trial(
        self,
        agent: dict[str, Any],
        *,
        argv: list[str],
        env: dict[str, str],
        stdin_data: bytes | None = None,
        delivery_log: Path | None = None,
        delivery_kind: str = "exit2",
    ) -> dict[str, Any]:
        before_adv = len(await self._advance_events_for(agent["user"]))
        if delivery_log is not None and delivery_log.exists():
            delivery_log.write_text("")
        t_start = time.time()
        mid = await self.client.publish(agent["channel"], f"pending-{agent['user']}-{t_start}")
        persist_ts = await self._message_timestamp(agent["channel"], mid)
        t_safe = time.time()
        run = await self._run_simple(argv, env, stdin_data=stdin_data, timeout=12.0)
        detect_ts = await self._detect_from_advance(agent["user"], before_adv, t_start)
        delivery_ts = run["exit_ts"]
        extra: dict[str, Any] = {}
        if delivery_kind == "codex" and delivery_log is not None and delivery_log.exists():
            lines = [ln for ln in delivery_log.read_text().splitlines() if ln.strip()]
            if lines:
                parts = lines[-1].split(" ", 1)
                delivery_ts = float(parts[0])
                extra["queue_args"] = parts[1] if len(parts) > 1 else ""
        proc_res = await self._process_and_ack(agent, mid)
        return {
            "trial_kind": "safe_point_pending",
            "rc": run["rc"],
            "timed_out": run["timed_out"],
            "wall_ms": run["wall_ms"],
            "persist_ts": persist_ts,
            "detect_ts": detect_ts,
            "safe_point_ts": t_safe,
            "delivery_ts": delivery_ts,
            "stderr_len": len(run["stderr"]),
            "stdout_len": len(run["stdout"]),
            "wake_text_present": (
                ("[mansio]" in run["stderr"] or "[mansio]" in run["stdout"])
                and "[mansio]" in run["stderr"]
                or bool(extra.get("queue_args"))
            ),
            **extra,
            **proc_res,
        }

    async def run_opencode_trial(self, agent: dict[str, Any], *, pending: bool) -> dict[str, Any]:
        probe_agent = dict(agent)
        env = _base_env(self.work, probe_agent, self.base_url, self.bin_dir)
        session = f"opencode-{agent['user']}"
        env["MANSIO_SESSION_ID"] = session
        env["OPENCODE_CHANNEL"] = agent["channel"]
        env["OPENCODE_SESSION"] = session
        prompt_log = self.work / "opencode_prompt.jsonl"
        event_log = self.work / "opencode_events.jsonl"
        prompt_log.write_text("")
        event_log.write_text("")
        env["OPENCODE_PROMPT_LOG"] = str(prompt_log)
        env["OPENCODE_EVENT_LOG"] = str(event_log)
        plugin_path = (
            REPO_ROOT
            / "packages"
            / "mansio-client"
            / "src"
            / "mansio_client"
            / "agent"
            / "opencode_wake.js"
        )
        host_js = self.work / "opencode_host.mjs"
        host_js.write_text(
            f"""import fs from 'node:fs';
import readline from 'node:readline';
import {{ MansioWakePlugin }} from '{plugin_path.as_uri()}';
const client = {{ session: {{ prompt: async (req) => {{
  fs.appendFileSync(process.env.OPENCODE_PROMPT_LOG, JSON.stringify({{ts: Date.now()/1000, req}}) + '\\n');
}} }} }};
const plugin = await MansioWakePlugin({{client}}, {{
  channels: process.env.OPENCODE_CHANNEL, timeout: '8', interval: '1'
}});
const rl = readline.createInterface({{input: process.stdin}});
process.stdout.write('READY\\n');
for await (const line of rl) {{
  if (line.trim() === 'GO') {{
    fs.appendFileSync(process.env.OPENCODE_EVENT_LOG, JSON.stringify({{ts: Date.now()/1000, event: 'emit_idle'}}) + '\\n');
    await plugin.event({{event: {{type: 'session.idle', properties: {{sessionID: process.env.OPENCODE_SESSION}}}}}});
    break;
  }}
}}
rl.close();
const deadline = Date.now() + 10000;
while (Date.now() < deadline) {{
  if (fs.existsSync(process.env.OPENCODE_PROMPT_LOG) && fs.readFileSync(process.env.OPENCODE_PROMPT_LOG, 'utf8').trim()) process.exit(0);
  await new Promise((r) => setTimeout(r, 30));
}}
process.exit(3);
"""
        )
        node = shutil.which("node") or "node"
        before_adv = len(await self._advance_events_for(agent["user"]))
        t_start = time.time()
        mid = (
            await self.client.publish(agent["channel"], f"opencode-{agent['user']}-{t_start}")
            if pending
            else None
        )
        persist_ts = await self._message_timestamp(agent["channel"], mid) if mid else None
        proc = await asyncio.create_subprocess_exec(
            node,
            str(host_js),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(self.work),
        )
        assert proc.stdout is not None and proc.stdin is not None
        ready = (await proc.stdout.readline()).decode().strip()
        t_go = time.time()
        proc.stdin.write(b"GO\n")
        await proc.stdin.drain()
        proc.stdin.close()
        idle_empty_rate = None
        if not pending:
            # Wait until the spawned watcher performs its first empty poll.
            await asyncio.sleep(0.05)
            q0 = await self._query_count()
            # Poll until first query arrives, then measure a fixed window.
            deadline = time.time() + 5.0
            while time.time() < deadline and await self._query_count() <= q0:
                await asyncio.sleep(0.03)
            q1 = await self._query_count()
            t_idle0 = time.time()
            await asyncio.sleep(2.5)
            q2 = await self._query_count()
            idle_empty_rate = round((q2 - q1) / max(0.001, time.time() - t_idle0), 3)
            mid = await self.client.publish(
                agent["channel"], f"opencode-{agent['user']}-{time.time()}"
            )
            persist_ts = await self._message_timestamp(agent["channel"], mid)
        out_task = asyncio.create_task(proc.stdout.read())
        err_task = asyncio.create_task(proc.stderr.read())
        try:
            await asyncio.wait_for(proc.wait(), timeout=12.0)
            timed_out = False
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            timed_out = True
        exit_ts = time.time()
        out = (await out_task).decode("utf-8", errors="replace")
        err = (await err_task).decode("utf-8", errors="replace")
        events = [json.loads(line) for line in event_log.read_text().splitlines() if line.strip()]
        prompts = [json.loads(line) for line in prompt_log.read_text().splitlines() if line.strip()]
        emit_ts = events[0]["ts"] if events else t_go
        delivery_ts = prompts[0]["ts"] if prompts else None
        detect_ts = await self._detect_from_advance(agent["user"], before_adv, t_start)
        proc_res = await self._process_and_ack(agent, mid) if mid else {}
        return {
            "trial_kind": "safe_point_pending" if pending else "armed_idle",
            "rc": proc.returncode,
            "ready": ready,
            "timed_out": timed_out,
            "wall_ms": round((exit_ts - t_start) * 1000, 2),
            "emit_ts": emit_ts,
            "persist_ts": persist_ts,
            "detect_ts": detect_ts,
            "safe_point_ts": emit_ts if pending else (detect_ts if detect_ts else emit_ts),
            "delivery_ts": delivery_ts,
            "empty_polls_per_sec": idle_empty_rate,
            "prompt_count": len(prompts),
            "wake_text_present": len(prompts) > 0,
            "stdout_len": len(out),
            "stderr_len": len(err),
            **proc_res,
        }

    # ── main runner ──────────────────────────────────────────────

    async def run(self, trials: int, armed_trials: int) -> dict[str, Any]:
        agents = self.agents
        records: dict[str, dict[str, Any]] = {}

        def add(mech: str, meta: dict[str, Any], samples: list[dict[str, Any]]) -> None:
            records[mech] = {"meta": meta, "samples": samples}

        # 1. Claude Code SessionStart poll hook.
        agent = agents[0]
        samples = [
            await self._poll_hook_trial(agent, "claude", "claude-code", pending=True)
            for _ in range(trials)
        ]
        add(
            "claude-code/poll",
            {
                "runtime": "claude-code",
                "mechanism": "mansio-agent poll --format claude (SessionStart hook)",
                "safe_point_class": "S0/S1",
                "status": "adapter code exercised; no LLM turn",
                "server_resources": self._resource_delta(),
            },
            samples,
        )

        # 2. Claude Code Stop watcher (default 1 s interval).
        agent = agents[1]
        env = _base_env(self.work, agent, self.base_url, self.bin_dir)
        env["MANSIO_SESSION_ID"] = f"watch-{agent['user']}"
        watch_argv = [
            str(self.wrapper),
            "watch",
            "--format",
            "claude",
            "--runtime",
            "claude-code",
            "--channels",
            agent["channel"],
            "--timeout",
            "8",
            "--interval",
            "1.0",
        ]
        pending_samples = [
            await self._watcher_pending_trial(agent, argv=watch_argv, env=env)
            for _ in range(trials)
        ]
        armed_samples = [
            await self._watcher_armed_trial(agent, argv=watch_argv, env=env)
            for _ in range(armed_trials)
        ]
        add(
            "claude-code/watch",
            {
                "runtime": "claude-code",
                "mechanism": "mansio-agent watch --format claude --interval 1.0 (Stop asyncRewake)",
                "safe_point_class": "S1",
                "status": "adapter code exercised; watcher wakes by exit 2, no LLM turn",
                "server_resources": self._resource_delta(),
            },
            pending_samples + armed_samples,
        )

        # 3. Codex SessionStart poll hook.
        agent = agents[2]
        samples = [
            await self._poll_hook_trial(agent, "codex", "codex", pending=True)
            for _ in range(trials)
        ]
        add(
            "codex/poll",
            {
                "runtime": "codex",
                "mechanism": "mansio-agent poll --format codex (SessionStart hook)",
                "safe_point_class": "S0/S1",
                "status": "adapter code exercised; no LLM turn",
                "server_resources": self._resource_delta(),
            },
            samples,
        )

        # 4. Codex Stop hook (codex queue stub logs enqueue timestamp).
        agent = agents[3]
        env = _base_env(self.work, agent, self.base_url, self.bin_dir)
        env["MANSIO_SESSION_ID"] = f"codex-{agent['user']}"
        codex_log = self.work / "codex_queue.log"
        codex_log.write_text("")
        env["CODEX_FAKE_LOG"] = str(codex_log)
        codex_argv = [
            str(self.wrapper),
            "codex-stop-hook",
            "--channels",
            agent["channel"],
            "--timeout",
            "8",
        ]
        pending_samples = []
        for _ in range(trials):
            before_adv = len(await self._advance_events_for(agent["user"]))
            codex_log.write_text("")
            t_start = time.time()
            mid = await self.client.publish(agent["channel"], f"codex-pending-{t_start}")
            persist_ts = await self._message_timestamp(agent["channel"], mid)
            payload = json.dumps(
                {
                    "session_id": env["MANSIO_SESSION_ID"],
                    "cwd": str(self.work),
                    "hook_event_name": "Stop",
                }
            ).encode()
            t_safe = time.time()
            run = await self._run_simple(codex_argv, env, stdin_data=payload, timeout=12.0)
            detect_ts = await self._detect_from_advance(agent["user"], before_adv, t_start)
            lines = [ln for ln in codex_log.read_text().splitlines() if ln.strip()]
            delivery_ts = float(lines[-1].split(" ", 1)[0]) if lines else run["exit_ts"]
            proc_res = await self._process_and_ack(agent, mid)
            pending_samples.append(
                {
                    "trial_kind": "safe_point_pending",
                    "rc": run["rc"],
                    "timed_out": run["timed_out"],
                    "wall_ms": run["wall_ms"],
                    "persist_ts": persist_ts,
                    "detect_ts": detect_ts,
                    "safe_point_ts": t_safe,
                    "delivery_ts": delivery_ts,
                    "queue_args": lines[-1].split(" ", 1)[1] if lines else "",
                    "wake_text_present": bool(lines),
                    **proc_res,
                }
            )
        armed_samples = [
            await self._watcher_armed_trial(
                agent,
                argv=codex_argv,
                env=env,
                delivery_log=codex_log,
                delivery_kind="codex",
            )
            for _ in range(armed_trials)
        ]
        add(
            "codex/stop-hook",
            {
                "runtime": "codex",
                "mechanism": "mansio-agent codex-stop-hook -> codex queue (stub logs enqueue)",
                "safe_point_class": "S1",
                "status": "adapter code exercised; queue stub logs enqueue, not processed turn; "
                "audit: verified on interactive TUI only, codex exec S3",
                "server_resources": self._resource_delta(),
            },
            pending_samples + armed_samples,
        )

        # 5. opencode plugin on synthetic session.idle.
        agent = agents[4]
        pending_samples = [
            await self.run_opencode_trial(agent, pending=True) for _ in range(trials)
        ]
        armed_samples = [
            await self.run_opencode_trial(agent, pending=False) for _ in range(armed_trials)
        ]
        add(
            "opencode/plugin-idle",
            {
                "runtime": "opencode",
                "mechanism": "opencode_wake.js on synthetic session.idle -> mansio-agent watch -> session.prompt stub",
                "safe_point_class": "S0 (plugin idle event; audit: headless serve only, TUI unverified)",
                "status": "adapter plugin code exercised with synthetic host event; prompt stub logs call, "
                "no LLM turn; audit: opencode 1.19.0 V2 does not emit session.idle",
                "server_resources": self._resource_delta(),
            },
            pending_samples + armed_samples,
        )

        # Summarize per mechanism and kind.
        out: dict[str, Any] = {"mechanisms": {}}
        for mech, data in records.items():
            samples = data["samples"]
            pending = [s for s in samples if s["trial_kind"] == "safe_point_pending"]
            armed = [s for s in samples if s["trial_kind"] == "armed_idle"]

            def lat(sample: dict[str, Any], key: str) -> float | None:
                if key == "persist_to_detect":
                    if sample.get("detect_ts") is None or sample.get("persist_ts") is None:
                        return None
                    return (sample["detect_ts"] - sample["persist_ts"]) * 1000
                if key == "safe_point_to_delivery":
                    if sample.get("delivery_ts") is None or sample.get("safe_point_ts") is None:
                        return None
                    return (sample["delivery_ts"] - sample["safe_point_ts"]) * 1000
                if key == "persist_to_delivery":
                    if sample.get("delivery_ts") is None or sample.get("persist_ts") is None:
                        return None
                    return (sample["delivery_ts"] - sample["persist_ts"]) * 1000
                if key == "processed_to_ack":
                    if sample.get("processed_ts") is None or sample.get("ack_ts") is None:
                        return None
                    return (sample["ack_ts"] - sample["processed_ts"]) * 1000
                if key == "delivery_to_processed":
                    if sample.get("processed_ts") is None or sample.get("delivery_ts") is None:
                        return None
                    return (sample["processed_ts"] - sample["delivery_ts"]) * 1000
                return None

            def agg(group: list[dict[str, Any]]) -> dict[str, Any]:
                return {
                    "count": len(group),
                    "acked": sum(1 for s in group if s.get("acked")),
                    "wake_text_present": sum(1 for s in group if s.get("wake_text_present")),
                    "persist_to_detect_ms": summarize(
                        [v for s in group if (v := lat(s, "persist_to_detect")) is not None]
                    ),
                    "safe_point_to_delivery_ms": summarize(
                        [v for s in group if (v := lat(s, "safe_point_to_delivery")) is not None]
                    ),
                    "persist_to_delivery_ms": summarize(
                        [v for s in group if (v := lat(s, "persist_to_delivery")) is not None]
                    ),
                    "delivery_to_processed_ms": summarize(
                        [v for s in group if (v := lat(s, "delivery_to_processed")) is not None]
                    ),
                    "processed_to_ack_ms": summarize(
                        [v for s in group if (v := lat(s, "processed_to_ack")) is not None]
                    ),
                    "empty_polls_per_sec": summarize(
                        [
                            s["empty_polls_per_sec"]
                            for s in group
                            if s.get("empty_polls_per_sec") is not None
                        ]
                    ),
                }

            out["mechanisms"][mech] = {
                "meta": data["meta"],
                "pending": agg(pending),
                "armed_idle": agg(armed),
                "samples": samples,
            }
        return out


async def main_async(args: argparse.Namespace, work: Path) -> dict[str, Any]:
    db_path = work / "bench.db"
    seed_path = work / "seed.json"
    seed_data = seed_database(str(db_path), 6, str(seed_path))
    proc, base_url, _drainer, log_fh = start_bench_server(
        db_path=str(db_path), auth_fastpath=False, log_path=str(work / "server.log")
    )
    try:
        bench = AdapterBench(base_url, seed_data, work, proc.pid)
        result = await bench.run(args.trials, args.armed_trials)
        await bench.client.http.aclose()
    finally:
        stop_process(proc, log_fh)
        with contextlib.suppress(OSError):
            seed_path.unlink()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--armed-trials", type=int, default=2)
    parser.add_argument("--results-dir", default=str(HERE / "results"))
    args = parser.parse_args(argv)
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mansio-nb-adapters-"))
    try:
        result = asyncio.run(main_async(args, work))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    result["status"] = "measured"
    result["host"] = os.uname().nodename
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    (results_dir / "adapters.json").write_text(json.dumps(result, indent=2))
    for mech, data in result["mechanisms"].items():
        print(f"=== {mech}: {data['meta']['mechanism']}")
        for kind in ("pending", "armed_idle"):
            agg = data[kind]
            if not agg["count"]:
                continue

            def one(key: str, agg: dict[str, Any] = agg) -> str:
                s = agg[key]
                if not s or not s.get("count"):
                    return "-"
                return f"{s.get('p50', 0):.1f}/{s.get('p95', 0):.1f}/{s.get('p99', 0):.1f}"

            print(
                f"  {kind:10s} n={agg['count']} acked={agg['acked']} wake={agg['wake_text_present']} "
                f"persist->detect_ms={one('persist_to_detect_ms')} "
                f"safe->deliver_ms={one('safe_point_to_delivery_ms')} "
                f"proc->ack_ms={one('processed_to_ack_ms')} "
                f"empty/s={one('empty_polls_per_sec')}"
            )
    print(f"wrote {results_dir / 'adapters.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
