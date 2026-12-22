from __future__ import annotations

import hashlib
import json
from pathlib import Path

from research.claude_native_compare.verify_manifests import verify_manifest, verify_tree


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_relocated_manifest_verifies_without_rewriting_original_paths(tmp_path: Path) -> None:
    old_raw = tmp_path / "old" / "raw1"
    new_raw = tmp_path / "relocated" / "raw1"
    sanitized = tmp_path / "out" / "sanitized"
    new_raw.mkdir(parents=True)
    sanitized.mkdir(parents=True)
    raw_bytes = b"raw-evidence"
    sanitized_bytes = b"redacted-evidence"
    (new_raw / "a.txt").write_bytes(raw_bytes)
    (sanitized / "a.txt").write_bytes(sanitized_bytes)
    manifest = {
        "raw_dir": str(old_raw),
        "sanitized_dir": str(tmp_path / "out" / "sanitized"),
        "files": [
            {
                "path": "a.txt",
                "original_sha256": _sha(raw_bytes),
                "sanitized_sha256": _sha(sanitized_bytes),
            }
        ],
    }
    manifest_path = tmp_path / "out" / "redaction_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = verify_manifest(
        manifest_path,
        relocations={manifest_path.parent.name: str(new_raw)},
    )
    assert result["status"] == "verified_relocated"
    assert result["relocation_applied"] is True
    assert result["recorded_raw_dir"] == str(old_raw)
    assert result["relocated_raw_dir"] == str(new_raw)
    assert result["raw_present"] == 1
    assert result["raw_hash_matches"] == 1
    assert result["sanitized_hash_matches"] == 1
    assert result["raw_fabricated"] is False
    # Historical manifest path strings are untouched.
    assert json.loads(manifest_path.read_text())["raw_dir"] == str(old_raw)


def test_missing_raw_is_explicit_and_never_fabricated(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    sanitized = tmp_path / "out" / "sanitized"
    sanitized.mkdir(parents=True)
    (sanitized / "missing.txt").write_text("sanitized", encoding="utf-8")
    manifest = {
        "raw_dir": str(raw_dir),
        "sanitized_dir": str(sanitized),
        "files": [
            {
                "path": "missing.txt",
                "original_sha256": "0" * 64,
                "sanitized_sha256": _sha(b"sanitized"),
            }
        ],
    }
    manifest_path = tmp_path / "out" / "redaction_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = verify_manifest(manifest_path, relocations={})
    assert result["status"] == "incomplete_explicit_missing"
    assert result["raw_missing"] == 1
    assert result["missing_raw_paths"] == ["missing.txt"]
    assert result["entries"][0]["raw_status"] == "missing_not_reconstructed"
    assert not (raw_dir / "missing.txt").exists()
    assert result["raw_fabricated"] is False


def test_verify_tree_includes_all_manifests(tmp_path: Path) -> None:
    for name in ("arm_a", "arm_b"):
        d = tmp_path / name
        (d / "sanitized").mkdir(parents=True)
        (tmp_path / name / "raw").mkdir()
        manifest = {
            "raw_dir": str(tmp_path / name / "raw"),
            "sanitized_dir": str(d / "sanitized"),
            "files": [],
        }
        (d / "redaction_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    summary = verify_tree(tmp_path, relocations={})
    assert summary["manifest_count"] == 2
    assert summary["all_verified_or_explicit"] is True
