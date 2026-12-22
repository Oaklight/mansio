from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.mailbox import Mailbox

from research.background.swarm import (
    AGENTS,
    BOARD,
    COORDINATOR,
    OBJECTIVE_ID,
    _safe_filename,
    export_run,
    log_event,
    now_ms,
    run_worker,
    task_body,
    validate_result,
)


def _worker_args(tmp_path: Path, agent: str) -> argparse.Namespace:
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    return argparse.Namespace(
        agent=agent,
        db=str(run_dir / "swarm.db"),
        cas_root=str(run_dir / "cas"),
        events=str(run_dir / "events.jsonl"),
        calls_dir=str(run_dir / "calls"),
        lease_ms=10_000,
        model="fake-model",
        claude_bin="claude",
        max_turns=4,
        max_budget_usd=0.01,
        call_timeout_s=5.0,
        worker_timeout_s=5.0,
        poll_s=0.01,
        parse_retries=1,
    )


def _fake_result(kind: str, task_id: str) -> dict:
    if kind == "objective":
        return {
            "summary": "decompose",
            "subtasks": [
                {
                    "task_id": "lit-a",
                    "kind": "literature",
                    "title": "A",
                    "prompt": "Inspect github.com/a/a and cite the actual source path.",
                    "dependencies": [],
                },
                {
                    "task_id": "lit-b",
                    "kind": "literature",
                    "title": "B",
                    "prompt": "Inspect github.com/b/b and cite the actual source path.",
                    "dependencies": [],
                },
                {
                    "task_id": "synthesis",
                    "kind": "synthesis",
                    "title": "S",
                    "prompt": "Aggregate evidence into a cited review.",
                    "dependencies": ["lit-a", "lit-b"],
                },
            ],
            "messages": [{"recipient": "coordinator", "text": "decomposed"}],
        }
    if kind == "literature":
        return {
            "task_id": task_id,
            "kind": "literature",
            "summary": f"evidence for {task_id}",
            "findings": [
                {
                    "source_title": "repo",
                    "url": "https://github.com/example/repo/blob/abc/README.md",
                    "date_text": "unverified",
                    "claim": "fetched source claim",
                    "relevance": "durable coordination",
                    "accessed": "2026-12-21",
                }
            ],
            "repositories": [{"repo": "example/repo"}],
            "notes_markdown": f"notes {task_id}",
            "subtasks": [],
            "messages": [
                {"recipient": "coordinator", "text": f"evidence {task_id}"},
                {"recipient": "worker-2", "text": f"peer note {task_id}"},
            ],
        }
    return {
        "task_id": task_id,
        "kind": "synthesis",
        "summary": "final",
        "report_markdown": "# Review\n\n" + ("Supported claim. " * 40),
        "messages": [{"recipient": "coordinator", "text": "done"}],
    }


def _fake_call(prompt: str, *, agent_id: str, task_id: str, attempt: int) -> dict:
    if "Decompose the objective" in prompt:
        kind = "objective"
    elif "Dependency evidence:" in prompt:
        kind = "synthesis"
    else:
        kind = "literature"
    payload = _fake_result(kind, task_id)
    return {
        "raw_path": "",
        "returncode": 0,
        "timed_out": False,
        "wall_ms": 1.0,
        "parsed": {},
        "result_text": json.dumps(payload),
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "model_usage": {"fake-model": {}},
        "cost_usd": 0.001,
        "is_error": False,
        "subtype": "success",
        "num_turns": 1,
        "requested_model": "fake-model",
    }


def test_swarm_dependencies_artifacts_messages_and_ack(tmp_path: Path) -> None:
    args = _worker_args(tmp_path, "worker-1")
    db = Path(args.db)
    mailbox = Mailbox(db)
    cas = LocalCas(args.cas_root, db_path=db)
    mailbox.enqueue(
        BOARD,
        task_body(
            {
                "task_id": OBJECTIVE_ID,
                "kind": "objective",
                "title": "objective",
                "prompt": "research objective",
                "dependencies": [],
                "parent": None,
            }
        ),
        sender=COORDINATOR,
        message_id=OBJECTIVE_ID,
    )
    log_event(Path(args.events), {"op": "enqueue", "task_id": OBJECTIVE_ID})
    mailbox.close()

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(run_worker, _worker_args(tmp_path, agent), claude_call=_fake_call)
            for agent in AGENTS
        ]
        assert [f.result() for f in futures] == [0, 0, 0]

    mailbox = Mailbox(db)
    tasks = {m.id: m for m in mailbox.list_messages(recipient=BOARD)}
    assert set(tasks) == {"objective", "lit-a", "lit-b", "synthesis"}
    assert all(m.status == "acked" for m in tasks.values())
    assert tasks["synthesis"].claim_owner is not None
    events = [
        json.loads(line)
        for line in Path(args.events).read_text(encoding="utf-8").splitlines()
    ]
    ops = [event["op"] for event in events]
    assert ops.count("claim") == 4
    assert ops.count("ack") == 4
    assert ops.count("renew") == 4
    assert ops.count("task_decompose") >= 1
    assert ops.count("message_send") >= 4
    summary = export_run(Path(args.db).parent, tmp_path / "out")
    assert summary["checks"]["all_tasks_acked"] is True
    assert summary["model_calls"] == 4
    assert summary["model_cost_usd"] == 0.004
    summary_path = tmp_path / "out" / "run_summary.json"
    summary["config"] = {"wall_s": 12.5, "preserved": True}
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    reexported = export_run(Path(args.db).parent, tmp_path / "out")
    assert reexported["config"] == {"wall_s": 12.5, "preserved": True}
    # Synthesis could only be claimed after both literature tasks were acked.
    claim_order = [
        event["task_id"] for event in events if event["op"] == "claim"
    ]
    assert claim_order.index("synthesis") > max(
        claim_order.index("lit-a"), claim_order.index("lit-b")
    )
    cas = LocalCas(args.cas_root, db_path=db)
    for task in tasks.values():
        result = json.loads(task.result or "{}")
        assert result["status"] == "ok"
        ref = ArtifactRef.from_json(result["artifact"])
        raw = cas.resolve(ref, caller="auditor")
        assert raw
    inbox = mailbox.list_messages(recipient="agents/coordinator")
    assert len(inbox) >= 4
    mailbox.close()
    assert now_ms() > 0


def test_followup_subtask_validation_and_safe_export_filenames() -> None:
    base = _fake_result("literature", "lit-a")
    bad = dict(base)
    bad["subtasks"] = [
        {
            "task_id": "../escape",
            "kind": "literature",
            "title": "bad",
            "prompt": "Inspect a repository and verify the source path.",
            "dependencies": [],
        }
    ]
    assert any("invalid subtask id" in error for error in validate_result("literature", bad))
    good = dict(base)
    good["subtasks"] = [
        {
            "task_id": "follow-up-check",
            "kind": "literature",
            "title": "follow-up",
            "prompt": "Verify one primary source path at the pinned commit.",
            "dependencies": [],
        }
    ]
    assert validate_result("literature", good) == []
    assert _safe_filename("../x/y") == ".._x_y"
    assert _safe_filename("..") == "task"
