from __future__ import annotations

import hashlib
from pathlib import Path

from scripts.scan_secrets import scan_text
from scripts.verify_research_artifacts import verify_manifest


def test_secret_scanner_flags_common_tokens_but_not_boolean_metadata() -> None:
    assert scan_text('"api_key_recorded": false') == []
    assert scan_text("api_key = " + chr(34) + "abcdefghijklmnopqrstuvwxyz" + chr(34))
    assert scan_text("ghp_" + "a" * 36)
    assert scan_text("-----BEGIN " + "PRIVATE KEY-----")
    assert scan_text("API_KEY=" + "abcdef1234567890abcdef")
    assert scan_text("api_secret = " + chr(34) + "abcd/efgh+ijkl==" + chr(34))
    assert scan_text("password: " + "hunter2pass")
    assert scan_text("eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12)


def test_manifest_verifier_accepts_manifest_relative_and_root_relative(
    tmp_path: Path,
) -> None:
    (tmp_path / "results").mkdir()
    artifact = tmp_path / "results" / "x.json"
    artifact.write_text("{}\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    manifest = tmp_path / "results" / "SHA256SUMS"
    manifest.write_text(f"{digest}  x.json\n", encoding="utf-8")
    assert verify_manifest(manifest, tmp_path) == []
    root_manifest = tmp_path / "SHA256SUMS"
    root_manifest.write_text(f"{digest}  results/x.json\n", encoding="utf-8")
    assert verify_manifest(root_manifest, tmp_path) == []
    root_manifest.write_text(f"{'0' * 64}  results/x.json\n", encoding="utf-8")
    assert verify_manifest(root_manifest, tmp_path)
