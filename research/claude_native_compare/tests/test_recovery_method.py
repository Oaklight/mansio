from __future__ import annotations

import json
from pathlib import Path

from research.claude_native_compare.recovery_method import (
    kill_methodology,
    parse_hybrid_claim,
    parse_task_root_claim,
    parse_transcript_claim,
    structured_native_claim_observation,
)
from research.claude_native_compare.run_recovery import _claim_observation


def _assistant_tool(path: Path, blocks: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"type": "assistant", "message": {"id": "m1", "model": "muse-spark-bf16", "content": blocks}}
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_task_root_and_transcript_structured_claim_detection(tmp_path: Path) -> None:
    root = tmp_path / "tasks"
    root.mkdir()
    (root / "1.json").write_text(
        json.dumps(
            {
                "id": "1",
                "subject": "R1_recovery_probe: verify OpenAI Swarm",
                "status": "in_progress",
                "owner": None,
            }
        ),
        encoding="utf-8",
    )
    assert parse_task_root_claim(root)["observed"] is True
    (root / "2.json").write_text(
        json.dumps({"id": "2", "subject": "R1_recovery_probe", "status": "pending"}),
        encoding="utf-8",
    )
    root2 = tmp_path / "tasks_pending"
    root2.mkdir()
    (root2 / "2.json").write_text(
        json.dumps({"id": "2", "subject": "R1_recovery_probe", "status": "pending"}),
        encoding="utf-8",
    )
    assert parse_task_root_claim(root2)["observed"] is False

    transcript = tmp_path / "session.jsonl"
    _assistant_tool(
        transcript,
        [
            {
                "type": "tool_use",
                "id": "t1",
                "name": "TaskUpdate",
                "input": {
                    "taskId": "R1_recovery_probe",
                    "subject": "R1_recovery_probe",
                    "status": "in_progress",
                },
            }
        ],
    )
    assert parse_transcript_claim(transcript)["observed"] is True


def test_structured_task_words_recovery_r1_do_not_match_without_exact_task_id(tmp_path: Path) -> None:
    root = tmp_path / "tasks"
    root.mkdir()
    (root / "x.json").write_text(
        json.dumps(
            {
                "id": "other-task",
                "subject": "Database recovery notes for r1 study",
                "status": "in_progress",
                "owner": "someone",
            }
        ),
        encoding="utf-8",
    )
    assert parse_task_root_claim(root)["observed"] is False
    transcript = tmp_path / "session.jsonl"
    _assistant_tool(
        transcript,
        [
            {
                "type": "tool_use",
                "id": "t2",
                "name": "TaskUpdate",
                "input": {
                    "taskId": "other-task",
                    "subject": "database recovery r1 unrelated",
                    "status": "in_progress",
                },
            },
            {
                "type": "tool_use",
                "id": "t3",
                "name": "TaskCreate",
                "input": {
                    "subject": "recovery task unrelated",
                    "description": "r1 planning notes",
                },
            },
        ],
    )
    assert parse_transcript_claim(transcript)["observed"] is False


