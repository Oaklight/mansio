"""Offline targeted tests for the N3 merged-Core analyzer."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from research.scale_analysis.analysis import (
    ARMS,
    COMPONENTS,
    CostError,
    _features,
    analyze,
    calibration_only_descriptive,
    factorial_table,
    load_cells,
    resource_table,
)


def make_cell(group: int, system: str, **overrides: object) -> dict:
    """Build a finite synthetic merged Core result with matched arm axes."""
    n = (128, 256, 512, 1024)[group % 4]
    axes = {
        "registered_n": n,
        "active_n": n - group % 3,
        "overlap": (group % 5 + 1) / 10,
        "ready_tasks": 5.0 + group * 0.5,
        "arrival": ("uniform", "bursty", "skewed")[group % 3],
        "history": 20 if group % 2 else 0,
        "cpu_cores": (4, 8, 12)[group % 3],
        "shards": (4, 8)[group % 2],
        "db_workers": (1, 2, 4)[group % 3],
        "work_workers": (1, 2)[group % 2],
        "max_inflight": (32, 64, 128, 256)[group % 4],
        "faults": 0,
    }
    axes.update(overrides)
    cell = {
        "cell_id": f"synthetic-{group}-{system}",
        "cell": {"system": system, "n": n, "seed": 20270300 + group, "shards": axes["shards"]},
        "counts": {"verified": n * 12, "multi_claim_tasks": 0},
        "fault_log": [],
        "protocol_clean": True,
        "timing": {"throughput_tps": 100.0},
        "resources": {"cpu_per_verified_task_ms": 1.0},
        "ready_wait_ms": {"p99": 50.0},
        "backlog": {"claimed_max": 8},
        "n3_cost": {
            "schema_version": 1,
            "verified_tasks": n * 12,
            "arm": {
                "readiness": ARMS[system][0],
                "elastic": ARMS[system][1],
                "local_write_admission": False,
            },
            "axes": axes,
            "cpu_ms_per_verified_task": {name: 1.0 for name in COMPONENTS},
            "total_cpu_ms_per_verified_task": 6.0,
            "reconciliation": {
                "shard_cpu_ms_per_verified_task": 0.0,
                "producer_cpu_ms_per_verified_task": 0.0,
                "parent_monitor_cpu_ms_per_verified_task": 0.0,
                "producer_write_arrival_cpu_ms_per_verified_task": {
                    "write_txn": 0.0, "arrival_dispatch": 0.0
                },
                "unattributed_cpu_ms_per_verified_task": 0.0,
            },
            "ready_wait_p99_ms": 50.0,
        },
    }
    # A known linear response gives held-out fitting a non-tautological target.
    raw = _features(cell)
    coefficients = [0.10, 0.03, 0.02, 0.04, 0.01, 0.20, 0.15, 0.01,
                    0.02, 0.03, 0.04, 0.02, 0.01, 0.05, 0.10, 0.08]
    for index, name in enumerate(COMPONENTS):
        value = index + 1.0 + sum(a * b for a, b in zip(raw, coefficients))
        cell["n3_cost"]["cpu_ms_per_verified_task"][name] = value
    total = sum(cell["n3_cost"]["cpu_ms_per_verified_task"].values())
    shard = total * 0.6
    producer = total * 0.3
    parent = total * 0.1
    components = cell["n3_cost"]["cpu_ms_per_verified_task"]
    cell["n3_cost"]["total_cpu_ms_per_verified_task"] = total
    cell["n3_cost"]["reconciliation"] = {
        "shard_cpu_ms_per_verified_task": shard,
        "producer_cpu_ms_per_verified_task": producer,
        "parent_monitor_cpu_ms_per_verified_task": parent,
        "producer_write_arrival_cpu_ms_per_verified_task": {
            "write_txn": min(producer * 0.1, components["txn"] * 0.5),
            "arrival_dispatch": min(producer * 0.05, components["dispatch"] * 0.5),
        },
        "unattributed_cpu_ms_per_verified_task": 0.0,
    }
    cell["n3_cost"]["lifecycle"] = {
        "startup_import": min(0.2, components["dispatch"] * 0.1),
        "dump_serialization": min(0.15, components["dispatch"] * 0.1),
        "parent_monitor": parent,
        "cpu_ms_per_verified_task": 0.0,
    }
    lifecycle = cell["n3_cost"]["lifecycle"]
    lifecycle["cpu_ms_per_verified_task"] = sum(
        value for key, value in lifecycle.items() if key != "cpu_ms_per_verified_task"
    )
    # Unknown top-level diagnostics are explicitly tolerated by the reader.
    cell["n3_cost"]["future_diagnostic"] = {"example": True}
    cell["n3_cost"]["ready_wait_p99_ms"] = 50.0 + sum(0.2 * value for value in raw)
    cell["resources"]["cpu_per_verified_task_ms"] = shard + producer
    cell["parent_cpu_s_total"] = parent * cell["counts"]["verified"] / 1000.0
    cell["ready_wait_ms"]["p99"] = cell["n3_cost"]["ready_wait_p99_ms"]
    cell["timing"]["throughput_tps"] = 1000.0 / (total + 1.0)
    return cell


def write_fixture(root: Path) -> tuple[list[dict], Path]:
    root.mkdir()
    cells = [make_cell(group, system) for group in range(18) for system in ARMS]
    for index, cell in enumerate(cells):
        (root / f"{index:03}.json").write_text(json.dumps(cell))
    split = root.parent / "split.json"
    split.write_text(json.dumps({
        "schema_version": 1,
        "calibration": [cell["cell_id"] for cell in cells[:48]],
        "held_out": [cell["cell_id"] for cell in cells[48:]],
    }))
    return cells, split


def test_offline_analysis_fit_and_tables(tmp_path: Path) -> None:
    _, split = write_fixture(tmp_path / "raw")
    result = analyze(tmp_path / "raw", split)
    assert result["cost_model"]["calibration_cells"] == 48
    assert result["cost_model"]["held_out_cells"] == 24
    assert result["cost_model"]["passed"] is True
    assert len(result["factorial"]["rows"]) == 18 * 3
    assert result["factorial"]["incomplete_groups"] == 0
    assert len(result["admission"]) == 72
    assert result["lifecycle"]["available_cells"] == 72
    for row in result["lifecycle"]["cells"]:
        assert row["dispatch_excluding_lifecycle_ms_per_verified_task"] == (
            row["dispatch_ms_per_verified_task"]
            - row["lifecycle_subtotal_ms_per_verified_task"]
        )
    json.dumps(result, allow_nan=False)
    assert len(load_cells(tmp_path / "raw")) == 72


def test_missing_component_is_rejected(tmp_path: Path) -> None:
    write_fixture(tmp_path / "raw")
    path = tmp_path / "raw" / "000.json"
    value = json.loads(path.read_text())
    del value["n3_cost"]["cpu_ms_per_verified_task"]["readiness"]
    path.write_text(json.dumps(value))
    with pytest.raises(CostError, match="incomplete CPU components"):
        load_cells(tmp_path / "raw")


def test_unattributed_cpu_is_rejected(tmp_path: Path) -> None:
    write_fixture(tmp_path / "raw")
    path = tmp_path / "raw" / "000.json"
    value = json.loads(path.read_text())
    value["n3_cost"]["reconciliation"]["unattributed_cpu_ms_per_verified_task"] = 0.1
    path.write_text(json.dumps(value))
    with pytest.raises(CostError, match="unattributed CPU"):
        load_cells(tmp_path / "raw")


def test_split_cannot_leak_calibration(tmp_path: Path) -> None:
    _, split = write_fixture(tmp_path / "raw")
    value = json.loads(split.read_text())
    value["held_out"].append(value["calibration"][0])
    split.write_text(json.dumps(value))
    with pytest.raises(CostError, match="overlap"):
        analyze(tmp_path / "raw", split)


def test_parent_cpu_mismatch_is_rejected(tmp_path: Path) -> None:
    write_fixture(tmp_path / "raw")
    path = tmp_path / "raw" / "000.json"
    value = json.loads(path.read_text())
    value["parent_cpu_s_total"] += 1.0
    path.write_text(json.dumps(value))
    with pytest.raises(CostError, match="parent monitor CPU"):
        load_cells(tmp_path / "raw")


def test_legacy_lifecycle_is_explicitly_unavailable(tmp_path: Path) -> None:
    write_fixture(tmp_path / "raw")
    path = tmp_path / "raw" / "000.json"
    value = json.loads(path.read_text())
    del value["n3_cost"]["lifecycle"]
    path.write_text(json.dumps(value))
    result = analyze(tmp_path / "raw", tmp_path / "split.json")
    row = next(row for row in result["lifecycle"]["cells"] if row["cell_id"].endswith("mansio"))
    assert row["lifecycle_available"] is False
    assert row["lifecycle_subtotal_ms_per_verified_task"] is None
    assert row["dispatch_excluding_lifecycle_ms_per_verified_task"] is None


def test_lifecycle_subtotal_must_reconcile(tmp_path: Path) -> None:
    write_fixture(tmp_path / "raw")
    path = tmp_path / "raw" / "000.json"
    value = json.loads(path.read_text())
    value["n3_cost"]["lifecycle"]["cpu_ms_per_verified_task"] += 1.0
    path.write_text(json.dumps(value))
    with pytest.raises(CostError, match="lifecycle subtotal"):
        load_cells(tmp_path / "raw")


def test_factorial_requires_matching_inflight_axis() -> None:
    cells = [make_cell(0, system) for system in ARMS]
    for cell in cells:
        cell["n3_cost"]["axes"]["max_inflight"] = 128
    assert len(factorial_table(cells)["rows"]) == 3
    cells[1]["n3_cost"]["axes"]["max_inflight"] = 64
    result = factorial_table(cells)
    assert result["rows"] == []
    assert result["incomplete_groups"] == 2


def test_resource_rows_do_not_mix_dynamic_conditions() -> None:
    first = make_cell(0, "mansio")
    first["n3_cost"]["axes"]["db_workers"] = 1
    second = copy.deepcopy(first)
    second["cell_id"] = "resource-second"
    second["n3_cost"]["axes"]["db_workers"] = 2
    third = copy.deepcopy(second)
    third["cell_id"] = "resource-different-active"
    third["n3_cost"]["axes"]["active_n"] -= 1
    rows = resource_table([first, second, third])
    assert len(rows) == 2
    assert {row["factor"] for row in rows} == {"db_workers"}


def _calibration_subset(tmp_path: Path) -> tuple[Path, Path, list[dict]]:
    cells, split = write_fixture(tmp_path / "full")
    root = tmp_path / "calibration"
    root.mkdir()
    for index, cell in enumerate(cells[:48]):
        (root / f"{index:03}.json").write_text(json.dumps(cell))
    return root, split, cells


def test_calibration_only_descriptive_exact_48(tmp_path: Path) -> None:
    root, split, _ = _calibration_subset(tmp_path)
    result = calibration_only_descriptive(root, split)
    assert result["scope"] == "calibration_only_descriptive_no_held_out_no_H_N3.1_claim"
    assert result["calibration_cells"] == 48
    assert result["held_out_cells"] == 0
    assert len(result["cells"]) == 48
    assert len(result["cell_sha256"]) == 48
    assert "cost_model" not in result
    assert "factorial" not in result
    json.dumps(result, allow_nan=False)


def test_calibration_only_rejects_49_cell_root(tmp_path: Path) -> None:
    cells, split = write_fixture(tmp_path / "full")
    root = tmp_path / "partial"
    root.mkdir()
    for index, cell in enumerate(cells[:49]):
        (root / f"{index:03}.json").write_text(json.dumps(cell))
    with pytest.raises(CostError, match="exactly the 48"):
        calibration_only_descriptive(root, split)
    with pytest.raises(CostError, match="split must assign"):
        analyze(root, split)


def test_calibration_only_rejects_missing_and_duplicate_ids(tmp_path: Path) -> None:
    cells, split = write_fixture(tmp_path / "full")
    missing = tmp_path / "missing"
    missing.mkdir()
    for index, cell in enumerate(cells[:47]):
        (missing / f"{index:03}.json").write_text(json.dumps(cell))
    with pytest.raises(CostError, match="exactly the 48"):
        calibration_only_descriptive(missing, split)
    duplicate = tmp_path / "duplicate"
    duplicate.mkdir()
    for index, cell in enumerate(cells[:48]):
        (duplicate / f"{index:03}.json").write_text(json.dumps(cell))
    (duplicate / "duplicate.json").write_text(json.dumps(cells[0]))
    with pytest.raises(CostError, match="duplicate cell_id"):
        calibration_only_descriptive(duplicate, split)
