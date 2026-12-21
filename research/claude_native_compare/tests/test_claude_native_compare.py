from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from research.background.swarm import _transcript_message_models
from research.claude_native_compare.common import (
    collect_native_metrics,
    common_rules,
    slug_for_workdir,
    transcript_path,
)
from research.claude_native_compare.hybrid_cli import main as hybrid_main
from research.claude_native_compare.redact import redact_tree
from research.claude_native_compare.workload import TASKS


def test_native_metrics_dedupe_duplicate_assistant_events(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    session_id = "11111111-2222-3333-4444-555555555555"
    path = transcript_path(work, session_id)
    path.parent.mkdir(parents=True)

    def event(
        message_id: str, block: dict, *, fragment: str, model: str = "muse-spark-bf16"
    ) -> dict:
        return {
            "type": "assistant",
            "uuid": f"u-{message_id}-{fragment}",
            "message": {
                "id": message_id,
                "model": model,
                "usage": {"input_tokens": 10, "output_tokens": 2},
                "content": [block],
            },
        }

    tool_block = {
        "type": "tool_use",
        "id": "tool-1",
        "name": "Bash",
        "input": {"command": "true"},
    }
    thinking_block = {"type": "thinking", "thinking": "plan", "signature": ""}
    text_block = {"type": "text", "text": "done"}
    events = [
        event("msg-1", thinking_block, fragment="thinking"),
        event("msg-1", tool_block, fragment="tool"),
        event("msg-2", text_block, fragment="text"),
    ]
    path.write_text(
        "\n".join(json.dumps(item) for item in events) + "\n",
        encoding="utf-8",
    )
    metrics = collect_native_metrics(work, session_id)
    assert metrics["assistant_turns"] == 2
    assert metrics["duplicate_assistant_events"] == 1
    assert metrics["tokens_total"] == 24
    assert metrics["tool_calls"]["Bash"] == 1
    assert metrics["models"] == ["muse-spark-bf16"]
    assert metrics["last_assistant_text"] == "done"


def test_swarm_transcript_model_extraction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    work = tmp_path / "worker_call"
    work.mkdir()
    session_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    slug = str(work.resolve()).replace("/", "-").replace("_", "-")
    path = tmp_path / "home" / ".claude" / "projects" / slug / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        {"type": "assistant", "message": {"id": "m1", "model": "muse-spark-bf16"}},
        {"type": "assistant", "message": {"id": "m1", "model": "muse-spark-bf16"}},
        {"type": "user", "message": {"content": "x"}},
    ]
    path.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    info = _transcript_message_models(work, session_id)
    assert info["transcript_exists"] is True
    assert info["message_models"] == ["muse-spark-bf16"]
    assert info["transcript_sha256"]


def test_matched_prompt_caps_match_protocol() -> None:
    main_rules = common_rules()
    assert "80 API turns" in main_rules
    assert "750,000 tokens" in main_rules
    assert "$8.00" in main_rules
    assert "12 CLI invocations" in main_rules
    recovery_rules = common_rules(recovery=True)
    assert "300s" in recovery_rules
    assert "20 API turns" in recovery_rules
    assert "150,000 tokens" in recovery_rules
    assert "$2.00" in recovery_rules


def test_slug_matches_claude_code_transcript_dirs(tmp_path: Path) -> None:
    work_dir = tmp_path / "print_work" / "native_run"
    expected = str(work_dir.resolve()).replace("/", "-").replace("_", "-")
    assert slug_for_workdir(work_dir) == expected


def test_redaction_removes_unrelated_sessions_and_secrets(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    secret = "ghp_" + "a" * 36
    tool_use = {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "id": "t1", "name": "ListAgents", "input": {}}
            ]
        },
    }
    tool_result = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": "other session alice at /home/other/project",
                }
            ]
        },
    }
    transcript = raw / "session.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(x) for x in (tool_use, tool_result)) + "\n",
        encoding="utf-8",
    )
    text = raw / "notes.txt"
    text.write_text(
        f"home {Path.home()}/x email a@b.co token {secret} socket uds:/run/user/1/cc-socks/abc\n",
        encoding="utf-8",
    )
    manifest = redact_tree(raw, tmp_path / "out", tmp_path / "manifest.json")
    sanitized_jsonl = (tmp_path / "out" / "session.jsonl").read_text(encoding="utf-8")
    assert "other session" not in sanitized_jsonl
    assert "unrelated local sessions" in sanitized_jsonl
    sanitized_text = (tmp_path / "out" / "notes.txt").read_text(encoding="utf-8")
    assert "$HOME" in sanitized_text
    assert secret not in sanitized_text
    assert "a@b.co" not in sanitized_text
    assert "cc-socks" not in sanitized_text
    assert manifest["counts"]["listagents_results"] == 1
    assert manifest["counts"]["home_paths"] >= 1
    assert len(manifest["files"]) == 2


