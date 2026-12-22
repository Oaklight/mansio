"""End-to-end and dependency-gating tests for the background-swarm adapter."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mansio_v1.mailbox import Mailbox

from research.background_swarm.adapter import (
    SwarmWorker,
    collect_reports,
    publish_task,
)
from research.background_swarm.experiment import run_bounded_experiment
from research.background_swarm.handlers import HandlerOutcome, StaticHandler
from research.background_swarm.protocol import EVENT_FIELDS, read_events

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _assert_event_schema(events: list[dict]) -> None:
    assert events
    for event in events:
        for field in EVENT_FIELDS:
            assert field in event, (field, event)
        assert isinstance(event["dependencies"], list)
        assert isinstance(event["ts_ms"], int)
        assert isinstance(event["pid"], int)
        assert event["op"]


def test_static_and_self_organizing_bounded_experiment(tmp_path: Path) -> None:
    result = run_bounded_experiment(
        tmp_path / "bounded", mode="both", agents=3, timeout=25.0
    )
    static = result["static"]
    self_org = result["self-organizing"]
    assert static["ok"] is True, static
    assert self_org["ok"] is True, self_org

    # Real separate OS processes processed work in each mode.
    for summary in (static, self_org):
        assert len(summary["distinct_worker_pids"]) == 3
        assert all(row["returncode"] == 0 for row in summary["worker_processes"])
        assert all(len(pids) >= 1 for pids in summary["agent_pids"].values())
        assert summary["collection"]["ok"] is True
        assert summary["report_count"] == len(summary["expected_task_ids"])
        events = read_events(summary["events_path"])
        _assert_event_schema(events)
        assert not [event for event in events if event["op"] == "error"]

    # Static decomposition: controller published every task; no worker created work.
    assert static["controller_enqueued_task_ids"] == [
        "leaf-0",
        "leaf-1",
        "synth-0",
    ]
    assert static["task_decompose_count"] == 0
    assert static["agent_created_task_ids"] == []
    static_reports = {
        report["task_id"]: report for report in static["collection"]["reports"]
    }
    assert static_reports["synth-0"]["artifact_json"]["sum"] == 30

    # Self-organization: controller published only the root; a worker emitted
    # subtasks and dependencies.
    assert self_org["controller_enqueued_task_ids"] == ["root-0"]
    assert self_org["task_decompose_count"] == 1
    assert self_org["agent_created_task_ids"] == [
        "root-0.leaf0",
        "root-0.leaf1",
        "root-0.synth",
    ]
    self_events = read_events(self_org["events_path"])
    decompose = next(
        event for event in self_events if event["op"] == "task_decompose"
    )
    assert decompose["task_id"] == "root-0"
    assert decompose["agent_id"] == "agent-1"
    subtasks = {item["task_id"]: item for item in decompose["subtasks"]}
    assert subtasks["root-0.synth"]["dependencies"] == [
        "root-0.leaf0",
        "root-0.leaf1",
    ]
    # The dependency-gated synthesis task was claimed only after both leaves
    # were acknowledged.
    leaf_ack_indexes = [
        index
        for index, event in enumerate(self_events)
        if event["op"] == "ack"
        and event["task_id"] in {"root-0.leaf0", "root-0.leaf1"}
    ]
    synth_claim_indexes = [
        index
        for index, event in enumerate(self_events)
        if event["op"] == "claim" and event["task_id"] == "root-0.synth"
    ]
    assert len(leaf_ack_indexes) == 2
    assert len(synth_claim_indexes) == 1
    assert synth_claim_indexes[0] > max(leaf_ack_indexes)
    self_reports = {
        report["task_id"]: report for report in self_org["collection"]["reports"]
    }
    assert self_reports["root-0.synth"]["artifact_json"]["sum"] == 21
    assert any(
        event["op"] == "message_send" and event.get("kind") == "message"
        for event in self_events
    )


def test_dependency_gating_skips_blocked_task_until_ack(tmp_path: Path) -> None:
    db = tmp_path / "mansio.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    with Mailbox(db) as mailbox:
        # Publish the dependent task first to prove FIFO order does not bypass
        # dependency gating.
        publish_task(
            mailbox,
            task_id="synth-0",
            recipient="agent-1",
            objective="Synthesize leaf",
            dependencies=("leaf-0",),
            payload={"synthesize": True},
            events_path=events,
        )
        publish_task(
            mailbox,
            task_id="leaf-0",
            recipient="agent-1",
            objective="Complete leaf",
            payload={"work": 5},
            events_path=events,
        )
    with SwarmWorker(
        "agent-1",
        db,
        cas,
        StaticHandler(),
        team=["agent-1"],
        events_path=events,
        lease_ms=5_000,
        mode="static",
    ) as worker:
        first = worker.poll_once()
        assert first.status == "acked"
        assert first.task_id == "leaf-0"
        second = worker.poll_once()
        assert second.status == "acked"
        assert second.task_id == "synth-0"
        assert worker.poll_once().status == "idle"
    collection = collect_reports(db, cas)
    assert collection["ok"] is True
    reports = {report["task_id"]: report for report in collection["reports"]}
    assert reports["leaf-0"]["artifact_json"]["value"] == 5
    assert reports["synth-0"]["artifact_json"]["sum"] == 5
    events_list = read_events(events)
    _assert_event_schema(events_list)
    claims = [event for event in events_list if event["op"] == "claim"]
    assert [event["task_id"] for event in claims] == ["leaf-0", "synth-0"]
    assert claims[1]["dependencies"] == ["leaf-0"]


def test_model_usage_and_cost_logged_from_handler_outcome(tmp_path: Path) -> None:
    db = tmp_path / "mansio.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"

    def handler(request):
        return HandlerOutcome(
            report_text="model result",
            artifact=b'{"value":7}',
            model="test-model",
            tokens=321,
            cost_usd=0.0123,
            wall_ms=42,
            outcome="completed",
        )

    with Mailbox(db) as mailbox:
        publish_task(
            mailbox,
            task_id="model-task",
            recipient="agent-1",
            objective="Run model",
            events_path=events,
        )
    with SwarmWorker(
        "agent-1", db, cas, handler, team=["agent-1"], events_path=events
    ) as worker:
        turn = worker.poll_once()
    assert turn.status == "acked"
    events_list = read_events(events)
    _assert_event_schema(events_list)
    model_events = [event for event in events_list if event["op"] == "model_call"]
    assert len(model_events) == 1
    model_event = model_events[0]
    assert model_event["model"] == "test-model"
    assert model_event["tokens"] == 321
    assert model_event["cost_usd"] == 0.0123
    assert model_event["wall_ms"] == 42
    assert model_event["task_id"] == "model-task"
    ack_event = next(event for event in events_list if event["op"] == "ack")
    assert ack_event["model"] == "test-model"
    assert ack_event["tokens"] == 321
    assert ack_event["cost_usd"] == 0.0123


def test_cli_publish_run_agent_and_collect(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    cas = tmp_path / "cli-cas"
    events = tmp_path / "cli-events.jsonl"
    out = tmp_path / "collect.json"
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_REPO_ROOT), str(_REPO_ROOT / "src")]
        + ([existing] if existing else [])
    )

    def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "research.background_swarm.cli", *args],
            cwd=str(_REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    publish = run_cli(
        "publish",
        "--db",
        str(db),
        "--task-id",
        "cli-task",
        "--recipient",
        "agent-1",
        "--objective",
        "CLI task",
        "--payload",
        '{"work": 9}',
        "--events",
        str(events),
    )
    assert publish.returncode == 0, publish.stderr
    run_agent = run_cli(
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
        "static",
        "--max-turns",
        "1",
        "--poll-interval",
        "0",
        "--idle-exit-after",
        "1",
    )
    assert run_agent.returncode == 0, run_agent.stderr
    collect = run_cli(
        "collect",
        "--db",
        str(db),
        "--cas-root",
        str(cas),
        "--out",
        str(out),
    )
    assert collect.returncode == 0, collect.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["report_count"] == 1
    assert payload["reports"][0]["artifact_json"]["value"] == 9
    _assert_event_schema(read_events(events))
