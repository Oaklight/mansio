"""Shared-board self-claim and real-subprocess model-handler tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mansio_v1.mailbox import Mailbox

from research.background_swarm.adapter import collect_reports, publish_task
from research.background_swarm.experiment import run_bounded_experiment
from research.background_swarm.model_experiment import run_model_experiment
from research.background_swarm.protocol import EVENT_FIELDS, read_events

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_REPO_ROOT), str(_REPO_ROOT / "src")]
        + ([existing] if existing else [])
    )
    return env


def test_shared_board_static_self_claim_three_processes(tmp_path: Path) -> None:
    db = tmp_path / "board.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    stop = tmp_path / "stop"
    with Mailbox(db) as mailbox:
        for index in range(3):
            publish_task(
                mailbox,
                task_id=f"static-{index}",
                recipient="board",
                objective=f"Complete fixed static task {index}",
                payload={"task_kind": "literature", "work": index},
                mode="static",
                events_path=events,
            )
        # A static bounded run also proves the orthogonal static-orchestration
        # mode: controller publishes the entire fixed plan and workers never
        # emit task_decompose events.
        bounded = run_bounded_experiment(
            tmp_path / "bounded", mode="static", agents=3, timeout=20.0
        )["static"]
    assert bounded["ok"] is True
    assert bounded["controller_enqueued_task_ids"] == ["leaf-0", "leaf-1", "synth-0"]
    assert bounded["task_decompose_count"] == 0
    assert bounded["agent_created_task_ids"] == []

    procs = []
    for index in range(3):
        procs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "research.background_swarm.cli",
                    "run-agent",
                    "--agent-id",
                    f"agent-{index + 1}",
                    "--db",
                    str(db),
                    "--cas-root",
                    str(cas),
                    "--collector",
                    "collector",
                    "--peers",
                    "agent-1,agent-2,agent-3",
                    "--board-id",
                    "board",
                    "--events",
                    str(events),
                    "--mode",
                    "static",
                    "--handler",
                    "static",
                    "--lease-ms",
                    "5000",
                    "--poll-interval",
                    "0.01",
                    "--max-turns",
                    "1",
                    "--stop-file",
                    str(stop),
                ],
                cwd=str(_REPO_ROOT),
                env=_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        )
    outputs = [proc.communicate(timeout=20)[0].decode() for proc in procs]
    assert all(proc.returncode == 0 for proc in procs), outputs
    collection = collect_reports(db, cas)
    assert collection["ok"] is True
    assert sorted(task["task_id"] for task in collection["tasks"]) == [
        "static-0",
        "static-1",
        "static-2",
    ]
    event_list = read_events(events)
    claims = [event for event in event_list if event["op"] == "claim"]
    assert sorted(event["task_id"] for event in claims) == [
        "static-0",
        "static-1",
        "static-2",
    ]
    assert len({event["pid"] for event in claims}) == 3
    assert {event["agent_id"] for event in claims} == {
        "agent-1",
        "agent-2",
        "agent-3",
    }
    assert len({event["owner"] for event in claims}) == 3
    assert not [event for event in event_list if event["op"] == "task_decompose"]


def _write_fake_claude(path: Path) -> None:
    script = """#!/usr/bin/env python3
import json
import sys
import time

time.sleep(0.25)
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
if "Dependency evidence:" in prompt:
    result = {
        "task_id": "synthesis",
        "kind": "synthesis",
        "summary": "Synthesized evidence from all tasks.",
        "report_markdown": "# Fake synthesis\\n\\n| System | State |\\n|---|---|\\n| Example | Durable |\\n\\n" + ("Verified evidence. " * 30),
        "messages": [{"recipient": "collector", "text": "synthesis complete"}],
    }
elif "bounded model-authored decomposition" in prompt:
    result = {
        "summary": "Decomposed into four literature tasks and synthesis.",
        "subtasks": [
            {"task_id": "t1", "kind": "literature", "title": "Task 1", "prompt": "Research repository one and verify commit and source paths.", "dependencies": []},
            {"task_id": "t2", "kind": "literature", "title": "Task 2", "prompt": "Research repository two and verify commit and source paths.", "dependencies": []},
            {"task_id": "t3", "kind": "literature", "title": "Task 3", "prompt": "Research repository three and verify commit and source paths.", "dependencies": []},
            {"task_id": "t4", "kind": "literature", "title": "Task 4", "prompt": "Research repository four and verify commit and source paths.", "dependencies": []},
            {"task_id": "synthesis", "kind": "synthesis", "title": "Synthesis", "prompt": "Aggregate all acked evidence into a cited review.", "dependencies": ["t1", "t2", "t3", "t4"]},
        ],
        "messages": [{"recipient": "collector", "text": "objective decomposed"}],
    }
