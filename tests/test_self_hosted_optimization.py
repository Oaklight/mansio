"""Deterministic offline tests; no model, network, lambda10, or self-improvement claim."""

import pytest

from research.self_hosted.ledger import Ledger
from research.self_hosted.optimization import (
    OptimizationAttempt, compare_at_equal_budget, digest_bytes, run_bounded,
)
from research.self_hosted.oracle import Verdict
from research.self_hosted.protocol import TaskSpec

TASK = TaskSpec(id="task", title="fake")


def attempt(content=b"a", head="head", score=1.0, tokens=10, duration=1.0):
    return OptimizationAttempt(head_sha=head, content_sha256=digest_bytes(content), score=score,
                               tokens_in=tokens // 2, tokens_out=tokens - tokens // 2,
                               duration_s=duration, cost=0.0)


def test_invalid_stale_and_duplicate_attempts_never_move_verified_yield(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl", clock=lambda: 1.0)
    sequence = iter([
        attempt(b"bad", score=100),                # oracle rejects
        attempt(b"stale", head="old", score=100),  # wrong exact head
        attempt(b"same", score=2),                 # accepted for first task
        attempt(b"same", score=100),               # valid for second task, but not new yield
    ])

    def execute(task, index):
        return next(sequence)

    result = run_bounded([TASK, TaskSpec(id="other", title="other")], execute,
                         lambda task, a: Verdict(a.content_sha256 != digest_bytes(b"bad"), "T3", "rejected"),
                         ledger, arm="fake", exact_head_sha="head", max_attempts_per_task=3)
    assert result["completed_tasks"] == 2 and result["verified_results"] == 1
    assert result["duplicate_results"] == 1 and result["attempts"] == 4
    rows = ledger.rows()
    assert [r["valid"] for r in rows] == [False, False, True, True]
    assert [r.get("new_content") for r in rows[2:]] == [True, False]
    assert rows[1]["note"] == "stale_head" and rows[3]["note"] == "duplicate_content"
    assert max(p["best_valid"] for p in ledger.best_valid_curve("fake") if p["best_valid"] is not None) == 2.0


def test_attempt_budget_is_bounded_and_reported(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    calls = []

    def execute(task, index):
        calls.append((task.id, index))
        return attempt(bytes([len(calls)]))

    result = run_bounded([TASK, TaskSpec(id="other", title="other")], execute,
                         lambda task, a: Verdict(False, "T3", "retry"), ledger,
                         arm="fake", exact_head_sha="head", max_attempts_per_task=3, max_total_attempts=4)
    assert result["stopped"] == "attempt_budget" and result["attempts"] == 4 and len(calls) == 4


def test_equal_token_and_time_comparison_counts_all_attempt_cost(tmp_path):
    rows = [
        {"ts": 1, "arm": "a", "valid": False, "tokens_in": 6, "tokens_out": 6, "duration_s": 2},
        {"ts": 2, "arm": "a", "valid": True, "content_sha256": digest_bytes(b"a"),
         "tokens_in": 4, "tokens_out": 4, "duration_s": 2},
        {"ts": 3, "arm": "a", "valid": True, "content_sha256": digest_bytes(b"a"),
         "tokens_in": 4, "tokens_out": 4, "duration_s": 2},
        {"ts": 1, "arm": "b", "valid": True, "content_sha256": digest_bytes(b"b"),
         "tokens_in": 5, "tokens_out": 5, "duration_s": 5},
    ]
    tokens = compare_at_equal_budget(rows, ("a", "b"), budget_tokens=20)
    assert tokens["a"] == {"verified_results": 1, "used": 20, "reached_budget": True}
    assert tokens["b"]["verified_results"] == 1 and tokens["b"]["used"] == 10
    seconds = compare_at_equal_budget(rows, ("a", "b"), budget_s=4)
    assert seconds["a"]["verified_results"] == 1 and seconds["a"]["used"] == 4
    assert seconds["b"]["used"] == 5 and seconds["b"]["reached_budget"] is True
    with pytest.raises(ValueError):
        compare_at_equal_budget(rows, ("a", "b"), budget_tokens=1, budget_s=1)
    with pytest.raises(ValueError):
        compare_at_equal_budget(rows, ("a", "b"), budget_tokens=0)



def test_executor_crash_is_bounded_and_can_recover(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    calls = []

    def execute(task, index):
        calls.append(index)
        if index == 0:
            raise RuntimeError("sensitive details must not be copied into evidence")
        return attempt(b"recovered")

    result = run_bounded([TASK], execute, lambda task, a: Verdict(True, "T3"), ledger,
                         arm="fake", exact_head_sha="head", max_attempts_per_task=2)
    assert result["verified_results"] == 1 and result["attempts"] == 2 and calls == [0, 1]
    assert ledger.rows()[0]["note"] == "executor:RuntimeError"
    assert "sensitive" not in (tmp_path / "ledger.jsonl").read_text()


def test_incomplete_dependency_blocks_without_executor_call(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    tasks = [TaskSpec(id="child", title="child", requires=("parent",)),
             TaskSpec(id="parent", title="parent")]
    calls = []

    def execute(task, index):
        calls.append(task.id)
        return attempt(task.id.encode())

    result = run_bounded(tasks, execute, lambda task, a: Verdict(task.id != "parent", "T3"), ledger,
                         arm="fake", exact_head_sha="head", max_attempts_per_task=1)
    assert calls == ["parent"] and result["accepted"] == {} and result["blocked"] == ["child"]
    assert ledger.rows()[-1]["note"] == "upstream_incomplete"
