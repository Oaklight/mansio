"""Consistency tests for the read-only p1b-d1-cells1 evidence archive.

These tests use only committed derived artifacts. They do not run SnugPy, contact a model,
or assert that G6/G9/G10 passed.
"""
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "research/v1_scale/results/snugpy"
RAW = json.loads((RESULTS / "p1b-d1-cells1-raw-summary.json").read_text())
REPORT = json.loads((RESULTS / "report-p1b-d1-cells1-noiso.json").read_text())


def test_d1_archive_has_exactly_four_n1_cells():
    assert RAW["run_id"] == "p1b-d1-cells1"
    assert RAW["protocol_changed"] is False
    assert set(RAW["cells"]) == {f"p1-D1-{arm}-n1-s11" for arm in "A1 A2 A3 A4".split()}
    assert all(cell["agent_exit_codes"] == [0] for cell in RAW["cells"].values())
    assert all(cell["lost_tasks"] == [] for cell in RAW["cells"].values())


def test_d1_raw_counts_reconcile_to_totals_and_report():
    cells = RAW["cells"]
    assert RAW["totals"] == {
        "accepted": 3,
        "cells": 4,
        "model_calls": 570,
        "proposals": 22,
        "t3_positive_candidates": 3,
        "t4_full_regression_rejections": 3,
        "verified": 0,
    }
    assert sum(c["model_calls"] for c in cells.values()) == 570
    assert sum(c["proposals"] for c in cells.values()) == 22
    assert all(c["model_status_counts"] == {"200": c["model_calls"]} for c in cells.values())
    assert all(c["models"] == {"mansio/nemochonk-nano": c["model_calls"]} for c in cells.values())
    for label, cell in cells.items():
        reported = REPORT["cells"][label]
        assert reported["stop_reason"] == cell["stop_reason"] == "max_explore"
        assert reported["verified"] == cell["verified"] == 0
        assert reported["acknowledged"] == cell["accepted"]


def assert_d1_positive_rejection_pairing(cells):
    """Production pairing invariant shared by the real archive and mutation tests.

    Each T3-positive candidate must have its T4 full-gate rejection in the
    SAME cell, in the same order. A global hash-set comparison is insufficient.
    """
    for label, cell in cells.items():
        positive_hashes = [p["hash"] for p in cell["t3_positive"]]
        rejection_hashes = [r["hash"] for r in cell["t4_full_regression_negative"]]
        assert positive_hashes == rejection_hashes, label
        assert all(r["cls"] == "gate:full_regression" for r in cell["t4_full_regression_negative"]), label


def check_d1_positive_candidates_were_full_gate_rejected(cells):
    """Production archive assertion, callable independently for regression checks."""
    positives = [p for c in cells.values() for p in c["t3_positive"]]
    rejections = [r for c in cells.values() for r in c["t4_full_regression_negative"]]
    assert len(positives) == len(rejections) == 3
    assert_d1_positive_rejection_pairing(cells)
    assert sum(c["accepted"] for c in cells.values()) == 3
    assert sum(c["verified"] for c in cells.values()) == 0


def test_d1_positive_candidates_were_full_gate_rejected():
    check_d1_positive_candidates_were_full_gate_rejected(RAW["cells"])


def test_d1_report_preserves_failed_gates_and_no_iso_scope():
    gates = REPORT["gates"]["gates"]
    assert gates["G6_host_isolation"] is False
    assert gates["G9_oracle_sound"] is False
    assert gates["G10_live_agents"] is False
    assert gates["G5_no_heldout_leak"] is True
    assert REPORT["adapter_pin"]["ok"] is True
    assert REPORT["integrity"]["ok"] is False
    assert {c["difficulty"] for c in REPORT["cell_checks"]} == {"D1"}
    assert all(c["agents"] == 1 for c in REPORT["cell_checks"])
    assert all(c["n_t2_audits"] == 0 for c in REPORT["cell_checks"])
    assert all(c["prompt_leaks"] == 0 for c in REPORT["cell_checks"])
    assert all(c["key_leak_files"] == [] for c in REPORT["cell_checks"])
    # G10's implementation fails closed when no A3 n>=4 cell exists; this archive has only n=1.
    assert not any(c["arm"] == "A3" and c["agents"] >= 4 for c in REPORT["cell_checks"])


def test_d1_artifact_hashes_are_recorded():
    import hashlib
    assert hashlib.sha256((RESULTS / "report-p1b-d1-cells1-noiso.json").read_bytes()).hexdigest() == "78821c419598e6ff0a34efbb644b29c10b2f56cb6f53f0100c25586818ef9344"
    assert hashlib.sha256((RESULTS / "p1b-d1-cells1-raw-summary.json").read_bytes()).hexdigest() == "00729535d2f9b1f43c0555b3e2d339ee73685e0df456bc61895af807e18c0b53"
    for cell in RAW["cells"].values():
        for key in ("events_sha256", "summary_sha256", "manifest_sha256"):
            assert len(cell[key]) == 64
            int(cell[key], 16)


def test_d1_production_check_rejects_mutated_pairing():
    """Mutation tests invoke the production check, not a duplicate comparison."""
    import copy
    import pytest
    mutated = copy.deepcopy(RAW["cells"])
    label = sorted(mutated)[0]
    mutated[label]["t4_full_regression_negative"][0]["hash"] = "0" * 16
    with pytest.raises(AssertionError, match=label):
        check_d1_positive_candidates_were_full_gate_rejected(mutated)


def test_d1_production_check_rejects_cross_cell_rotation():
    """The production check rejects rotated distinct hashes missed by global sets."""
    import pytest
    rotated = {
        "A1": {"t3_positive": [{"hash": "a"}], "t4_full_regression_negative": [{"hash": "b", "cls": "gate:full_regression"}], "accepted": 1, "verified": 0},
        "A2": {"t3_positive": [{"hash": "b"}], "t4_full_regression_negative": [{"hash": "a", "cls": "gate:full_regression"}], "accepted": 1, "verified": 0},
        "A3": {"t3_positive": [{"hash": "c"}], "t4_full_regression_negative": [{"hash": "c", "cls": "gate:full_regression"}], "accepted": 1, "verified": 0},
    }
    with pytest.raises(AssertionError):
        check_d1_positive_candidates_were_full_gate_rejected(rotated)
