"""Fail-closed, standard-library analysis of merged Core N3 outputs.

This module never launches a cell. It consumes the JSON files published by
Core's runner and requires the explicit ``n3_cost`` contract documented in
``docs/research/N3_PROTOCOL.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

COMPONENTS = ("idle", "readiness", "dispatch", "txn", "dependency", "recovery")
LIFECYCLE_PARTS = ("startup_import", "dump_serialization", "parent_monitor")
CALIBRATION_ONLY_SCOPE = "calibration_only_descriptive_no_held_out_no_H_N3.1_claim"
ARMS = {
    "mansio": (False, False),
    "mansio_elastic_only": (False, True),
    "mansio_readiness_only": (True, False),
    "mansio_readiness": (True, True),
}
AXES = (
    "registered_n", "active_n", "overlap", "ready_tasks", "arrival", "history",
    "cpu_cores", "shards", "db_workers", "work_workers", "max_inflight", "faults",
)
FEATURES = (
    "intercept", "log_registered_n", "log_active_n", "overlap", "log_ready_tasks",
    "arrival_bursty", "arrival_skewed", "history", "log_cpu_cores", "log_shards",
    "log_db_workers", "log_work_workers", "log_max_inflight", "faults",
    "readiness", "elastic",
)


class CostError(ValueError):
    """An input or protocol contract is not usable as evidence."""


def _finite(value: Any, label: str, *, nonnegative: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CostError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result) or (nonnegative and result < 0):
        raise CostError(f"{label} must be finite and nonnegative")
    return result


def _integer(value: Any, label: str, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CostError(f"{label} must be an integer")
    if (positive and value < 1) or (not positive and value < 0):
        raise CostError(f"{label} has invalid sign")
    return value


def _reject_constant(value: str) -> None:
    raise CostError(f"non-finite JSON number: {value}")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, json.JSONDecodeError) as exc:
        raise CostError(f"cannot read {path}: {exc}") from exc


def _validate_cell(value: Any, path: Path) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("cell_id"), str):
        raise CostError(f"{path} is not a merged Core cell result")
    cell = value["cell"]
    if not isinstance(cell, dict) or cell.get("system") not in ARMS:
        raise CostError(f"{path}: unsupported or missing arm")
    system = cell["system"]
    cost = value.get("n3_cost")
    if not isinstance(cost, dict) or cost.get("schema_version") != 1:
        raise CostError(f"{path}: missing n3_cost schema_version=1")
    if cost.get("verified_tasks") != value.get("counts", {}).get("verified"):
        raise CostError(f"{path}: verified_tasks does not match counts.verified")
    _integer(cost["verified_tasks"], f"{path}: verified_tasks", positive=True)
    arm = cost.get("arm")
    if not isinstance(arm, dict) or set(arm) != {"readiness", "elastic", "local_write_admission"}:
        raise CostError(f"{path}: incomplete arm identity")
    if any(not isinstance(arm[key], bool) for key in arm):
        raise CostError(f"{path}: arm flags must be boolean")
    if (arm["readiness"], arm["elastic"]) != ARMS[system]:
        raise CostError(f"{path}: arm flags disagree with system name")
    axes = cost.get("axes")
    if not isinstance(axes, dict) or set(axes) != set(AXES):
        raise CostError(f"{path}: axes do not match the N3 schema")
    for key in AXES:
        if key == "arrival":
            if axes[key] not in {"uniform", "bursty", "skewed"}:
                raise CostError(f"{path}: invalid arrival")
        elif key == "max_inflight":
            if axes[key] is not None:
                _integer(axes[key], f"{path}: max_inflight", positive=True)
        elif key in {"registered_n", "active_n", "history", "cpu_cores", "shards", "db_workers", "work_workers", "faults"}:
            _integer(axes[key], f"{path}: {key}", positive=key in {"registered_n", "active_n", "cpu_cores", "shards", "db_workers", "work_workers"})
        else:
            _finite(axes[key], f"{path}: {key}")
    if not 0 <= axes["overlap"] <= 1:
        raise CostError(f"{path}: overlap outside [0,1]")
    if axes["registered_n"] != cell.get("n"):
        raise CostError(f"{path}: registered_n disagrees with cell.n")
    expected_shards = cell.get("n") if cell.get("shards") == 0 else cell.get("shards")
    if axes["shards"] != expected_shards:
        raise CostError(f"{path}: shards disagrees with cell")
    if axes["faults"] != len(value.get("fault_log", [])):
        raise CostError(f"{path}: faults disagrees with fault_log")
    components = cost.get("cpu_ms_per_verified_task")
    if not isinstance(components, dict) or set(components) != set(COMPONENTS):
        raise CostError(f"{path}: incomplete CPU components")
    for key in COMPONENTS:
        _finite(components[key], f"{path}: {key}")
    total = _finite(cost.get("total_cpu_ms_per_verified_task"), f"{path}: total CPU")
    if abs(sum(float(components[key]) for key in COMPONENTS) - total) > 0.000001:
        raise CostError(f"{path}: components do not sum to total")
    reconciliation = cost.get("reconciliation")
    reconciliation_required = {
        "shard_cpu_ms_per_verified_task", "producer_cpu_ms_per_verified_task",
        "parent_monitor_cpu_ms_per_verified_task",
        "producer_write_arrival_cpu_ms_per_verified_task",
        "unattributed_cpu_ms_per_verified_task",
    }
    if not isinstance(reconciliation, dict) or not reconciliation_required <= set(reconciliation):
        raise CostError(f"{path}: incomplete CPU reconciliation")
    if set(reconciliation) != reconciliation_required:
        raise CostError(f"{path}: reconciliation must contain exactly the schema-v1 keys")
    shard = _finite(reconciliation["shard_cpu_ms_per_verified_task"], f"{path}: shard CPU")
    producer = _finite(reconciliation["producer_cpu_ms_per_verified_task"], f"{path}: producer CPU")
    parent = _finite(reconciliation["parent_monitor_cpu_ms_per_verified_task"], f"{path}: parent CPU")
    producer_parts = reconciliation["producer_write_arrival_cpu_ms_per_verified_task"]
    if not isinstance(producer_parts, dict) or set(producer_parts) != {"write_txn", "arrival_dispatch"}:
        raise CostError(f"{path}: incomplete producer write/arrival attribution")
    write = _finite(producer_parts["write_txn"], f"{path}: producer write CPU")
    arrival = _finite(producer_parts["arrival_dispatch"], f"{path}: producer arrival CPU")
    unattributed = _finite(
        reconciliation["unattributed_cpu_ms_per_verified_task"], f"{path}: unattributed CPU"
    )
    if unattributed != 0:
        raise CostError(f"{path}: unattributed CPU is not allowed")
    measured = _finite(value.get("resources", {}).get("cpu_per_verified_task_ms"), f"{path}: Core CPU/task")
    if abs(shard + producer - measured) > 0.001:
        raise CostError(f"{path}: shard+producer CPU does not reconcile to Core CPU/task")
    if abs(shard + producer + parent - total) > 0.001:
        raise CostError(f"{path}: six components do not reconcile to all-process CPU")
    if "parent_cpu_s_total" in value:
        parent_seconds = _finite(value["parent_cpu_s_total"], f"{path}: parent_cpu_s_total")
        expected_parent = 1000.0 * parent_seconds / cost["verified_tasks"]
        if abs(parent - expected_parent) > 0.001:
            raise CostError(f"{path}: parent monitor CPU does not reconcile to parent_cpu_s_total")
    if write + arrival > producer + 0.001:
        raise CostError(f"{path}: producer write/arrival CPU exceeds producer CPU")
    if write > float(components["txn"]) + 0.001 or arrival > float(components["dispatch"]) + 0.001:
        raise CostError(f"{path}: producer attribution exceeds its component")
    lifecycle = cost.get("lifecycle")
    if lifecycle is not None:
        lifecycle_required = {
            "cpu_ms_per_verified_task",
            "startup_import",
            "dump_serialization",
            "parent_monitor",
        }
        if not isinstance(lifecycle, dict) or set(lifecycle) != lifecycle_required:
            raise CostError(f"{path}: incomplete lifecycle diagnostics")
        lifecycle_values = {
            key: _finite(lifecycle[key], f"{path}: lifecycle {key}") for key in lifecycle_required
        }
        subtotal = lifecycle_values["cpu_ms_per_verified_task"]
        parts = sum(lifecycle_values[part] for part in LIFECYCLE_PARTS)
        if abs(subtotal - parts) > 0.001:
            raise CostError(f"{path}: lifecycle subtotal does not equal its subparts")
        if subtotal > float(components["dispatch"]) + 0.001:
            raise CostError(f"{path}: lifecycle CPU exceeds dispatch")
        if lifecycle_values["parent_monitor"] > parent + 0.001:
            raise CostError(f"{path}: lifecycle parent monitor exceeds parent CPU")
        if abs(lifecycle_values["parent_monitor"] - parent) > 0.001:
            raise CostError(f"{path}: lifecycle parent monitor does not match reconciliation")
    _finite(cost.get("ready_wait_p99_ms"), f"{path}: ready_wait_p99_ms")
    if cost["ready_wait_p99_ms"] != value.get("ready_wait_ms", {}).get("p99"):
        raise CostError(f"{path}: ready_wait_p99_ms disagrees with Core output")
    if value.get("protocol_clean") is not True:
        raise CostError(f"{path}: cell is not protocol-clean")
    return value


def load_cells(root: str | Path) -> list[dict[str, Any]]:
    """Read and validate every merged JSON cell in *root*, without executing code."""
    directory = Path(root)
    if not directory.is_dir():
        raise CostError(f"not a result directory: {directory}")
    paths = sorted(directory.glob("*.json"))
    if not paths:
        raise CostError(f"no merged Core JSON cells in {directory}")
    cells = [_validate_cell(_read_json(path), path) for path in paths]
    ids = [cell["cell_id"] for cell in cells]
    if len(ids) != len(set(ids)):
        raise CostError("duplicate cell_id in result root")
    return cells


def _read_split(path: str | Path) -> dict[str, list[str]]:
    value = _read_json(Path(path))
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise CostError("split must have schema_version=1")
    if set(value) != {"schema_version", "calibration", "held_out"}:
        raise CostError("split has unknown or missing fields")
    result: dict[str, list[str]] = {}
    for key in ("calibration", "held_out"):
        items = value[key]
        if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            raise CostError(f"split {key} must be a list of cell IDs")
        if len(items) != len(set(items)):
            raise CostError(f"split {key} contains duplicates")
        result[key] = items
    if set(result["calibration"]) & set(result["held_out"]):
        raise CostError("calibration and held-out cells overlap")
    return result


def _load_split(path: str | Path, cells: list[dict[str, Any]]) -> dict[str, list[str]]:
    result = _read_split(path)
    ids = {cell["cell_id"] for cell in cells}
    if set(result["calibration"]) | set(result["held_out"]) != ids:
        raise CostError("split must assign every input cell exactly once")
    if len(result["calibration"]) < 48 or len(result["held_out"]) < 24:
        raise CostError("formal split requires at least 48 calibration and 24 held-out cells")
    return result


def _features(cell: dict[str, Any]) -> list[float]:
    axes = cell["n3_cost"]["axes"]
    arrival = axes["arrival"]
    return [
        1.0,
        math.log1p(axes["registered_n"]),
        math.log1p(axes["active_n"]),
        axes["overlap"],
        math.log1p(axes["ready_tasks"]),
        float(arrival == "bursty"),
        float(arrival == "skewed"),
        float(axes["history"]),
        math.log1p(axes["cpu_cores"]),
        math.log1p(axes["shards"]),
        math.log1p(axes["db_workers"]),
        math.log1p(axes["work_workers"]),
        math.log1p(axes["max_inflight"] or 0),
        float(axes["faults"]),
        float(cell["n3_cost"]["arm"]["readiness"]),
        float(cell["n3_cost"]["arm"]["elastic"]),
    ]


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Solve a small dense system with partial pivoting."""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda row: abs(a[row][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise CostError("singular calibration system")
        a[col], a[pivot] = a[pivot], a[col]
        scale = a[col][col]
        a[col] = [value / scale for value in a[col]]
        for row in range(n):
            if row == col:
                continue
            scale = a[row][col]
            if scale:
                a[row] = [x - scale * y for x, y in zip(a[row], a[col])]
    return [a[row][-1] for row in range(n)]


def _fit(calibration: list[dict[str, Any]]) -> dict[str, Any]:
    raw = [_features(cell) for cell in calibration]
    means = [0.0] * len(FEATURES)
    scales = [1.0] * len(FEATURES)
    for col in range(1, len(FEATURES)):
        means[col] = sum(row[col] for row in raw) / len(raw)
        variance = sum((row[col] - means[col]) ** 2 for row in raw) / len(raw)
        scales[col] = math.sqrt(variance) or 1.0
    x = [[1.0 if col == 0 else (row[col] - means[col]) / scales[col]
          for col in range(len(FEATURES))] for row in raw]
    targets = [
        [cell["n3_cost"]["cpu_ms_per_verified_task"][component] for component in COMPONENTS]
        + [cell["n3_cost"]["ready_wait_p99_ms"]]
        for cell in calibration
    ]
    size = len(FEATURES)
    gram = [[sum(row[i] * row[j] for row in x) + (1.0 if i == j and i else 0.0)
             for j in range(size)] for i in range(size)]
    coefficients: list[list[float]] = []
    for target in range(len(COMPONENTS) + 1):
        rhs = [sum(row[i] * values[target] for row, values in zip(x, targets))
               for i in range(size)]
        coefficients.append(_solve(gram, rhs))
    return {"features": list(FEATURES), "ridge": 1.0, "means": means, "scales": scales,
            "coefficients": coefficients, "targets": list(COMPONENTS) + ["ready_wait_p99_ms"]}


def _predict(model: dict[str, Any], cell: dict[str, Any]) -> list[float]:
    raw = _features(cell)
    x = [1.0 if col == 0 else (raw[col] - model["means"][col]) / model["scales"][col]
         for col in range(len(FEATURES))]
    return [max(0.0, sum(a * b for a, b in zip(row, x))) for row in model["coefficients"]]


def _median(values: Iterable[float]) -> float:
    values = sorted(values)
    if not values:
        return float("nan")
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        rank = (start + 1 + end) / 2
        for i in order[start:end]:
            result[i] = rank
        start = end
    return result


def _spearman(observed: list[float], predicted: list[float]) -> float:
    if len(observed) < 3 or len(set(observed)) < 2 or len(set(predicted)) < 2:
        return float("nan")
    x, y = _ranks(observed), _ranks(predicted)
    mx, my = sum(x) / len(x), sum(y) / len(y)
    numerator = sum((a - mx) * (b - my) for a, b in zip(x, y))
    denominator = math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))
    return numerator / denominator if denominator else float("nan")