else:
    result = {
        "task_id": "literature",
        "kind": "literature",
        "summary": "Fake verified literature result.",
        "findings": [
            {"source_title": "Example", "url": "https://github.com/example/repo", "date_text": "2026-12-21", "claim": "Example claim", "relevance": "Relevant", "accessed": "2026-12-21"}
        ],
        "repositories": [
            {"repo": "example/repo", "url": "https://github.com/example/repo", "commit": "0" * 40, "ref": "main", "source_paths": ["README.md"]}
        ],
        "notes_markdown": "Fake notes",
        "subtasks": [],
        "messages": [{"recipient": "collector", "text": "task complete"}],
    }
out = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": json.dumps(result),
    "num_turns": 1,
    "usage": {"input_tokens": 100, "output_tokens": 20},
    "total_cost_usd": 0.001,
    "modelUsage": {"muse-spark-test": {"costUSD": 0.001}},
}
print(json.dumps(out))
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


def test_model_experiment_with_fake_claude_shared_board(tmp_path: Path) -> None:
    fake = tmp_path / "fake_claude.py"
    _write_fake_claude(fake)
    objective_file = tmp_path / "objective.md"
    objective_file.write_text(
        "# Objective\n\n" + ("Conduct a bounded open-ended literature survey. " * 5),
        encoding="utf-8",
    )
    outdir = tmp_path / "model-run"
    result = run_model_experiment(
        outdir,
        objective_file=objective_file,
        agents=3,
        timeout=30.0,
        lease_ms=5000,
        claude_bin=str(fake),
        model_max_turns=2,
        max_budget_usd=0.01,
        call_timeout_s=10.0,
        parse_retries=1,
        seed=7,
    )
    assert result["ok"] is True, result
    assert result["seed"] == 7
    assert result["decomposition_mode"] == "bounded-model-authored"
    assert (outdir.stat().st_mode & 0o777) == 0o700
    assert ((outdir / "run" / "events.jsonl").stat().st_mode & 0o777) == 0o600
    assert result["controller_enqueued_task_ids"] == ["objective"]
    assert result["task_decompose_count"] == 1
    assert sorted(result["agent_created_task_ids"]) == [
        "synthesis",
        "t1",
        "t2",
        "t3",
        "t4",
    ]
    assert result["dependency_gating_ok"] is True
    assert len(result["distinct_worker_pids"]) == 3
    assert set(result["distinct_worker_pids"]) == set(result["spawned_pids"])
    assert set(result["workers_with_model_calls"]) == {"agent-1", "agent-2", "agent-3"}
    assert all(count >= 1 for count in result["workers_with_model_calls"].values())
    assert result["model_call_count"] == 6
    assert result["raw_call_count"] == 6
    assert result["event_model_tokens"] == result["raw_total_tokens"]
    assert result["event_model_tokens"] == 720
    assert result["message_send_count"] >= 6
    assert result["report_path"] == "report.md"
    assert (outdir / "report.md").read_text(encoding="utf-8").startswith(
        "# Fake synthesis"
    )
    assert result["collection"]["unacked_task_ids"] == []
    events = read_events(outdir / "run" / "events.jsonl")
    for event in events:
        for field in EVENT_FIELDS:
            assert field in event
    acks = [event for event in events if event["op"] == "ack"]
    assert len(acks) == 6
    assert all(event["fence"] >= 1 and event["revision"] >= 1 for event in acks)
    assert all(event["attempt"] == 1 for event in acks)
    decompose = next(
        event for event in events if event["op"] == "task_decompose"
    )
    assert decompose["subtasks"][-1]["task_id"] == "synthesis"
    assert decompose["subtasks"][-1]["dependencies"] == ["t1", "t2", "t3", "t4"]


