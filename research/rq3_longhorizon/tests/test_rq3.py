"""Deterministic harness tests for RQ3 H3.3 (no network, no live model)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.runtime import RuntimeCapabilities, SafePoint
from research.rq3_longhorizon.l3_protocol import run_l3_trial
from research.rq3_longhorizon.queue_baseline_app import run_baseline_trial
from research.rq3_longhorizon.run_experiment import run_matrix
from research.rq3_longhorizon.workload import (
    NEXT_RECIPIENT_BY_STEP,
    PRODUCER_BY_STEP,
    STEPS,
    OracleError,
    canonical_json,
    expected_artifact_dict,
    expected_value,
    response_builder,
    verify_normalized_messages,
)

_MUL_RE = re.compile(r"Compute (\d+)\s*\*\s*(\d+)\.")
_ADD_RE = re.compile(r"Compute (\d+)\s*([+-])\s*(\d+)\.")


def _solve_prompt(prompt: str) -> int:
    match = _MUL_RE.search(prompt)
    if match:
        return int(match.group(1)) * int(match.group(2))
    match = _ADD_RE.search(prompt)
    if match:
        left, op, right = int(match.group(1)), match.group(2), int(match.group(3))
        return left + right if op == "+" else left - right
    raise ValueError(f"unrecognized prompt: {prompt!r}")


class FakeBase:
    def __init__(self, *, offset: int = 0) -> None:
        self.offset = offset
        self._caps = RuntimeCapabilities(
            runtime="fake",
            transport="in-process",
            idle="verified",
            safe_point="verified",
            queue_next_turn="unsupported",
            cancel="unsupported",
            resume="unsupported",
            spawn="unsupported",
            events="unsupported",
            hooks="unsupported",
        )
        self.invoke_timeout_ms = 5000
        self.model = "fake-model"
        self.last_response_metadata: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        return "fake"

    def capabilities(self) -> RuntimeCapabilities:
        return self._caps

    def probe(self) -> RuntimeCapabilities:
        return self._caps

    def safe_point(self) -> SafePoint:
        return SafePoint.IDLE

    def invoke(self, request: Any, safe_point: Any) -> Any:
        assert safe_point is SafePoint.IDLE
        from research.rq3_longhorizon.workload import prompt_builder

        value = _solve_prompt(prompt_builder(request)) + self.offset
        self.last_response_metadata = {
            "model": self.model,
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "reasoning_tokens": 0,
                "total_tokens": 15,
            },
        }
        return response_builder(request, str(value))


def test_both_protocols_complete_and_resume_without_duplicate_calls(tmp_path: Path) -> None:
    base = FakeBase()
    raw = run_matrix(
        base,
        seeds=[1],
        projects=("P1", "P2"),
        workdir_root=tmp_path,
        do_probe=True,
    )
    assert len(raw["trials"]) == 2
    for trial in raw["trials"]:
        assert trial["ok"], trial["errors"]
        assert trial["model_calls"] == 12
        assert trial["crash_events"] == 2
        assert trial["final_values"] == {"P1": 95, "P2": 155}
        assert trial["tokens"]["total_tokens"] == 180
        assert trial["tokens"]["cost_usd"] is None
        assert trial["tokens"]["cost_status"].startswith("unavailable")
        assert len(trial["calls"]) == 12
    summary = raw["summary"]
    assert summary["protocols"]["mansio_l3"]["correctness_rate"] == 1.0
    assert summary["protocols"]["queue_plus_app_protocol"]["correctness_rate"] == 1.0
    assert summary["code_sizes"]["baseline_queue_a_lines"] > 0
    assert summary["code_sizes"]["baseline_app_lines"] > 0
    assert summary["code_sizes"]["l3_production_stack_lines"] > 0


def test_reversed_project_order_is_supported(tmp_path: Path) -> None:
    base = FakeBase()
    raw = run_matrix(
        base,
        seeds=[1, 2],
        projects=("P1", "P2"),
        workdir_root=tmp_path,
        do_probe=False,
    )
    for trial in raw["trials"]:
        assert trial["ok"], trial["errors"]
        assert trial["model_calls"] == 12
        assert trial["final_values"] == {"P1": 95, "P2": 155}


def test_wrong_answer_is_caught_by_oracle(tmp_path: Path) -> None:
    wrong = FakeBase(offset=1)
    l3 = run_l3_trial(
        base_adapter=wrong,
        seed=1,
        projects=("P1",),
        workdir=tmp_path / "l3",
        lease_ms=10000,
    )
    assert not l3.ok
    assert any("OracleError" in e for e in l3.errors), l3.errors
    bl = run_baseline_trial(
        base_adapter=wrong,
        seed=1,
        projects=("P1",),
        workdir=tmp_path / "bl",
        lease_ms=10000,
    )
    assert not bl.ok
    assert any("OracleError" in e for e in bl.errors), bl.errors


def _valid_records(tmp_path: Path) -> tuple[list[dict[str, Any]], LocalCas]:
    db = tmp_path / "oracle.db"
    cas = LocalCas(tmp_path / "cas", db_path=db)
    project = "P1"
    records: list[dict[str, Any]] = []
    prev_digest: str | None = None
    prev_id = f"task-{project}"
    for step in range(STEPS):
        content = canonical_json(expected_artifact_dict(project, step, prev_digest)).encode()
        recipient = NEXT_RECIPIENT_BY_STEP[step]
        ref = cas.publish(
            content,
            media_type="application/json",
            producer=PRODUCER_BY_STEP[step],
            task=prev_id,
            base_revision=str(step + 1),
            readers=[recipient],
        )
        msg_id = f"{project}-s{step}"
        records.append(
            {
                "id": msg_id,
                "sender": PRODUCER_BY_STEP[step],
                "recipient": recipient,
                "text": str(expected_value(project, step)),
                "artifact": ref.to_dict(),
                "hop": step + 1,
                "revises": prev_id,
                "retracts": False,
            }
        )
        prev_digest = ref.digest
        prev_id = msg_id
    return records, cas


def test_oracle_accepts_valid_chain_and_rejects_tampering(tmp_path: Path) -> None:
    records, cas = _valid_records(tmp_path)
    report = verify_normalized_messages(records, cas, ("P1",))
    assert report["projects"]["P1"]["final_value"] == 95

    tampered = [dict(r) for r in records]
    tampered[2]["revises"] = "wrong-id"
    with pytest.raises(OracleError, match="causal successor"):
        verify_normalized_messages(tampered, cas, ("P1",))

    retracted = [dict(r) for r in records]
    retracted[1]["retracts"] = True
    with pytest.raises(OracleError, match="retraction"):
        verify_normalized_messages(retracted, cas, ("P1",))

    wrong_text = [dict(r) for r in records]
    wrong_text[0]["text"] = "999"
    with pytest.raises(OracleError, match="text"):
        verify_normalized_messages(wrong_text, cas, ("P1",))

    # Unauthorized recipient is rejected by the CAS and by the oracle.
    unauthorized = [dict(r) for r in records]
    unauthorized[0]["recipient"] = "mallory"
    with pytest.raises(OracleError):
        verify_normalized_messages(unauthorized, cas, ("P1",))
    ref = ArtifactRef.from_dict(records[0]["artifact"])
    with pytest.raises(Exception):
        cas.resolve(ref, "mallory")