def _percentage_errors(observed: list[float], predicted: list[float]) -> list[float]:
    return [100 * abs(p - o) / o if o else (0.0 if p == 0 else float("inf"))
            for o, p in zip(observed, predicted)]


def _cost_validation(cells: list[dict[str, Any]], split: dict[str, list[str]]) -> dict[str, Any]:
    by_id = {cell["cell_id"]: cell for cell in cells}
    calibration = [by_id[item] for item in split["calibration"]]
    held_out = [by_id[item] for item in split["held_out"]]
    model = _fit(calibration)
    observed = [cell["n3_cost"]["total_cpu_ms_per_verified_task"] for cell in held_out]
    predictions = [_predict(model, cell) for cell in held_out]
    predicted = [sum(values[:len(COMPONENTS)]) for values in predictions]
    total_errors = _percentage_errors(observed, predicted)
    component_errors: dict[str, float | None] = {}
    for index, component in enumerate(COMPONENTS):
        actual = [cell["n3_cost"]["cpu_ms_per_verified_task"][component] for cell in held_out]
        estimate = [values[index] for values in predictions]
        errors = [100 * abs(p - o) / o for o, p in zip(actual, estimate) if o > 0]
        component_errors[component] = _median(errors) if errors else None
    tail_observed = [cell["n3_cost"]["ready_wait_p99_ms"] for cell in held_out]
    tail_predicted = [values[-1] for values in predictions]
    tail_errors = _percentage_errors(tail_observed, tail_predicted)
    rho = _spearman(observed, predicted)
    passed = (
        _median(total_errors) <= 20 and max(total_errors) <= 35
        and all(value is None or value <= 25 for value in component_errors.values())
        and math.isfinite(_median(tail_errors)) and _median(tail_errors) <= 35
        and math.isfinite(rho) and rho >= 0.90
    )
    return {
        "calibration_cells": len(calibration), "held_out_cells": len(held_out),
        "model": model, "held_out": [
            {"cell_id": cell["cell_id"], "observed_cpu_ms": observed[i],
             "predicted_cpu_ms": predicted[i], "ape_percent": _json_error(total_errors[i]),
             "observed_ready_wait_p99_ms": tail_observed[i],
             "predicted_ready_wait_p99_ms": tail_predicted[i]}
            for i, cell in enumerate(held_out)
        ],
        "total_mape_percent": _json_error(_median(total_errors)),
        "total_max_ape_percent": _json_error(max(total_errors)),
        "component_median_ape_percent": component_errors,
        "ready_wait_p99_mape_percent": _json_error(_median(tail_errors)),
        "spearman_rho": _json_error(rho),
        "passed": passed,
    }


