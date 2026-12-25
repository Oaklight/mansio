"""Offline guard and fail-closed tests for the formal N1 runner."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from research.handoff import formal_runner as formal


class FormalRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix=".n1-formal-test-", dir=Path(__file__).parent.parent / "results"
        )
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_output_root_is_fresh_and_slot_scoped(self) -> None:
        raw_base = self.root / "raw"
        raw_base.mkdir()
        expected = raw_base / "n1-724-window"
        self.assertEqual(formal.validate_output_root(expected, "window", raw_base), expected)
        with self.assertRaises(formal.LaunchError):
            formal.validate_output_root(raw_base / "wrong", "window", raw_base)
        expected.mkdir()
        with self.assertRaises(formal.LaunchError):
            formal.validate_output_root(expected, "window", raw_base)

    def test_slot_requires_real_ancestor_and_matching_window(self) -> None:
        proc = self.root / "proc"
        for pid, ppid, command in (
            (100, 90, ["python", "-m", "research.handoff.formal_runner"]),
            (90, 80, [formal.SLOT, "N1-724-window", "--", "python"]),
            (80, 1, ["bash"]),
        ):
            directory = proc / str(pid)
            directory.mkdir(parents=True)
            (directory / "cmdline").write_bytes(b"\0".join(x.encode() for x in command) + b"\0")
            (directory / "stat").write_text(f"{pid} (test) S {ppid} 0 0\n")
        env = {
            "MANSIO_A7_WINDOW_GO": "N1-724-window",
            "A7_MAX_WAIT_S": "300", "A7_MAX_RUN_S": "600",
        }
        self.assertEqual(formal.validate_slot("window", env, proc, 100), "N1-724-window")
        with self.assertRaises(formal.LaunchError):
            formal.validate_slot("other", env, proc, 100)
        with self.assertRaises(formal.LaunchError):
            formal.validate_slot("window", {}, proc, 100)
        with self.assertRaises(formal.LaunchError):
            formal.validate_slot(
                "window", {"MANSIO_A7_WINDOW_GO": "N1-724-window"}, proc, 100
            )

    def test_source_pin_and_commit_mismatch_fail(self) -> None:
        raw = formal.HERE / "results" / "offline-raw.json"
        commit = formal._git_head(formal.ROOT)
        pin = formal.sha256(raw)
        validated = formal.validate_source(formal.ROOT, commit, pin)
        self.assertEqual(validated["host"], "x1-offline")
        with self.assertRaises(formal.LaunchError):
            formal.validate_source(formal.ROOT, "0" * 40, pin)
        with self.assertRaises(formal.LaunchError):
            formal.validate_source(formal.ROOT, commit, "0" * 64)

    def test_wrong_host_cannot_execute_cells(self) -> None:
        raw_base = self.root / "raw"
        raw_base.mkdir()
        called = []

        def forbidden(*args):
            called.append(args)
            raise AssertionError("cell runner must not be called")

        with self.assertRaises(formal.LaunchError):
            formal.run_formal(
                slot_tag="window", source_commit="0" * 40, source_pin="0" * 64,
                output_root=raw_base / "n1-724-window", hostname="pding-x1",
                env={}, proc_root=self.root / "proc", raw_base=raw_base,
                cell_runner=forbidden,
            )
        self.assertEqual(called, [])
        self.assertFalse((raw_base / "n1-724-window").exists())

    def test_matrix_stops_at_first_nonclean_cell(self) -> None:
        clean = {
            "cell_id": "clean", "arm": "durable", "scenario": "direction_ab",
            "seed": 11, "control": None,
            "metrics": {
                "required_state_bits": 7, "artifact_integrity": True,
                "transcript_leakage_count": 0, "orphan_lost_tasks": 0,
                "completion": True, "clean": True,
                "duplicate_committed_effects": 0, "duplicate_committed_acks": 0,
                "stale_ack_rejections": 0, "external_effect_repetitions": 0,
                "adapter_invocations": 2,
            },
        }
        bad = dict(clean, cell_id="bad", metrics=dict(clean["metrics"], clean=False, completion=False))
        cells = iter((clean, bad))

        def runner(*args):
            return next(cells)

        executed, stopped, reason = formal.execute_matrix(self.root, runner)
        self.assertTrue(stopped)
        self.assertEqual(len(executed), 2)
        self.assertEqual(executed[-1]["cell_id"], "bad")
        self.assertTrue(reason)
        self.assertTrue((self.root / "cells" / "02.json").exists())
        self.assertFalse((self.root / "cells" / "03.json").exists())

    def test_manual_negative_control_is_not_a_clean_pass(self) -> None:
        cell = {
            "arm": "manual", "scenario": "double_launch", "control": None,
            "metrics": {
                "required_state_bits": 7, "artifact_integrity": True,
                "transcript_leakage_count": 0, "orphan_lost_tasks": 0,
                "completion": True, "clean": False,
                "duplicate_committed_effects": 1, "duplicate_committed_acks": 1,
            },
        }
        accepted, reason = formal.accept_cell(cell)
        self.assertTrue(accepted)
        self.assertIn("manual", reason)


if __name__ == "__main__":
    unittest.main()
