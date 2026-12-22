#!/usr/bin/env python3
"""Build post-merge corrective audit artifacts from immutable results.

This script does not rerun live model arms and does not modify raw archives or
old result files. It derives explicit correction records for:
- per-entry citation binding (old merged-repo counts vs corrected audit files),
- model provenance fields (requested alias vs authoritative message.model),
- synthetic-event skip scope,
- budget and unknown-cost semantics,
- relocated manifest verification (read from verify_manifests output),
- final report classifications with a deterministic tie-break rule.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from research.claude_native_compare.verify_manifests import verify_tree


def classify_main(
    *,
    literature_valid: int,
    report_exists: bool,
    report_elements: int,
    fabricated_citations: bool,
    bad_paths: int,
    unresolved_paths: int,
) -> str:
    """Deterministic rubric: failure clauses take precedence over partial."""
    if literature_valid < 7 or not report_exists or fabricated_citations:
        return "FAILED"
    if report_elements < 5 or bad_paths > 0 or unresolved_paths > 0:
        return "PARTIAL"
    return "FULL"


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _raw_snapshot_synthetic_counts(arm_dir: Path) -> int:
    count = 0
    for sub in ("native_raw", "pre_kill_raw"):
        root = arm_dir / sub
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (
                    event.get("type") == "assistant"
                    and (event.get("message") or {}).get("model") == "<synthetic>"
                ):
                    count += 1
    return count


def _synthetic_counts(results_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for arm_dir in sorted(p for p in results_dir.iterdir() if p.is_dir()):
        if arm_dir.name.startswith("preflight"):
            continue
        summary_path = arm_dir / "run_summary.json"
        if not summary_path.is_file():
            continue
        summary = _load(summary_path)
        counts: dict[str, Any] = {}
        for key in ("metrics_pre_cleanup", "metrics", "final_metrics"):
            metrics = summary.get(key) or {}
            if "synthetic_assistant_events_skipped" in metrics:
                counts[key] = metrics["synthetic_assistant_events_skipped"]
        recovery = summary.get("recovery") or {}
        for key in ("initial_metrics", "resume_metrics", "resume_final_metrics"):
            metrics = recovery.get(key) or {}
            if "synthetic_assistant_events_skipped" in metrics:
                counts[key] = metrics["synthetic_assistant_events_skipped"]
        if arm_dir.name.startswith("B_"):
            out[arm_dir.name] = "not_applicable_to_claude_p_worker_pipeline"
            continue
        raw_count = _raw_snapshot_synthetic_counts(arm_dir)
        if counts:
            out[arm_dir.name] = {
                "harness_recorded_skip_counts": counts,
                "raw_snapshot_synthetic_events": raw_count,
            }
        else:
            out[arm_dir.name] = {
                "harness_recorded_skip_counts": "not_recorded_by_iteration1_harness",
                "raw_snapshot_synthetic_events": raw_count,
                "old_harness_effect": (
                    "counted zero-usage <synthetic> assistant event as one assistant turn/model"
                    if raw_count
                    else "none_present"
                ),
            }
    return out


def _model_provenance(results_dir: Path, analysis: dict[str, Any]) -> dict[str, Any]:
    preflight_path = results_dir / "preflight" / "preflight_result.json"
    preflight = _load(preflight_path) if preflight_path.is_file() else {}
    per_arm: dict[str, Any] = {}
    for arm in (
        "A_native",
        "B_mansio",
        "C_hybrid",
        "A_recovery",
        "B_recovery",
        "C_recovery",
    ):
        arm_dir = results_dir / arm
        events_path = arm_dir / "events.jsonl"
        events = _events(events_path)
        message_models: set[str] = set()
        reported_models: set[str] = set()
        for event in events:
            if event.get("op") != "model_call":
                continue
            message_models.update(event.get("message_models") or [])
            reported_models.update(event.get("reported_models") or [])
        if not events:
            arm_analysis = (analysis.get("main_arms") or {}).get(arm) or (
                analysis.get("recovery") or {}
            ).get(arm) or {}
            for key in ("models", "model"):
                value = arm_analysis.get(key)
                if isinstance(value, list):
                    message_models.update(value)
        stderr_warning_files = 0
        raw_dir = arm_dir / "raw_calls"
        if raw_dir.is_dir():
            for raw_file in sorted(raw_dir.glob("*.json")):
                try:
                    raw = _load(raw_file)
                except Exception:  # noqa: BLE001
                    continue
                if "unrecognized_model" in str(raw.get("stderr_text") or ""):
                    stderr_warning_files += 1
        per_arm[arm] = {
            "requested_alias": "sonnet",
            "authoritative_message_models": sorted(message_models),
            "banner_or_reported_model_usage": sorted(reported_models),
            "raw_stderr_unrecognized_model_warning_files": stderr_warning_files,
        }
    return {
        "requested_alias": "sonnet",
        "authoritative_field": "assistant transcript message.model",
        "non_authoritative_banner_field": "CLI result modelUsage/banner uses muse-spark-open",
        "preflight_authoritative_message_models": preflight.get("authoritative_message_models"),
        "preflight_banner_identity_fields": preflight.get("banner_identity_fields"),
        "per_arm": per_arm,
        "note": (
            "Authoritative model provenance is transcript message.model "
            "(muse-spark-bf16). CLI modelUsage/banner muse-spark-open and B raw "
            "stderr unrecognized_model warnings are recorded separately; they "
            "are not evidence of a different response model."
        ),
    }


def _budget_cost(results_dir: Path, analysis: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    main_arms = analysis.get("main_arms") or {}
    recovery = analysis.get("recovery") or {}
    for arm in ("A_native", "B_mansio", "C_hybrid"):
        data = main_arms.get(arm) or {}
        out[arm] = {
            "budget_exceeded": data.get("budget_exceeded"),
            "tokens_total": data.get("tokens_total"),
            "gateway_cost_usd": data.get("gateway_cost_usd"),
            "model_cost_usd": data.get("model_cost_usd"),
            "has_unknown_model_cost": data.get("has_unknown_model_cost"),
            "cost_semantics": (
                "unknown/null"
                if data.get("gateway_cost_usd") is None and data.get("model_cost_usd") is None
                else "reported_partial_or_flagged"
            ),
        }
    for arm in ("A_recovery", "B_recovery", "C_recovery"):
        data = recovery.get(arm) or {}
        summary_path = results_dir / arm / "run_summary.json"
        summary = _load(summary_path) if summary_path.is_file() else {}
        recovery_summary = summary.get("recovery") or {}
        out[arm] = {
            "budget_exceeded_annotated": data.get("budget_exceeded"),
            "raw_summary_recovery_budget_exceeded": recovery_summary.get(
                "budget_exceeded"
            ),
            "raw_resume_wait_budget_exceeded": (
                recovery_summary.get("resume_wait") or {}
            ).get("budget_exceeded"),
            "unknown_cost": data.get("unknown_cost", summary.get("unknown_cost")),
            "unknown_tokens": (
                data.get("unknown_tokens")
                if data.get("unknown_tokens") is not None
                else (
                    summary.get("unknown_tokens")
                    if summary.get("unknown_tokens") is not None
                    else recovery_summary.get("unknown_tokens")
                )
            ),
            "resume_final_gateway_cost_usd": data.get("resume_final_gateway_cost_usd"),
            "model_cost_usd": data.get("model_cost_usd"),
            "cost_semantics": "killed_attempt_unknown_partial_resumed_cost_recorded",
        }
    return {
        "caps_main": {"wall_s": 900, "api_turns": 80, "tokens": 750000, "cost_usd": 8.0, "cli_invocations": 12},
        "caps_recovery": {"wall_s": 300, "api_turns": 20, "tokens": 150000, "cost_usd": 2.0, "cli_invocations": 4},
        "per_arm": out,
        "unknown_cost_rule": (
            "SIGKILL may interrupt an in-flight call; killed-phase usage/cost is "
            "unknown, not zero. Reported resumed-phase cost is partial only."
        ),
    }


def _iteration2_classification_inputs(
    results_dir: Path, corrected_audit: dict[str, Any] | None = None
) -> dict[str, Any]:
    out = {}
    corrected_audit = corrected_audit or {}
    for arm in ("A_native", "B_mansio", "C_hybrid"):
        new_audit = corrected_audit.get(arm, {"invalid_commits": []})
        arm_dir = results_dir / arm
        validation = _load(arm_dir / "postrun_validation.json")
        lit_tasks = [
            tid for tid in validation["tasks"] if tid != "T8_synthesis"
        ]
        lit_valid = sum(
            1
            for tid in lit_tasks
            if validation["tasks"][tid]["present"]
            and not validation["tasks"][tid]["errors"]
        )
        report = arm_dir / "report.md"
        report_text = report.read_text(encoding="utf-8") if report.is_file() else ""
        elements = sum(
            1
            for marker in (
                "Comparison Matrix",
                "Verified Citations",
                "Design Lessons",
                "Related Work",
                "Limits",
            )
            if marker.lower() in report_text.lower()
        )
        out[arm] = {
            "literature_valid": lit_valid,
            "literature_expected": 7,
            "report_exists": report.is_file(),
            "report_elements": elements,
            "fabricated_citations": bool(new_audit["invalid_commits"]),
        }
    return out


def build_corrections(repo_root: Path) -> dict[str, Any]:
    base = repo_root / "research" / "claude_native_compare"
    corrections_dir = base / "corrections"
    old1 = _load(base / "results" / "citation_audit.json")
    old2 = _load(base / "results_iteration2" / "citation_audit.json")
    new1 = _load(corrections_dir / "citation_audit_iteration1_per_entry.json")
    new2 = _load(corrections_dir / "citation_audit_iteration2_per_entry.json")
    analysis1 = _load(base / "results" / "analysis.json")
    analysis2 = _load(base / "results_iteration2" / "analysis.json")
    manifests = verify_tree(base / "results") | {"iteration2": verify_tree(base / "results_iteration2")}
    class_inputs = _iteration2_classification_inputs(base / "results_iteration2", new2)
    final2 = {}
    for arm, facts in class_inputs.items():
        new_audit = new2[arm]
        final2[arm] = classify_main(
            literature_valid=facts["literature_valid"],
            report_exists=facts["report_exists"],
            report_elements=facts["report_elements"],
            fabricated_citations=facts["fabricated_citations"],
            bad_paths=len(new_audit["bad_paths"]),
            unresolved_paths=new_audit["unresolved_paths_count"],
        )
    payload = {
        "scope": "post-merge audit corrections derived from immutable results; no live model rerun",
        "old_results_immutable": True,
        "corrections_directory": "research/claude_native_compare/corrections",
        "per_entry_citation_binding": {
            "old_audit": {
                "iteration1": "research/claude_native_compare/results/citation_audit.json",
                "iteration2": "research/claude_native_compare/results_iteration2/citation_audit.json",
            },
            "corrected_audit": {
                "iteration1": "research/claude_native_compare/corrections/citation_audit_iteration1_per_entry.json",
                "iteration2": "research/claude_native_compare/corrections/citation_audit_iteration2_per_entry.json",
            },
            "defect": "old extract_evidence merged commits/paths by repo name and path checks used all repo commits (cross-product), not each entry's own commit",
            "fix": "each repository entry is audited with its own commit/path binding; commit HTTP checks deduplicated by (repo, commit) while retaining entry bindings",
            "old_summary": {"iteration1": _audit_summary_from(old1), "iteration2": _audit_summary_from(old2)},
            "corrected_summary": {"iteration1": _audit_summary_from(new1), "iteration2": _audit_summary_from(new2)},
        },
        "model_provenance": {
            "iteration1": _model_provenance(base / "results", analysis1),
            "iteration2": _model_provenance(base / "results_iteration2", analysis2),
        },
        "synthetic_skip_scope": {
            "iteration1": _synthetic_counts(base / "results"),
            "iteration2": _synthetic_counts(base / "results_iteration2"),
            "note": (
                "Iteration-1 main arms contain 0 synthetic events; iteration-1 "
                "A_recovery and C_recovery each contain 1 zero-usage <synthetic> "
                "event that the old harness counted as an assistant turn/model "
                "(tokens unaffected). Iteration-2 harness skipped and recorded 0 "
                "in A/C main and 1 in A_recovery/C_recovery. B arms use claude -p "
                "events, not native transcript aggregation."
            ),
        },
        "budget_unknown_cost": {
            "iteration1": _budget_cost(base / "results", analysis1),
            "iteration2": _budget_cost(base / "results_iteration2", analysis2),
        },
        "relocated_manifests": {
            "statuses": manifests["statuses"] | manifests["iteration2"]["statuses"],
            "all_verified_strict": manifests["all_verified_strict"]
            and manifests["iteration2"]["all_verified_strict"],
            "all_verified_or_explicit": manifests["all_verified_or_explicit"]
            and manifests["iteration2"]["all_verified_or_explicit"],
            "old_manifests_rewritten": False,
            "raw_fabricated": False,
            "note": "relocation mapping applied without rewriting historical manifests; missing raw files would be explicit and never reconstructed",
        },
        "report_classifications": {
            "iteration1_final_from_independent_audit": analysis1.get("independent_audit", {}).get("final_classifications"),
            "iteration2_final": final2,
            "iteration2_audited_proposed": analysis2.get("proposed_classifications"),
            "iteration2_inputs": class_inputs,
            "rule": "FAILED if literature_valid < 7 or no report or fabricated citations; else PARTIAL if report elements < 5 or any bad/unresolved citation; else FULL",
            "tie_break": "failure clauses take precedence over the partial clause; B_mansio iteration-2 is FAILED because no report was delivered despite 7/7 valid literature evidence",
            "recovery_classifications": {
                "iteration2": {
                    "A_recovery": "FAILED (resume timeout, no R1 evidence)",
                    "B_recovery": "PASS (fence-2 reclaim + valid R1 ACK; killed-attempt cost unknown)",
                    "C_recovery": "FAILED (kill before observed claim; resume token cap 150,522 > 150,000)",
                },
                "iteration1_from_independent_audit": (
                    analysis1.get("independent_audit") or {}
                ).get("recovery_classifications"),
            },
        },
    }
    return _relativize(payload, repo_root)


def _relativize(value: Any, root: Path) -> Any:
    prefix = str(root.resolve()) + os.sep
    if isinstance(value, str):
        return value.replace(prefix, "")
    if isinstance(value, list):
        return [_relativize(v, root) for v in value]
    if isinstance(value, dict):
        return {
            (k.replace(prefix, "") if isinstance(k, str) else k): _relativize(v, root)
            for k, v in value.items()
        }
    return value


def _audit_summary_from(data: dict[str, Any]) -> dict[str, Any]:
    out = {}
    keys = (
        "unique_urls",
        "bad_urls",
        "repo_entries",
        "unique_repos",
        "repository_entries",
        "commit_checks_count",
        "commit_strings_checked",
        "bad_commits",
        "invalid_commits",
        "unverified_commits",
        "path_checks_count",
        "bad_paths",
        "unresolved_paths_count",
    )
    for arm, value in data.items():
        row = {}
        for key in keys:
            if key in value:
                item = value[key]
                row[key] = len(item) if isinstance(item, (list, dict)) else item
        out[arm] = row
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()
    out_path = Path(args.out) if args.out else root / "research" / "claude_native_compare" / "corrections" / "corrections.json"
    payload = build_corrections(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out_path), "classification": payload["report_classifications"]["iteration2_final"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