def test_hybrid_cli_claim_publish_ack(tmp_path: Path) -> None:
    db = tmp_path / "hybrid.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    claims = tmp_path / "claims"
    base = [
        "--db",
        str(db),
        "--cas",
        str(cas),
        "--events",
        str(events),
        "--claims-dir",
        str(claims),
        "--lease-ms",
        "5000",
    ]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert hybrid_main(base + ["init"]) == 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert hybrid_main(base + ["next", "--agent", "alpha"]) == 0
    claimed = json.loads(buf.getvalue())
    assert claimed["status"] == "claimed"
    assert claimed["task"]["task_id"] == "T1_durable_workflows"
    evidence = {
        "task_id": "T1_durable_workflows",
        "kind": "literature",
        "project": "P1",
        "summary": "probe",
        "findings": [
            {
                "source_title": "repo",
                "url": "https://github.com/example/repo/blob/abc/README.md",
                "date_text": "unverified",
                "claim": "claim",
                "relevance": "relevance",
                "accessed": "2026-12-21",
            }
        ],
        "repositories": [{"repo": "example/repo"}],
        "notes_markdown": "notes",
        "messages": [],
    }
    content = tmp_path / "evidence.json"
    content.write_text(json.dumps(evidence), encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert (
            hybrid_main(
                base
                + [
                    "publish",
                    "--agent",
                    "alpha",
                    "--task",
                    "T1_durable_workflows",
                    "--content-file",
                    str(content),
                ]
            )
            == 0
        )
    published = json.loads(buf.getvalue())
    assert published["status"] == "acked"
    assert published["artifact_digest"]
    # T8 synthesis remains blocked until every dependency is acked.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = hybrid_main(base + ["next", "--agent", "beta"])
    assert rc == 0
    assert json.loads(buf.getvalue())["task"]["task_id"] == "T2_message_brokers"
    assert set(TASKS) == {
        "T1_durable_workflows",
        "T2_message_brokers",
        "T3_distributed_actors",
        "T4_durability_primitives",
        "T5_multi_agent_frameworks",
        "T6_minimalist_swarms",
        "T7_agent_protocols",
        "T8_synthesis",
    }


def test_hybrid_cli_lead_claims_and_publishes_t8_after_dependencies(
    tmp_path: Path,
) -> None:
    db = tmp_path / "hybrid.db"
    cas = tmp_path / "cas"
    events = tmp_path / "events.jsonl"
    claims = tmp_path / "claims"
    base = [
        "--db",
        str(db),
        "--cas",
        str(cas),
        "--events",
        str(events),
        "--claims-dir",
        str(claims),
        "--lease-ms",
        "5000",
    ]

    def call(args: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hybrid_main(base + args)
        return rc, buf.getvalue()

    rc, _ = call(["init"])
    assert rc == 0
    # Dependency gating: T8 is not claimable before T1..T7 are ACKed.
    rc, out = call(["next", "--agent", "lead", "--task", "T8_synthesis"])
    assert rc == 2
    assert json.loads(out)["status"] == "no_ready_task"
    for index, task_id in enumerate(tid for tid in TASKS if tid != "T8_synthesis"):
        agent = ["alpha", "beta", "gamma"][index % 3]
        rc, out = call(["next", "--agent", agent])
        assert rc == 0
        claimed = json.loads(out)
        assert claimed["status"] == "claimed"
        assert claimed["task"]["task_id"] == task_id
        evidence = {
            "task_id": task_id,
            "kind": "literature",
            "project": claimed["task"].get("project", "P1"),
            "summary": "probe",
            "findings": [
                {
                    "source_title": "repo",
                    "url": "https://github.com/example/repo/blob/abc/README.md",
                    "date_text": "unverified",
                    "claim": "claim",
                    "relevance": "relevance",
                    "accessed": "2026-12-21",
                }
            ],
            "repositories": [{"repo": "example/repo"}],
            "notes_markdown": "notes",
            "messages": [],
        }
        content = tmp_path / f"{task_id}.json"
        content.write_text(json.dumps(evidence), encoding="utf-8")
        rc, out = call(
            [
                "publish",
                "--agent",
                agent,
                "--task",
                task_id,
                "--content-file",
                str(content),
            ]
        )
        assert rc == 0
        assert json.loads(out)["status"] == "acked"
    rc, out = call(["next", "--agent", "lead", "--task", "T8_synthesis"])
    assert rc == 0
    claimed_t8 = json.loads(out)
    assert claimed_t8["status"] == "claimed"
    assert claimed_t8["task"]["task_id"] == "T8_synthesis"
    synthesis = {
        "task_id": "T8_synthesis",
        "kind": "synthesis",
        "report_markdown": "# Synthesis\n\n" + ("Verified evidence summary. " * 20),
    }
    synth_path = tmp_path / "synthesis.json"
    synth_path.write_text(json.dumps(synthesis), encoding="utf-8")
    rc, out = call(
        [
            "publish",
            "--agent",
            "lead",
            "--task",
            "T8_synthesis",
            "--content-file",
            str(synth_path),
        ]
    )
    assert rc == 0
    published = json.loads(out)
    assert published["status"] == "acked"
    assert json.loads(published["artifact"])["producer"] == "lead"
    assert (tmp_path / "hybrid_claims" / "lead.json").is_file() is False
