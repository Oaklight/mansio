"""Analysis for the frozen N1 handoff matrix; no model or network access."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from research.handoff.record import find_transcript_channels, state_completeness


def _duplicates(rows: list[dict[str, Any]], key: str = "message_id") -> int:
    counts = Counter(row[key] for row in rows)
    return sum(count - 1 for count in counts.values() if count > 1)


def analyze_observation(observation: dict[str, Any]) -> dict[str, Any]:
    """Derive metrics from one preserved raw observation."""
    oracle_records = observation.get("oracle_records", [])
    last_record = observation.get("last_record")
    state_record = oracle_records[-1] if oracle_records else last_record
    if state_record is None:
        state = {"required_state_bits": 0, "required_state_total": 7, "lost_required_state_bits": 7}
    else:
        state = state_completeness(state_record)
    committed = observation.get("committed_results", [])
    ack_events = observation.get("ack_events", [])
    acked = [event for event in ack_events if event.get("status") == "acked"]
    transcript_paths = list(observation.get("transcript_observations", []))
    for record in [*oracle_records, last_record]:
        if record is not None:
            transcript_paths.extend(find_transcript_channels(record))
    expected_steps = int(observation["expected_steps"])
    final_valid = bool(oracle_records) and all(
        record.get("step") == expected_steps
        and state_completeness(record)["lost_required_state_bits"] == 0
        for record in oracle_records
    )
    completion = final_valid and bool(observation.get("artifact_integrity", False))
    messages = observation.get("messages", [])
    orphan_lost = int(
        not oracle_records
        and any(row.get("status") in {"pending", "claimed"} for row in messages)
    )
    metrics = {
        **state,
        "completion": completion,
        "oracle_verified_completions": len(oracle_records) if completion else 0,
        "transcript_leakage_count": len(transcript_paths),
        "duplicate_committed_effects": _duplicates(committed),
        "duplicate_committed_acks": _duplicates(acked),
        "stale_ack_rejections": sum(
            event.get("status") == "stale"
            for event in observation.get("stale_events", [])
        ),
        "orphan_lost_tasks": orphan_lost,
        "artifact_integrity": bool(observation.get("artifact_integrity", False)),
        "adapter_invocations": int(observation.get("adapter_attempts", 0)),
        "external_effect_repetitions": max(0, int(observation.get("adapter_attempts", 0)) - expected_steps),
        "recovery_delay_ms": int(observation.get("recovery_delay_ms", 0)),
        "mechanical_handoff_latency_ms": int(observation.get("handoff_latency_ms", 0)),
    }
    metrics["clean"] = (
        completion
        and metrics["lost_required_state_bits"] == 0
        and metrics["transcript_leakage_count"] == 0
        and metrics["duplicate_committed_effects"] == 0
        and metrics["duplicate_committed_acks"] == 0
        and metrics["orphan_lost_tasks"] == 0
        and metrics["artifact_integrity"]
    )
    result = dict(observation)
    result["metrics"] = metrics
    return result


def _group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = [row["metrics"] for row in rows]
    return {
        "cells": len(rows),
        "clean_cells": sum(bool(item["clean"]) for item in metrics),
        "completion_cells": sum(bool(item["completion"]) for item in metrics),
        "lost_required_state_bits": sum(item["lost_required_state_bits"] for item in metrics),
        "transcript_leakage_count": sum(item["transcript_leakage_count"] for item in metrics),
        "duplicate_committed_effects": sum(item["duplicate_committed_effects"] for item in metrics),
        "duplicate_committed_acks": sum(item["duplicate_committed_acks"] for item in metrics),
        "stale_ack_rejections": sum(item["stale_ack_rejections"] for item in metrics),
        "orphan_lost_tasks": sum(item["orphan_lost_tasks"] for item in metrics),
        "artifact_integrity_all": all(item["artifact_integrity"] for item in metrics),
        "adapter_invocations": sum(item["adapter_invocations"] for item in metrics),
        "external_effect_repetitions": sum(item["external_effect_repetitions"] for item in metrics),
        "recovery_delay_ms": {"min": min(item["recovery_delay_ms"] for item in metrics), "max": max(item["recovery_delay_ms"] for item in metrics)},
        "mechanical_handoff_latency_ms": {"min": min(item["mechanical_handoff_latency_ms"] for item in metrics), "max": max(item["mechanical_handoff_latency_ms"] for item in metrics)},
        "cell_ids": [row["cell_id"] for row in rows],
    }


def summarize(raw: dict[str, Any]) -> dict[str, Any]:
    cells = raw.get("cells", [])
    groups: dict[str, Any] = {}
    for arm in ("durable", "manual"):
        for scenario in sorted({row["scenario"] for row in cells if row["arm"] == arm}):
            rows = [row for row in cells if row["arm"] == arm and row["scenario"] == scenario]
            groups[f"{arm}:{scenario}"] = _group(rows)
    durable = [row for row in cells if row["arm"] == "durable" and not row.get("control")]
    controls = [row for row in cells if row.get("control")]
    normal = [row for row in durable if row["scenario"] in {"direction_ab", "direction_ba"}]
    faults = [row for row in durable if row["scenario"] not in {"direction_ab", "direction_ba"}]
    manual_double = groups.get("manual:double_launch", {})
    manual_stale = groups.get("manual:stale_resume", {})
    durable_double = groups.get("durable:double_launch", {})
    durable_stale = groups.get("durable:stale_resume", {})
    transcript_control = next((row for row in controls if row.get("control") == "transcript_control"), None)
    missing_mutant = next((row for row in controls if row.get("control") == "missing_state_mutant"), None)
    h11 = bool(normal) and all(row["metrics"]["clean"] for row in normal)
    h12 = bool(faults) and all(
        row["metrics"]["duplicate_committed_effects"] == 0
        and row["metrics"]["duplicate_committed_acks"] == 0
        and row["metrics"]["orphan_lost_tasks"] == 0
        for row in faults
    ) and any(row["scenario"] == "stale_resume" and row["metrics"]["stale_ack_rejections"] >= 1 for row in faults)
    h13_distinction = (
        manual_double.get("duplicate_committed_effects", 0) > 0
        and manual_stale.get("duplicate_committed_effects", 0) > 0
        and durable_double.get("duplicate_committed_effects", 0) == 0
        and durable_stale.get("duplicate_committed_effects", 0) == 0
    )
    return {
        "schema_version": 1,
        "host": raw.get("host"),
        "formal": False,
        "live_calls": 0,
        "seeds": raw.get("seeds", []),
        "groups": groups,
        "hypotheses": {
            "H_N1.1_offline_supported": h11,
            "H_N1.2_offline_supported": h12,
            "H_N1.3_matched_distinction_observed": h13_distinction,
            "H_N1.4": "narrow semantic distinction only; no first-of-kind claim",
        },
        "controls": {
            "transcript_dependence_detected": bool(transcript_control and transcript_control["metrics"]["transcript_leakage_count"] > 0),
            "missing_required_state_mutant_detected": bool(missing_mutant and (not missing_mutant["metrics"]["completion"] or missing_mutant["metrics"]["lost_required_state_bits"] > 0)),
        },
        "offline_mechanism_pass": bool(
            durable
            and all(row["metrics"]["clean"] or row["scenario"] == "stale_resume" for row in durable)
            and h11 and h12 and h13_distinction
            and all(row["metrics"]["transcript_leakage_count"] == 0 for row in durable)
        ),
        "interpretation": "Deterministic offline mechanism evidence only; not live-model, lambda10/A7, speed, or superiority evidence. Negative manual controls are retained.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    raw = json.loads(args.raw.read_text(encoding="utf-8"))
    summary = summarize(raw)
    args.output.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
