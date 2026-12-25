"""Read-only checks for the partial 46590ed1 identity-pilot archive.

No build, model call, or network access occurs. A matching stripped size in
three scopes is not promoted to a general identity or comparability pass.
"""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from research.v1_scale.snugpy.oracle_backend import make_candidate

REPO = Path(__file__).resolve().parents[3]
ARCHIVE = REPO / "research/v1_scale/results/snugpy/identity-final-pilot-46590ed"


def check_identity_archive(root: Path) -> dict:
    summary = json.loads((root / "summary.json").read_text())
    assert summary["run_id"] == "snugpy-identity-final-pilot-46590ed"
    assert summary["pilot_head"] == "46590ed1ec336295e717b2626ba7ee52f36ed2a3"
    assert summary["model_calls"] == 0
    assert summary["wrapper"]["rc"] == 120
    assert summary["wrapper"]["cause"] == "unconfirmed"
    assert summary["wrapper"]["missing_scopes"] == ["shared-b"]
    assert summary["wrapper"]["top_level_results_json_present"] is False
    assert not (root / "results.json").exists()
    assert {s["name"] for s in summary["scopes"]} == {"independent-a", "independent-b", "shared-a"}
    assert make_candidate([summary["input"]["member"]])["hash"] == summary["input"]["expected_candidate_hash"]

    for rel, record in summary["artifacts"].items():
        payload = (root / rel).read_bytes()
        assert len(payload) == record["bytes"], rel
        assert hashlib.sha256(payload).hexdigest() == record["sha256"], rel

    scopes = summary["scopes"]
    assert len({s["candidate_hash"] for s in scopes}) == 1
    assert len({s["workspace_prefix_length"] for s in scopes}) == 1
    assert len({s["profile_spec_sha256"] for s in scopes}) == 1
    assert all(s["ok"] and s["cls"] is None for s in scopes)
    assert {s["metrics"]["core_stripped_bytes"] for s in scopes} == {3928000}
    # These residuals are deliberate: the archive must not overclaim the fix.
    assert len({s["metrics"]["core_unstripped_bytes"] for s in scopes}) > 1
    assert len({s["metrics"]["native_extensions_bytes"] for s in scopes}) > 1
    assert len({s["metrics"]["installed_total_bytes"] for s in scopes}) > 1
    assert summary["conclusion"].startswith("partial:")

    for scope in scopes:
        job = root / scope["name"] / "jobs" / scope["job_key"]
        result = json.loads((job / "result.json").read_text())
        assert result["extra"]["build_sha256"] == scope["build_sha256"]
        assert result["extra"]["metrics_sha256"] == scope["metrics_sha256"]
        assert result["metrics"]["core_stripped_bytes"] == scope["metrics"]["core_stripped_bytes"]
    return summary


def test_identity_archive_hashes_and_partial_conclusion():
    check_identity_archive(ARCHIVE)


def test_identity_archive_hash_check_has_mutation_sensitivity(tmp_path):
    copied = tmp_path / "archive"
    shutil.copytree(ARCHIVE, copied)
    target = next((copied / "independent-a/jobs").iterdir()) / "build.log"
    target.write_bytes(target.read_bytes() + b"mutation\n")
    with pytest.raises(AssertionError):
        check_identity_archive(copied)
