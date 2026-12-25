"""Targeted standard-library tests for the N1 handoff mechanism."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mansio_v1.runtime import SafePoint, TurnRequest
from research.handoff.adapters import ScriptedSessionAdapter, SessionResumeError
from research.handoff.analyzer import analyze_observation
from research.handoff.record import canonical_bytes, initial_record
from research.handoff.runner import (
    _run_durable,
    _run_manual,
    _run_transcript_control,
)

HERE = Path(__file__).resolve().parent


class HandoffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix=".n1-test-", dir=HERE.parent / "results"
        )
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_normal_cross_harness_directions(self) -> None:
        for scenario in ("direction_ab", "direction_ba"):
            observation = _run_durable(self.root / scenario, scenario, 11)
            metrics = observation["metrics"]
            self.assertEqual(observation["errors"], [])
            self.assertTrue(metrics["completion"], observation["errors"])
            self.assertEqual(metrics["required_state_bits"], 7)
            self.assertEqual(metrics["lost_required_state_bits"], 0)
            self.assertEqual(metrics["transcript_leakage_count"], 0)
            self.assertEqual(metrics["duplicate_committed_effects"], 0)
            self.assertEqual(metrics["duplicate_committed_acks"], 0)
            self.assertEqual(metrics["orphan_lost_tasks"], 0)
            self.assertTrue(metrics["artifact_integrity"])

    def test_durable_fault_boundary(self) -> None:
        for scenario in (
            "double_launch", "graceful_release", "lease_expiry",
            "crash_after_effect", "stale_resume",
        ):
            observation = _run_durable(self.root / scenario, scenario, 11)
            metrics = observation["metrics"]
            self.assertEqual(observation["errors"], [], scenario)
            self.assertTrue(metrics["completion"], (scenario, observation["errors"]))
            self.assertEqual(metrics["duplicate_committed_effects"], 0, scenario)
            self.assertEqual(metrics["duplicate_committed_acks"], 0, scenario)
            self.assertEqual(metrics["orphan_lost_tasks"], 0, scenario)
            if scenario == "stale_resume":
                self.assertEqual(metrics["stale_ack_rejections"], 1)
            if scenario == "crash_after_effect":
                self.assertEqual(metrics["adapter_invocations"], 2)
                self.assertEqual(metrics["external_effect_repetitions"], 1)

    def test_manual_relay_exposes_unfenced_duplicates(self) -> None:
        for scenario in ("double_launch", "stale_resume"):
            durable = _run_durable(self.root / f"durable-{scenario}", scenario, 11)
            manual = _run_manual(self.root / f"manual-{scenario}", scenario, 11)
            self.assertEqual(durable["metrics"]["duplicate_committed_effects"], 0)
            self.assertGreater(manual["metrics"]["duplicate_committed_effects"], 0)
            self.assertGreater(manual["metrics"]["duplicate_committed_acks"], 0)

    def test_transcript_detection_and_missing_channel_mutant(self) -> None:
        positive = _run_transcript_control(
            self.root / "positive", 11, inject_transcript=True,
            require_transcript=True,
        )
        mutant = _run_transcript_control(
            self.root / "mutant", 11, inject_transcript=False,
            require_transcript=True,
        )
        self.assertGreater(positive["metrics"]["transcript_leakage_count"], 0)
        self.assertFalse(positive["metrics"]["clean"])
        self.assertFalse(mutant["metrics"]["completion"])
        self.assertTrue(mutant["errors"])

    def test_session_cannot_resume_private_state(self) -> None:
        adapter = ScriptedSessionAdapter()
        record = initial_record("session-test", 11)
        request = TurnRequest(
            message_id="m1", sender="operator", recipient="alpha", text="continue",
            artifact=None, artifact_content=canonical_bytes(record), hop=0,
            revises=None, retracts=False, fence=1, revision=1,
        )
        adapter.invoke(request, SafePoint.IDLE)
        with self.assertRaises(SessionResumeError):
            adapter.invoke(request, SafePoint.IDLE)
        self.assertEqual(adapter.resume_attempts, 1)
        with self.assertRaises(SessionResumeError):
            adapter.resume("m1")

    def test_analyzer_detects_duplicate_committed_rows(self) -> None:
        observation = {
            "expected_steps": 1,
            "oracle_records": [initial_record("x", 11) | {"step": 1}],
            "artifact_integrity": True,
            "committed_results": [
                {"message_id": "same", "result_sha256": "a"},
                {"message_id": "same", "result_sha256": "a"},
            ],
            "ack_events": [
                {"message_id": "same", "status": "acked"},
                {"message_id": "same", "status": "acked"},
            ],
            "adapter_attempts": 2,
        }
        metrics = analyze_observation(observation)["metrics"]
        self.assertEqual(metrics["duplicate_committed_effects"], 1)
        self.assertEqual(metrics["duplicate_committed_acks"], 1)
        self.assertFalse(metrics["clean"])


if __name__ == "__main__":
    unittest.main()
