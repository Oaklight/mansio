"""Additional crash/restart lease-reclaim test for the background-swarm adapter."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from mansio_v1.mailbox import Mailbox

from research.background_swarm.adapter import collect_reports, publish_task
from research.background_swarm.protocol import EVENT_FIELDS, read_events

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_sigkill_before_ack_reclaimed_after_lease_expiry(tmp_path: Path) -> None:
    db = tmp_path / "mansio.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    ready = tmp_path / "ready"
    module_path = tmp_path / "crash_handler.py"
    module_path.write_text(
        "\n".join(
            [
                "import os",
                "import time",
                "from pathlib import Path",
                "from research.background_swarm.handlers import HandlerOutcome",
                "",
                "def factory(agent_id, collector_id, peers, mode):",
                "    def handler(request):",
                "        if not os.environ.get('SWARM_TEST_FAST'):",
                "            Path(os.environ['SWARM_TEST_READY']).write_text('ready', encoding='utf-8')",
                "            time.sleep(30)",
                "        return HandlerOutcome(",
                "            report_text='recovered',",
                "            artifact=b'{\"value\": 1}',",
                "            outcome='completed',",
                "        )",
                "    return handler",
                "",
            ]
        ),
        encoding="utf-8",
    )
    with Mailbox(db) as mailbox:
        publish_task(
            mailbox,
            task_id="crash-task",
            recipient="agent-1",
            objective="Run and recover after SIGKILL",
            events_path=events,
        )
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_REPO_ROOT), str(_REPO_ROOT / "src")]
        + ([existing] if existing else [])
    )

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
            str(events),
            "--handler",
            f"{module_path}:factory",
            "--lease-ms",
            "700",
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
    deadline = time.monotonic() + 10.0
    while not ready.exists() and time.monotonic() < deadline:
        if first.poll() is not None:
            raise AssertionError(
                f"first worker exited early: {first.stdout.read().decode()}"
            )
        time.sleep(0.02)
    assert ready.exists(), "first worker did not reach handler"
    first.send_signal(signal.SIGKILL)
    first.wait(timeout=5)
    assert first.returncode == -signal.SIGKILL
    # Let the 700 ms claim lease expire, then a fresh process reclaims the row.
    time.sleep(0.9)
    second = spawn({"SWARM_TEST_FAST": "1"}, "--max-turns", "1")
    output, _ = second.communicate(timeout=10)
    assert second.returncode == 0, output.decode()

    collection = collect_reports(db, cas)
    assert collection["ok"] is True
    assert collection["report_count"] == 1
    assert collection["reports"][0]["task_id"] == "crash-task"
    assert collection["reports"][0]["report_text"] == "recovered"
    assert collection["reports"][0]["artifact_json"]["value"] == 1
    events_list = read_events(events)
    for event in events_list:
        for field in EVENT_FIELDS:
            assert field in event, (field, event)
    claims = [
        event for event in events_list if event["op"] == "claim"
    ]
    acks = [event for event in events_list if event["op"] == "ack"]
    assert len(claims) >= 2
    assert claims[-1]["attempt"] == 2
    assert len(acks) == 1
    assert acks[0]["task_id"] == "crash-task"
    assert not [event for event in events_list if event["op"] == "error"]


def test_sigkill_resume_experiment_records_attempt2(tmp_path: Path) -> None:
    from research.background_swarm.sigkill_resume_experiment import (
        run_sigkill_resume_experiment,
    )

    summary = run_sigkill_resume_experiment(
        tmp_path / "sigkill", lease_ms=300, timeout=15.0
    )
    assert summary["ok"] is True
    assert summary["first_process"]["returncode"] == -signal.SIGKILL
    assert summary["second_process"]["returncode"] == 0
    assert [claim["attempt"] for claim in summary["claims"]] == [1, 2]
    assert summary["claims"][-1]["fence"] == 2
    assert summary["acks"][0]["attempt"] == 2
    assert summary["releases"][0]["outcome"] == "expired_recovered"
    assert summary["collection"]["report_text"] == "recovered-after-sigkill"
    assert summary["error_count"] == 0
    assert summary["missing_event_fields"] == []
