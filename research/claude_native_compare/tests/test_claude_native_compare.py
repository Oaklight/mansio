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


def _valid_repo(commit: str = "a" * 40) -> dict:
    return {
        "repo": "example/repo",
        "url": "https://github.com/example/repo",
        "commit": commit,
        "ref": "main",
        "source_paths": ["README.md:1-10"],
        "execution_model": "model",
        "durable_state": "state",
        "claim_lease_ack": "lease",
        "agent_membership": "membership",
        "dynamic_delegation": "delegation",
        "dependency_graph": "graph",
        "crash_recovery": "recovery",
        "multi_host_topology": "topology",
        "agent_communication": "communication",
        "gaps": [],
    }


def _valid_literature(task_id: str, project: str, commit: str = "a" * 40) -> dict:
    return {
        "task_id": task_id,
        "kind": "literature",
        "project": project,
        "summary": "probe",
        "findings": [
            {
                "source_title": "repo",
                "url": "https://github.com/example/repo/blob/" + commit + "/README.md",
                "date_text": "unverified",
                "claim": "claim",
                "relevance": "relevance",
                "accessed": "2026-12-21",
            }
        ],
        "repositories": [_valid_repo(commit)],
        "notes_markdown": "notes",
        "messages": [],
        "subtasks": [],
    }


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
    evidence = _valid_literature("T1_durable_workflows", "P1")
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
        evidence = _valid_literature(
            task_id, claimed["task"].get("project", "P1")
        )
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
        "project": "BOTH",
        "summary": "synthesis summary",
        "report_markdown": "# Synthesis\n\n" + ("Verified evidence summary. " * 20),
        "messages": [],
        "subtasks": [],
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


def test_evidence_contract_rejects_placeholders_and_wrapper_mismatch() -> None:
    from research.claude_native_compare.evidence_contract import validate_evidence

    good = _valid_literature("T1_durable_workflows", "P1")
    assert validate_evidence("literature", good, expected_task_id="T1_durable_workflows") == []
    short = _valid_literature("T1_durable_workflows", "P1", commit="abc1234")
    assert any("40-char" in error for error in validate_evidence("literature", short))
    nonhex = _valid_literature("T1_durable_workflows", "P1", commit="z" * 40)
    assert any("40-char" in error for error in validate_evidence("literature", nonhex))
    # A well-shaped 40-hex string can only be confirmed by the post-run
    # citation audit (HTTP commit check); the offline contract enforces shape.
    shaped = _valid_literature(
        "T1_durable_workflows", "P1", commit="0123456789abcdef0123456789abcdef01234567"
    )
    assert validate_evidence("literature", shaped) == []
    wrong_kind = _valid_literature("T1_durable_workflows", "P1")
    wrong_kind["kind"] = "synthesis"
    assert any("kind" in error for error in validate_evidence("literature", wrong_kind))
    missing_kind = _valid_literature("T1_durable_workflows", "P1")
    del missing_kind["kind"]
    assert any("missing kind" in error for error in validate_evidence("literature", missing_kind))
    missing_messages = _valid_literature("T1_durable_workflows", "P1")
    del missing_messages["messages"]
    assert any("messages" in error for error in validate_evidence("literature", missing_messages))
    missing_subtasks = _valid_literature("T1_durable_workflows", "P1")
    del missing_subtasks["subtasks"]
    assert any("subtasks" in error for error in validate_evidence("literature", missing_subtasks))
    del missing_subtasks["kind"]
    missing_subtasks["kind"] = "literature"
    wrong_project = _valid_literature("T1_durable_workflows", "P2")
    assert any("project" in error for error in validate_evidence("literature", wrong_project))
    bad_recipient = _valid_literature("T1_durable_workflows", "P1")
    bad_recipient["messages"] = [{"recipient": "boss", "text": "hi"}]
    assert any("recipient" in error for error in validate_evidence("literature", bad_recipient))
    bad_subtasks = _valid_literature("T1_durable_workflows", "P1")
    bad_subtasks["subtasks"] = [{"task_id": "x"}]
    assert any("subtasks" in error for error in validate_evidence("literature", bad_subtasks))
    legacy_wrapper = {"task": "T1_durable_workflows", "repos": []}
    assert any("missing kind" in error for error in validate_evidence("literature", legacy_wrapper))
    assert any("missing task_id" in error for error in validate_evidence("literature", legacy_wrapper))