def _match_key(
    cell: dict[str, Any], *, exclude: str | None = None, include_dynamic: bool = False
) -> tuple[Any, ...]:
    axes = cell["n3_cost"]["axes"]
    dynamic = {"active_n", "overlap", "ready_tasks"}
    values = {key: axes[key] for key in AXES if include_dynamic or key not in dynamic}
    values["seed"] = cell["cell"]["seed"]
    values["system"] = cell["cell"]["system"]
    values["local_write_admission"] = cell["n3_cost"]["arm"]["local_write_admission"]
    if exclude is not None:
        values.pop(exclude, None)
    return tuple(sorted(values.items()))


def _metric(cell: dict[str, Any], name: str) -> float:
    if name == "throughput_tps":
        value = cell["timing"]["throughput_tps"]
    elif name == "cpu_ms":
        value = cell["resources"]["cpu_per_verified_task_ms"]
    elif name == "ready_wait_p99_ms":
        value = cell["ready_wait_ms"]["p99"]
    else:
        raise KeyError(name)
    return _finite(value, f"{cell['cell_id']}: {name}")


def _json_error(value: float) -> float | None:
    return value if math.isfinite(value) else None


def factorial_table(cells: list[dict[str, Any]]) -> dict[str, Any]:
    """Return per-seed 2x2 main effects and interaction for three metrics."""
    groups: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = defaultdict(dict)
    for cell in cells:
        key = _match_key(cell, exclude="system")
        # Every configured axis, including max_inflight, must match. Core must
        # export an effective common bound for the off/off factorial arm.
        arm = cell["cell"]["system"]
        if arm in groups[key]:
            raise CostError(f"duplicate factorial cell for {arm} in {key}")
        groups[key][arm] = cell
    rows: list[dict[str, Any]] = []
    incomplete = 0
    for group in groups.values():
        if set(group) != set(ARMS):
            incomplete += 1
            continue
        for metric in ("throughput_tps", "cpu_ms", "ready_wait_p99_ms"):
            values = {arm: _metric(cell, metric) for arm, cell in group.items()}
            base = values["mansio"]
            r = values["mansio_readiness_only"]
            e = values["mansio_elastic_only"]
            both = values["mansio_readiness"]
            r_main = ((r - base) + (both - e)) / 2
            e_main = ((e - base) + (both - r)) / 2
            interaction = both - r - e + base
            threshold = 0.10 * abs(base)
            rows.append({
                "n": group["mansio"]["n3_cost"]["axes"]["registered_n"],
                "seed": group["mansio"]["cell"]["seed"], "metric": metric,
                "baseline": base, "readiness_only": r, "elastic_only": e, "combined": both,
                "readiness_main": r_main, "elastic_main": e_main, "interaction": interaction,
                "detectable_readiness": abs(r_main) >= threshold,
                "detectable_elastic": abs(e_main) >= threshold,
                "combined_explained": abs(interaction) <= threshold,
            })
    return {"rows": rows, "incomplete_groups": incomplete,
            "criteria": "main effects >=10% baseline; interaction <=10% baseline"}