def test_transcript_plain_text_mention_does_not_count_as_claim(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    _assistant_tool(
        transcript,
        [{"type": "text", "text": "R1_recovery_probe is in_progress per prompt"}],
    )
    assert parse_transcript_claim(transcript)["observed"] is False
    user_row = {
        "type": "user",
        "message": {"content": "R1_recovery_probe in_progress"},
    }
    transcript.write_text(json.dumps(user_row) + "\n", encoding="utf-8")
    assert parse_transcript_claim(transcript)["observed"] is False


def test_hybrid_claim_observation_requires_exact_task_and_owner(tmp_path: Path) -> None:
    events = tmp_path / "hybrid_events.jsonl"
    events.write_text(
        "\n".join(
            [
                json.dumps({"op": "claim", "task_id": "other", "owner": "hybrid-alpha"}),
                json.dumps({"op": "claim", "task_id": "R1_recovery_probe", "owner": "hybrid-alpha"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    result = parse_hybrid_claim(events)
    assert result["observed"] is True
    assert result["evidence"][0]["owner"] == "hybrid-alpha"
    assert structured_native_claim_observation(
        arm="C", hybrid_events_path=events
    )["observed"] is True


def test_claim_observation_wrapper_uses_structured_paths(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "research.claude_native_compare.run_recovery.transcript_path",
        lambda work_dir, session_id: tmp_path / "missing.jsonl",
    )
    run_dir = tmp_path / "run"
    (run_dir / "work").mkdir(parents=True)
    session_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    task_dir = home / ".claude" / "tasks" / f"session-{session_id[:8]}"
    task_dir.mkdir(parents=True)
    (task_dir / "t.json").write_text(
        json.dumps({"subject": "R1_recovery_probe", "status": "in_progress"}),
        encoding="utf-8",
    )
    obs = _claim_observation(run_dir, "A", session_id)
    assert obs["observed"] is True
    assert obs["source"] == "task_files"


def test_kill_methodology_probe_validity_and_resume_asymmetry() -> None:
    valid = kill_methodology(
        claimed=True,
        kill_phase="during_initial_native_turn",
        resume_mode="same_session_resume",
    )
    assert valid["kill_reason"] == "claim_observed"
    assert valid["probe_valid"] is True
    assert valid["session_continuity"] is True
    fallback = kill_methodology(
        claimed=False,
        kill_phase="during_initial_native_turn",
        resume_mode="same_session_resume",
    )
    assert fallback["kill_reason"] == "fallback_no_claim_observed"
    assert fallback["probe_valid"] is False
    assert fallback["probe_validity_limitations"]
    b = kill_methodology(
        claimed=True,
        kill_phase="after_claim_before_model_call",
        resume_mode="new_worker_process_fresh_session",
    )
    assert b["probe_valid"] is True
    assert b["session_continuity"] is False
    budget = kill_methodology(
        claimed=False,
        budget_exceeded_before_kill=True,
        kill_phase="during_initial_native_turn",
        resume_mode="same_session_resume",
        attempted_resume=False,
    )
    assert budget["kill_reason"] == "budget_exceeded_before_claim"
    assert budget["probe_valid"] is False
    assert budget["attempted_resume"] is False


def test_evidence_contract_malformed_types_and_required_fields() -> None:
    from research.claude_native_compare.evidence_contract import validate_evidence

    good = {
        "task_id": "T1_durable_workflows",
        "kind": "literature",
        "project": "P1",
        "summary": "s",
        "findings": [
            {
                "source_title": "r",
                "url": "https://github.com/example/repo",
                "date_text": "unverified",
                "claim": "c",
                "relevance": "rel",
                "accessed": "2026-12-21",
            }
        ],
        "repositories": [
            {
                "repo": "example/repo",
                "url": "https://github.com/example/repo",
                "commit": "a" * 40,
                "ref": "main",
                "source_paths": ["README.md"],
                "execution_model": "m",
                "durable_state": "d",
                "claim_lease_ack": "c",
                "agent_membership": "a",
                "dynamic_delegation": "d",
                "dependency_graph": "g",
                "crash_recovery": "r",
                "multi_host_topology": "t",
                "agent_communication": "c",
                "gaps": [],
            }
        ],
        "notes_markdown": "notes",
        "messages": [],
        "subtasks": [],
    }
    assert validate_evidence("literature", good, expected_task_id="T1_durable_workflows") == []
    missing_accessed = json.loads(json.dumps(good))
    del missing_accessed["findings"][0]["accessed"]
    assert any("accessed" in e for e in validate_evidence("literature", missing_accessed))
    bad_repo_url = json.loads(json.dumps(good))
    bad_repo_url["repositories"][0]["url"] = "ftp://example.com/repo"
    assert any("url" in e for e in validate_evidence("literature", bad_repo_url))
    # Malformed container types must not crash the validator.
    unhashable_id = json.loads(json.dumps(good))
    unhashable_id["task_id"] = ["T1_durable_workflows"]
    errors = validate_evidence("literature", unhashable_id)
    assert any("missing task_id" in e for e in errors)
    unhashable_recipient = json.loads(json.dumps(good))
    unhashable_recipient["messages"] = [{"recipient": ["alpha"], "text": "hi"}]
    errors = validate_evidence("literature", unhashable_recipient)
    assert any("recipient" in e for e in errors)
