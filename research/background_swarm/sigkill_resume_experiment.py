"""Bounded SIGKILL/lease-reclaim experiment for the background-swarm adapter.

This is a deterministic scripted-handler crash test (no model calls): a worker
process is SIGKILLed while holding a claim, its lease expires, and a fresh OS
process reclaims the same task and ACKs attempt 2.  The runner records raw
events and a summary for audit reproducibility.  It makes no distributed or
multi-host claim.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .adapter import collect_reports, publish_task
from .model_experiment import _git_source, _sha256_file, _worker_env
from .protocol import EVENT_FIELDS, read_events

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HANDLER_SOURCE = """import os
import time
from pathlib import Path

from research.background_swarm.handlers import HandlerOutcome


def factory(agent_id, collector_id, peers, mode):
    def handler(request):
        if not os.environ.get("SWARM_TEST_FAST"):
            Path(os.environ["SWARM_TEST_READY"]).write_text("ready", encoding="utf-8")
            time.sleep(30)
        return HandlerOutcome(
            report_text="recovered-after-sigkill",
            artifact=b'{"value": 1, "recovered": true}',
            outcome="completed",
        )

    return handler
"""


def run_sigkill_resume_experiment(
    outdir: str | os.PathLike[str],
    *,
    lease_ms: int = 1200,
    timeout: float = 30.0,
) -> dict[str, Any]:
    from mansio_v1.mailbox import Mailbox

    out_path = Path(outdir).resolve()
    if out_path.exists():
        raise FileExistsError(f"output directory already exists: {out_path}")
    out_path.mkdir(parents=True)
    db = out_path / "mansio.db"
    cas = out_path / "cas"
    events_path = out_path / "events.jsonl"
    ready = out_path / "ready"
    handler_path = out_path / "crash_handler.py"
    handler_path.write_text(_HANDLER_SOURCE, encoding="utf-8")
    source_at_start = _git_source()

    with Mailbox(db) as mailbox:
        publish_task(
            mailbox,
            task_id="sigkill-task",
            recipient="agent-1",
            objective="Complete task and recover after SIGKILL before ACK",
            events_path=events_path,
        )
    env = _worker_env()

    def spawn(extra_env: dict[str, str], *extra_args: str) -> subprocess.Popen[bytes]:
        child_env = env.copy()
        child_env.update(extra_env)
        cmd = [
            sys.executable,
            "-m",
            "research.background_swarm.cli",
            "run-agent",
            "--agent-id",
            "agent-1",
            "--db",
            str(db),
            "--cas-root",
            str(cas),
            "--peers",
            "agent-1",
            "--events",
            str(events_path),
            "--handler",
            f"{handler_path}:factory",
            "--lease-ms",
            str(lease_ms),
            "--poll-interval",
            "0.02",
            *extra_args,
        ]
        return subprocess.Popen(
            cmd,
            cwd=str(_REPO_ROOT),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    first = spawn({"SWARM_TEST_READY": str(ready)})
    deadline = time.monotonic() + timeout
    while not ready.exists() and time.monotonic() < deadline:
        if first.poll() is not None:
            raise RuntimeError(
                "first worker exited early: " + first.stdout.read().decode(errors="replace")
            )
        time.sleep(0.02)
    if not ready.exists():
        first.kill()
        raise RuntimeError("first worker did not reach handler")
    first_pid = first.pid
    first.send_signal(signal.SIGKILL)
    first.wait(timeout=5.0)
    first_returncode = first.returncode
    if first_returncode != -signal.SIGKILL:
        raise RuntimeError(f"unexpected first returncode: {first_returncode}")
    time.sleep(lease_ms / 1000.0 + 0.4)
    second = spawn({"SWARM_TEST_FAST": "1"}, "--max-turns", "1")
    second_output, _ = second.communicate(timeout=timeout)
    second_pid = second.pid
    second_returncode = second.returncode
    collection = collect_reports(db, cas)
    events = read_events(events_path)
    claims = [
        {
            "agent_id": event.get("agent_id"),
            "pid": event.get("pid"),
            "owner": event.get("owner"),
            "message_id": event.get("message_id"),
            "task_id": event.get("task_id"),
            "recipient": event.get("recipient"),
            "fence": event.get("fence"),
            "revision": event.get("revision"),
            "attempt": event.get("attempt"),
            "lease_until_ms": event.get("lease_until_ms"),
            "ts_ms": event.get("ts_ms"),
        }
        for event in events
        if event.get("op") == "claim"
    ]
    acks = [
        {
            "agent_id": event.get("agent_id"),
            "pid": event.get("pid"),
            "owner": event.get("owner"),
            "message_id": event.get("message_id"),
            "task_id": event.get("task_id"),
            "fence": event.get("fence"),
            "revision": event.get("revision"),
            "attempt": event.get("attempt"),
            "artifact_digest": event.get("artifact_digest"),
            "ts_ms": event.get("ts_ms"),
        }
        for event in events
        if event.get("op") == "ack"
    ]
    releases = [
        {"agent_id": event.get("agent_id"), "message_id": event.get("message_id"),
         "outcome": event.get("outcome"), "requeued": event.get("requeued"),
         "dead": event.get("dead"), "ts_ms": event.get("ts_ms")}
        for event in events
        if event.get("op") == "release"
    ]
    errors = [event for event in events if event.get("op") == "error"]
    missing_fields = [
        index
        for index, event in enumerate(events)
        if any(field not in event for field in EVENT_FIELDS)
    ]
    reports = collection.get("reports", [])
    ok = bool(
        collection.get("ok") is True
        and collection.get("report_count") == 1
        and reports and reports[0].get("report_text") == "recovered-after-sigkill"
        and len(claims) >= 2
        and claims[-1].get("attempt") == 2
        and claims[-1].get("pid") == second_pid
        and len(acks) == 1
        and acks[0].get("attempt") == 2
        and acks[0].get("pid") == second_pid
        and second_returncode == 0
        and not errors
        and not missing_fields
    )
    summary = {
        "ok": ok,
        "mode": "sigkill-resume-scripted",
        "host": os.uname().nodename,
        "source_at_start": source_at_start,
        "labels": {
            "handler": "deterministic scripted handler (no model calls)",
            "crash": "harness sends SIGKILL to worker holding claim before ACK",
            "recovery": "lease expires; fresh OS process reclaims and ACKs attempt 2",
        },
        "lease_ms": lease_ms,
        "first_process": {"pid": first_pid, "returncode": first_returncode,
                          "signal": "SIGKILL"},
        "second_process": {"pid": second_pid, "returncode": second_returncode,
                           "stdout": second_output.decode(errors="replace").strip()},
        "claims": claims,
        "acks": acks,
        "releases": releases,
        "error_count": len(errors),
        "missing_event_fields": missing_fields,
        "event_count": len(events),
        "events_sha256": _sha256_file(events_path),
        "collection": {
            "ok": collection.get("ok"),
            "report_count": collection.get("report_count"),
            "report_text": reports[0].get("report_text") if reports else None,
            "artifact_json": reports[0].get("artifact_json") if reports else None,
            "unacked_task_ids": collection.get("unacked_task_ids"),
            "artifact_errors": collection.get("artifact_errors"),
            "parse_errors": collection.get("parse_errors"),
        },
    }
    (out_path / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--lease-ms", type=int, default=1200)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)
    result = run_sigkill_resume_experiment(
        args.outdir, lease_ms=args.lease_ms, timeout=args.timeout
    )
    print(json.dumps({k: result[k] for k in ("ok", "event_count", "events_sha256")},
                     indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
