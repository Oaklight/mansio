from __future__ import annotations

import json
from pathlib import Path

from research.claude_native_compare.build_corrections import classify_main

ROOT = Path(__file__).resolve().parents[3]


def test_classify_main_rubric_tie_break() -> None:
    assert (
        classify_main(
            literature_valid=7,
            report_exists=True,
            report_elements=5,
            fabricated_citations=False,
            bad_paths=0,
            unresolved_paths=0,
        )
        == "FULL"
    )
    # A iteration-2-like: report present but citation defects -> PARTIAL.
    assert (
        classify_main(
            literature_valid=7,
            report_exists=True,
            report_elements=5,
            fabricated_citations=False,
            bad_paths=2,
            unresolved_paths=27,
        )
        == "PARTIAL"
    )
    # B iteration-2-like: 7/7 evidence valid but no report -> FAILED wins.
    assert (
        classify_main(
            literature_valid=7,
            report_exists=False,
            report_elements=0,
            fabricated_citations=False,
            bad_paths=0,
            unresolved_paths=0,
        )
        == "FAILED"
    )
    # C iteration-2-like: fewer than 7 valid -> FAILED.
    assert (
        classify_main(
            literature_valid=2,
            report_exists=False,
            report_elements=0,
            fabricated_citations=False,
            bad_paths=0,
            unresolved_paths=0,
        )
        == "FAILED"
    )
    assert (
        classify_main(
            literature_valid=7,
            report_exists=True,
            report_elements=5,
            fabricated_citations=True,
            bad_paths=0,
            unresolved_paths=0,
        )
        == "FAILED"
    )


def test_committed_corrections_artifacts_have_relative_paths_and_expected_fields() -> None:
    corrections_dir = ROOT / "research" / "claude_native_compare" / "corrections"
    text = (corrections_dir / "corrections.json").read_text(encoding="utf-8")
    assert "/home/" not in text
    data = json.loads(text)
    assert data["old_results_immutable"] is True
    assert "no live model rerun" in data["scope"]
    assert data["report_classifications"]["iteration2_final"] == {
        "A_native": "PARTIAL",
        "B_mansio": "FAILED",
        "C_hybrid": "FAILED",
    }
    assert data["per_entry_citation_binding"]["corrected_summary"]["iteration2"][
        "A_native"
    ]["bad_paths"] == 2
    assert data["model_provenance"]["iteration2"]["per_arm"]["B_mansio"][
        "authoritative_message_models"
    ] == ["muse-spark-bf16"]
    assert data["model_provenance"]["iteration2"]["per_arm"]["B_mansio"][
        "banner_or_reported_model_usage"
    ] == ["muse-spark-open"]
    assert data["relocated_manifests"]["old_manifests_rewritten"] is False
    assert data["relocated_manifests"]["all_verified_strict"] is True
    assert data["relocated_manifests"]["raw_fabricated"] is False
    for name in (
        "citation_audit_iteration1_per_entry.json",
        "citation_audit_iteration2_per_entry.json",
        "manifest_relocation_verification.json",
    ):
        assert (corrections_dir / name).is_file()