def test_collect_native_metrics_skips_synthetic_events(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    session_id = "22222222-3333-4444-5555-666666666666"
    path = transcript_path(work, session_id)
    path.parent.mkdir(parents=True)
    rows = [
        {
            "type": "assistant",
            "message": {
                "id": "real-1",
                "model": "muse-spark-bf16",
                "usage": {"input_tokens": 5, "output_tokens": 1},
                "content": [{"type": "text", "text": "hi"}],
            },
        },
        {
            "type": "assistant",
            "message": {
                "id": "syn-1",
                "model": "<synthetic>",
                "content": [{"type": "text", "text": "No response requested."}],
            },
        },
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    metrics = collect_native_metrics(work, session_id)
    assert metrics["assistant_turns"] == 1
    assert metrics["synthetic_assistant_events_skipped"] == 1
    assert metrics["models"] == ["muse-spark-bf16"]
    assert metrics["last_assistant_text"] == "hi"


def test_postrun_validation_flags_missing_and_invalid(tmp_path: Path) -> None:
    from research.claude_native_compare.postrun import validate_outputs

    out = tmp_path / "out"
    (out / "evidence").mkdir(parents=True)
    bad = _valid_literature("R1_recovery_probe", "P2", commit="short")
    (out / "evidence" / "R1_recovery_probe.json").write_text(
        json.dumps(bad), encoding="utf-8"
    )
    summary = validate_outputs(out, recovery=True)
    assert summary["missing"] == []
    assert summary["all_present"] is True
    assert summary["all_valid"] is False
    summary2 = validate_outputs(out, recovery=False)
    assert "T1_durable_workflows" in summary2["missing"]
    assert "R1_recovery_probe" not in summary2["missing"]

    # A report.md alone must never satisfy literature task evidence.
    out2 = tmp_path / "out2"
    out2.mkdir()
    (out2 / "report.md").write_text("# Report\n\n" + ("x" * 500), encoding="utf-8")
    summary3 = validate_outputs(out2, recovery=True)
    assert summary3["present_count"] == 0
    assert summary3["missing"] == ["R1_recovery_probe"]
    assert summary3["all_valid"] is False


def test_persistent_worker_session_resume_and_cost_delta(tmp_path: Path, monkeypatch) -> None:
    import argparse
    import stat

    from research.background.swarm import real_claude_call

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    fake = tmp_path / "fake_claude.py"
    fake.write_text(
        """#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
args = sys.argv[1:]
session_id = None
mode = "new"
for i, arg in enumerate(args):
    if arg == "--session-id":
        session_id = args[i + 1]
    if arg == "--resume":
        session_id = args[i + 1]
        mode = "resume"
counter_file = Path(os.environ["HOME"]) / "counter.txt"
count = int(counter_file.read_text()) + 1 if counter_file.exists() else 1
counter_file.write_text(str(count))
slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(os.getcwd()))
tpath = Path(os.environ["HOME"]) / ".claude" / "projects" / slug / f"{session_id}.jsonl"
tpath.parent.mkdir(parents=True, exist_ok=True)
with tpath.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"type": "assistant", "message": {"id": f"m{count}", "model": "muse-spark-bf16", "content": [{"type": "text", "text": "ok"}]}}) + "\\n")
print(json.dumps({"result": "OK", "total_cost_usd": 0.1 * count, "usage": {"input_tokens": 10, "output_tokens": 1}, "num_turns": 1, "is_error": False, "subtype": "success", "modelUsage": {"muse-spark-open": {"costUSD": 0.1 * count}}, "session_id": session_id, "mode": mode}))
""",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    calls = tmp_path / "calls"
    ns = argparse.Namespace(
        claude_bin=str(fake),
        model="sonnet",
        max_turns=5,
        max_budget_usd=1.0,
        call_timeout_s=30.0,
    )
    first = real_claude_call(
        "task one",
        agent_id="worker-1",
        task_id="T1_durable_workflows",
        args=ns,
        attempt=1,
        calls_dir=calls,
        events_path=tmp_path / "events.jsonl",
        persist_session=True,
    )
    second = real_claude_call(
        "task two",
        agent_id="worker-1",
        task_id="T2_message_brokers",
        args=ns,
        attempt=1,
        calls_dir=calls,
        events_path=tmp_path / "events.jsonl",
        persist_session=True,
    )
    assert first["session_mode"] == "new"
    assert second["session_mode"] == "resume"
    assert first["session_id"] == second["session_id"]
    assert first["cost_usd"] == 0.1
    assert second["cost_usd"] == 0.1
    assert second["cost_usd_cumulative"] == 0.2
    assert first["raw_path"] != second["raw_path"]
    assert second["transcript_exists"] is True
    assert second["message_models"] == ["muse-spark-bf16"]


def test_install_run_helpers_and_strict_hybrid_rejection(tmp_path: Path) -> None:
    from research.claude_native_compare.common import install_run_helpers

    run_dir = tmp_path / "run"
    paths = install_run_helpers(run_dir, hybrid=True)
    validator = Path(paths["validator"])
    wrapper = Path(paths["hybrid_cli"])
    assert validator.is_file()
    assert wrapper.is_file()
    assert wrapper.stat().st_mode & 0o111
    assert "MANSIO_EVIDENCE_CONTRACT_V2=1" in wrapper.read_text(encoding="utf-8")
    base = [
        "--db", str(run_dir / "hybrid.db"),
        "--cas", str(run_dir / "hybrid_cas"),
        "--events", str(run_dir / "hybrid_events.jsonl"),
        "--claims-dir", str(run_dir / "hybrid_claims"),
        "--lease-ms", "5000",
    ]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert hybrid_main(base + ["init"]) == 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert hybrid_main(base + ["next", "--agent", "alpha"]) == 0
    bad = _valid_literature("T1_durable_workflows", "P1", commit="abc1234")
    content = tmp_path / "bad.json"
    content.write_text(json.dumps(bad), encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = hybrid_main(
            base
            + [
                "publish", "--agent", "alpha",
                "--task", "T1_durable_workflows",
                "--content-file", str(content),
            ]
        )
    assert rc == 1
    out = json.loads(buf.getvalue())
    assert out["status"] == "validation_error"
    assert any("40-char" in error for error in out["errors"])