def test_collect_reports_accepts_binary_artifact(tmp_path: Path) -> None:
    import hashlib

    from research.background_swarm.adapter import SwarmWorker
    from research.background_swarm.handlers import HandlerOutcome

    db = tmp_path / "binary.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    payload = b"\x89PNG\r\n\x1a\n" + bytes(range(16))
    with Mailbox(db) as mailbox:
        publish_task(
            mailbox,
            task_id="binary-task",
            recipient="agent-1",
            objective="Publish a binary artifact",
            events_path=events,
        )

    def handler(_request):
        return HandlerOutcome(
            report_text="binary report",
            artifact=payload,
            artifact_media_type="image/png",
            outcome="completed",
        )

    with SwarmWorker(
        "agent-1",
        db,
        cas,
        handler,
        events_path=events,
        lease_ms=5000,
    ) as worker:
        turn = worker.poll_once()
        assert turn.status == "acked", turn

    collection = collect_reports(db, cas)
    assert collection["ok"] is True
    report = collection["reports"][0]
    assert report["artifact_error"] is None
    assert report["artifact_content"] is None
    assert report["artifact_json"] is None
    assert report["artifact_digest"] == "sha256:" + hashlib.sha256(payload).hexdigest()


def test_bounded_experiment_rejects_agents_other_than_three(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(ValueError, match="exactly 3 agent processes"):
        run_bounded_experiment(tmp_path / "agents4", mode="static", agents=4, timeout=5.0)


def _write_recovery_fake_claude(path: Path, marker: Path) -> None:
    script = f"""#!/usr/bin/env python3
import json
import sys
import time
from pathlib import Path

marker = Path({str(marker)!r})
if not marker.exists():
    marker.write_text("first-call-started", encoding="utf-8")
    time.sleep(30)
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
assert "Mansio durable-coordination" in prompt
result = {{
    "task_id": "recovery-live",
    "kind": "literature",
    "summary": "Fake recovered literature result.",
    "findings": [
        {{"source_title": "Fake", "url": "https://github.com/example/repo",
          "date_text": "2026-12-21", "claim": "Fake claim",
          "relevance": "Recovery test", "accessed": "2026-12-21"}}
    ],
    "repositories": [
        {{"repo": "example/repo", "url": "https://github.com/example/repo",
          "commit": "0" * 40, "ref": "main", "source_paths": ["README.md"]}}
    ],
    "notes_markdown": "Fake recovery notes",
    "subtasks": [],
    "messages": [{{"recipient": "collector", "text": "recovered"}}],
}}
out = {{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": json.dumps(result),
    "num_turns": 1,
    "usage": {{"input_tokens": 100, "output_tokens": 20}},
    "total_cost_usd": 0.001,
    "modelUsage": {{"muse-spark-test": {{"costUSD": 0.001}}}},
}}
print(json.dumps(out))
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


def test_model_recovery_sigkill_reclaim_with_fake_claude(tmp_path: Path) -> None:
    from research.background_swarm.model_recovery_experiment import (
        run_model_recovery_experiment,
    )

    fake = tmp_path / "slow_claude.py"
    marker = tmp_path / "first-call.started"
    _write_recovery_fake_claude(fake, marker)
    task_file = tmp_path / "task.md"
    task_file.write_text(
        "# Recovery task\n\n" + ("Verify one repository and return evidence. " * 5),
        encoding="utf-8",
    )
    result = run_model_recovery_experiment(
        tmp_path / "recovery",
        task_file=task_file,
        lease_ms=600,
        timeout=20.0,
        claude_bin=str(fake),
        model_max_turns=2,
        max_budget_usd=0.01,
        call_timeout_s=10.0,
        parse_retries=1,
    )
    assert result["ok"] is True, result
    assert result["first_worker"]["returncode"] == -9
    assert result["first_worker"]["in_flight_model_call_observed"] is True
    assert marker.exists()
    assert [claim["attempt"] for claim in result["claims"]] == [1, 2]
    assert [claim["fence"] for claim in result["claims"]] == [1, 2]
    assert len(result["acks"]) == 1
    assert result["acks"][0]["attempt"] == 2
    assert result["unknown_cost"] is True
    assert result["error_event_count"] == 0
    assert result["stale_fence_event_count"] == 0
    assert len(result["distinct_worker_pids"]) == 3
    assert result["collection"]["ok"] is True
    assert "recovery-live" in result["artifact_exports"]
    assert (tmp_path / "recovery").stat().st_mode & 0o777 == 0o700