def lifecycle_sensitivity(cells: list[dict[str, Any]]) -> dict[str, Any]:
    """Report lifecycle diagnostics without changing Core or dispatch metrics."""
    rows = []
    for cell in cells:
        cost = cell["n3_cost"]
        lifecycle = cost.get("lifecycle")
        dispatch = float(cost["cpu_ms_per_verified_task"]["dispatch"])
        subtotal = None if lifecycle is None else float(lifecycle["cpu_ms_per_verified_task"])
        rows.append({
            "cell_id": cell["cell_id"],
            "lifecycle_available": lifecycle is not None,
            "dispatch_ms_per_verified_task": dispatch,
            "lifecycle_subtotal_ms_per_verified_task": subtotal,
            "dispatch_excluding_lifecycle_ms_per_verified_task": (
                None if subtotal is None else dispatch - subtotal
            ),
            "startup_import_ms_per_verified_task": (
                None if lifecycle is None else lifecycle["startup_import"]
            ),
            "dump_serialization_ms_per_verified_task": (
                None if lifecycle is None else lifecycle["dump_serialization"]
            ),
            "parent_monitor_ms_per_verified_task": (
                None if lifecycle is None else lifecycle["parent_monitor"]
            ),
        })
    return {"cells": rows, "available_cells": sum(row["lifecycle_available"] for row in rows)}


