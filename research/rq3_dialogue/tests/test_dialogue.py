"""Deterministic subprocess/SIGKILL tests for RQ3 dialogue harness."""

from __future__ import annotations

from pathlib import Path

import pytest

from research.rq3_dialogue.runner import build_parser, run_matrix, run_trial
from research.rq3_dialogue.workload import (
    TURNS_PER_PROJECT,
    expected_value,
    parse_model_output,
)


def _args(tmp_path: Path, **overrides: object):
    parser = build_parser()
    argv = [
        "--out",
        str(tmp_path / "run.json"),
        "--adapter",
        "fake",
        "--db-root",
        str(tmp_path),
        "--projects",
        "P1,P2,P3",
        "--seeds",
        "20261221",
        "--max-model-calls",
        str(3 * TURNS_PER_PROJECT),
        "--max-total-tokens",
        "40000",
        "--max-wall-ms",
        "30000",
    ]
    args = parser.parse_args(argv)
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_both_protocols_real_sigkill_resume_and_oracle(tmp_path: Path) -> None:
    args = _args(tmp_path)
    raw = run_matrix(
        args,
        seeds=[20261221],
        projects=("P1", "P2", "P3"),
        protocols=("mansio_l3", "queue_plus_app_protocol"),
    )
    assert len(raw["trials"]) == 2
    for trial in raw["trials"]:
        assert trial["ok"], trial["errors"]
        assert trial["model_calls"] == 27
        assert trial["crash_events"] == 3
        assert set(trial["crash_projects"]) == {"P1", "P2", "P3"}
        assert trial["final_values"] == {
            "P1": expected_value("P1", 8),
            "P2": expected_value("P2", 8),
            "P3": expected_value("P3", 8),
        }
        assert trial["within_budget"] is True
        killed = [r for r in trial["child_runs"] if r["killed_by_harness"]]
        assert len(killed) == 3
        assert all(r["exit_code"] == -9 for r in killed)
        assert trial["tokens"]["total_tokens"] > 0
        assert len(trial["messages"]) == 27
    assert raw["summary"]["comparison"]["queue_minus_l3"]["correctness_rate_delta"] == 0.0
    assert raw["summary"]["protocols"]["mansio_l3"]["correctness_rate"] == 1.0
    assert isinstance(raw["source_dirty"], bool)


def test_wrong_value_is_caught_by_oracle(tmp_path: Path) -> None:
    args = _args(
        tmp_path,
        fake_mode="wrong_value",
        max_model_calls=TURNS_PER_PROJECT,
    )
    outcome = run_trial(
        args,
        protocol="mansio_l3",
        seed=20261221,
        projects=("P1",),
        safe_point_verified=True,
    )
    assert not outcome["ok"]
    assert any("OracleError" in e for e in outcome["errors"]), outcome["errors"]
    assert outcome["model_calls"] == TURNS_PER_PROJECT
    assert outcome["crash_events"] == 1


def test_bad_review_format_fails_trial(tmp_path: Path) -> None:
    args = _args(
        tmp_path,
        fake_mode="bad_review",
        max_model_calls=TURNS_PER_PROJECT,
    )
    outcome = run_trial(
        args,
        protocol="queue_plus_app_protocol",
        seed=20261221,
        projects=("P1",),
        safe_point_verified=True,
    )
    assert not outcome["ok"]
    assert any("child exited" in e or "review" in e for e in outcome["errors"])


def test_call_budget_prevents_extra_model_call(tmp_path: Path) -> None:
    args = _args(tmp_path, max_model_calls=5)
    outcome = run_trial(
        args,
        protocol="mansio_l3",
        seed=20261221,
        projects=("P1",),
        safe_point_verified=True,
    )
    assert not outcome["ok"]
    assert outcome["model_calls"] <= 5
    assert outcome["within_budget"] is False or outcome["model_calls"] <= 5


def test_token_budget_is_enforced(tmp_path: Path) -> None:
    args = _args(tmp_path, max_model_calls=TURNS_PER_PROJECT, max_total_tokens=5)
    outcome = run_trial(
        args,
        protocol="queue_plus_app_protocol",
        seed=20261221,
        projects=("P1",),
        safe_point_verified=True,
    )
    assert not outcome["ok"]
    assert outcome["model_calls"] == 1
    assert outcome["within_budget"] is False


def test_parse_model_output_validation() -> None:
    value, review = parse_model_output("43\n@bob: looks good", previous_author="bob")
    assert value == 43
    assert review == "@bob: looks good"
    with pytest.raises(ValueError):
        parse_model_output("42", previous_author="user")
    with pytest.raises(ValueError):
        parse_model_output("42\nuser: no prefix", previous_author="user")
    with pytest.raises(ValueError):
        parse_model_output("42\n@user: ok", previous_author="user")