def admission_table(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Report the measured envelope; deliberately choose no default."""
    rows = []
    for cell in cells:
        axes = cell["n3_cost"]["axes"]
        rows.append({
            "cell_id": cell["cell_id"], "n": axes["registered_n"], "seed": cell["cell"]["seed"],
            "max_inflight": axes["max_inflight"],
            "local_write_admission": cell["n3_cost"]["arm"]["local_write_admission"],
            "claimed_max": _finite(cell["backlog"]["claimed_max"], f"{cell['cell_id']}: claimed_max"),
            "multi_claim_tasks": _finite(cell["counts"].get("multi_claim_tasks", 0), f"{cell['cell_id']}: multi_claim_tasks"),
            "ready_wait_p99_ms": _metric(cell, "ready_wait_p99_ms"),
            "cpu_ms": _metric(cell, "cpu_ms"),
        })
    return sorted(rows, key=lambda row: (row["n"], row["seed"], str(row["max_inflight"])))


def resource_table(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Emit matched one-factor rows, without selecting a resource default."""
    factors = ("db_workers", "work_workers", "shards", "cpu_cores")
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for cell in cells:
        key = tuple((key, value) for key, value in _match_key(cell, include_dynamic=True)
                    if key not in factors)
        grouped[key].append(cell)
    rows = []
    for group in grouped.values():
        seen: set[tuple[Any, ...]] = set()
        for cell in group:
            signature = _match_key(cell, include_dynamic=True)
            if signature in seen:
                raise CostError(f"duplicate resource cell for {cell['cell_id']}")
            seen.add(signature)
        varying = [factor for factor in factors if len({cell["n3_cost"]["axes"][factor] for cell in group}) > 1]
        if len(varying) != 1:
            continue
        factor = varying[0]
        for cell in group:
            axes = cell["n3_cost"]["axes"]
            rows.append({"cell_id": cell["cell_id"], "factor": factor, "value": axes[factor],
                         "n": axes["registered_n"], "seed": cell["cell"]["seed"],
                         "throughput_tps": _metric(cell, "throughput_tps"),
                         "cpu_ms": _metric(cell, "cpu_ms"),
                         "ready_wait_p99_ms": _metric(cell, "ready_wait_p99_ms")})
    return sorted(rows, key=lambda row: (row["factor"], row["n"], row["seed"], str(row["value"])))


def _input_hashes(root: str | Path) -> tuple[str, dict[str, str]]:
    combined = hashlib.sha256()
    per_cell: dict[str, str] = {}
    for path in sorted(Path(root).glob("*.json")):
        data = path.read_bytes()
        combined.update(data)
        value = json.loads(data)
        per_cell[value["cell_id"]] = hashlib.sha256(data).hexdigest()
    return combined.hexdigest(), per_cell


def _descriptive_groups(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = (
        "system", "n", "arrival", "history", "max_inflight", "db_workers",
        "work_workers", "shards", "cpu_cores",
    )
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for cell in cells:
        axes = cell["n3_cost"]["axes"]
        values = {
            "system": cell["cell"]["system"], "n": axes["registered_n"],
            "arrival": axes["arrival"], "history": axes["history"],
            "max_inflight": axes["max_inflight"], "db_workers": axes["db_workers"],
            "work_workers": axes["work_workers"], "shards": axes["shards"],
            "cpu_cores": axes["cpu_cores"],
        }
        grouped[tuple(values[key] for key in keys)].append(cell)
    rows = []
    for key, group in sorted(grouped.items(), key=lambda item: repr(item[0])):
        metrics = {}
        for name in ("throughput_tps", "cpu_ms", "ready_wait_p99_ms"):
            values = [_metric(cell, name) for cell in group]
            metrics[name] = {"median": _median(values), "min": min(values), "max": max(values)}
        rows.append({
            "configuration": dict(zip(keys, key)),
            "count": len(group),
            "seeds": sorted(cell["cell"]["seed"] for cell in group),
            "metrics": metrics,
            "component_cpu_ms_median": {
                component: _median([
                    float(cell["n3_cost"]["cpu_ms_per_verified_task"][component])
                    for cell in group
                ])
                for component in COMPONENTS
            },
        })
    return rows


def calibration_only_descriptive(root: str | Path, split_path: str | Path) -> dict[str, Any]:
    """Describe exactly the declared clean calibration subset; never fit or validate."""
    cells = load_cells(root)
    split = _read_split(split_path)
    ids = {cell["cell_id"] for cell in cells}
    if (
        len(cells) != 48 or len(split["calibration"]) != 48
        or ids != set(split["calibration"])
    ):
        raise CostError("calibration-only mode requires exactly the 48 declared calibration cell IDs")
    input_hash, cell_hashes = _input_hashes(root)
    rows = []
    for cell in sorted(cells, key=lambda value: value["cell_id"]):
        axes = cell["n3_cost"]["axes"]
        rows.append({
            "cell_id": cell["cell_id"],
            "system": cell["cell"]["system"],
            "seed": cell["cell"]["seed"],
            "n": axes["registered_n"],
            "arrival": axes["arrival"],
            "history": axes["history"],
            "active_n": axes["active_n"],
            "overlap": axes["overlap"],
            "ready_tasks": axes["ready_tasks"],
            "shards": axes["shards"],
            "cpu_cores": axes["cpu_cores"],
            "db_workers": axes["db_workers"],
            "work_workers": axes["work_workers"],
            "max_inflight": axes["max_inflight"],
            "verified_tasks": cell["counts"]["verified"],
            "throughput_tps": _metric(cell, "throughput_tps"),
            "cpu_ms_per_verified_task": _metric(cell, "cpu_ms"),
            "ready_wait_p99_ms": _metric(cell, "ready_wait_p99_ms"),
            "claimed_max": _finite(cell["backlog"]["claimed_max"], f"{cell['cell_id']}: claimed_max"),
            "multi_claim_tasks": _finite(cell["counts"].get("multi_claim_tasks", 0), f"{cell['cell_id']}: multi_claim_tasks"),
            "cpu_components_ms_per_verified_task": {
                component: float(cell["n3_cost"]["cpu_ms_per_verified_task"][component])
                for component in COMPONENTS
            },
        })
    return {
        "schema_version": 1,
        "scope": CALIBRATION_ONLY_SCOPE,
        "calibration_cells": len(cells),
        "held_out_cells": 0,
        "cell_ids": sorted(ids),
        "input_sha256": input_hash,
        "cell_sha256": cell_hashes,
        "split_sha256": hashlib.sha256(Path(split_path).read_bytes()).hexdigest(),
        "cells": rows,
        "groups": _descriptive_groups(cells),
        "lifecycle": lifecycle_sensitivity(cells),
        "admission": admission_table(cells),
        "resources": resource_table(cells),
    }


def analyze(root: str | Path, split_path: str | Path) -> dict[str, Any]:
    """Validate a complete result set and produce all prospective N3 tables."""
    cells = load_cells(root)
    split = _load_split(split_path, cells)
    return {
        "schema_version": 1,
        "input_sha256": hashlib.sha256(
            b"".join(path.read_bytes() for path in sorted(Path(root).glob("*.json")))
        ).hexdigest(),
        "cost_model": _cost_validation(cells, split),
        "lifecycle": lifecycle_sensitivity(cells),
        "factorial": factorial_table(cells),
        "admission": admission_table(cells),
        "resources": resource_table(cells),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="directory of merged Core cell JSON files")
    parser.add_argument("--split", type=Path, required=True, help="explicit calibration/held-out JSON")
    parser.add_argument("--output", type=Path, required=True, help="summary JSON outside raw root")
    parser.add_argument(
        "--calibration-only", action="store_true",
        help="describe exactly 48 declared clean calibration cells; no fitting or held-out claim",
    )
    args = parser.parse_args(argv)
    if args.calibration_only:
        result = calibration_only_descriptive(args.root, args.split)
    else:
        result = analyze(args.root, args.split)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if args.calibration_only:
        print(json.dumps({"output": str(args.output), "scope": result["scope"], "calibration_cells": 48}))
    else:
        print(json.dumps({"output": str(args.output), "cost_model_passed": result["cost_model"]["passed"]}))
    return 0
