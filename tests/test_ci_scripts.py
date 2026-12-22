from __future__ import annotations

import hashlib
import json
from pathlib import Path

from scripts.scan_secrets import scan_text
from scripts.verify_research_artifacts import (
    verify_all,
    verify_manifest,
    verify_raw_script_hashes,
    verify_sensitivity,
)


def test_secret_scanner_flags_common_tokens_but_not_boolean_metadata() -> None:
    assert scan_text('"api_key_recorded": false') == []
    assert scan_text("api_key = " + chr(34) + "abcdefghijklmnopqrstuvwxyz" + chr(34))
    assert scan_text("ghp_" + "a" * 36)
    assert scan_text("-----BEGIN " + "PRIVATE KEY-----")
    assert scan_text("API_KEY=" + "abcdefgh12345678")
    assert scan_text("api_secret = " + chr(34) + "abcd/efgh+ijkl==" + chr(34))
    assert scan_text("password: " + "hunter2pass")
    assert scan_text("eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12)
    # Alphabetic values are flagged, but ordinary code expressions are not.
    assert scan_text("API_KEY=" + "abcdefghijklmnop")
    assert scan_text("token: " + "abcdefghijklmnopqrst")
    assert scan_text("password=" + "abcdef")
    assert scan_text("api_key = " + chr(34) + "abcdefghij" + chr(34))
    assert scan_text("SECRET_KEY=" + "abcdefgh12345678")
    assert scan_text("SECRET_KEY=" + chr(34) + "abcdefgh12345678" + chr(34))
    assert scan_text("JWT_SECRET_KEY=" + "abcdefgh12345678")
    assert scan_text("token = store.create_token(user)") == []
    assert scan_text("password = _secret()") == []
    assert scan_text("token = response.get(" + chr(34) + "id" + chr(34) + ")") == []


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


def test_sensitivity_verifier_requires_raw_and_script_provenance(tmp_path: Path) -> None:
    directory = tmp_path / "results"
    directory.mkdir()
    script = tmp_path / "scripts" / "sensitivity.py"
    script.parent.mkdir()
    script.write_text("# sensitivity\n", encoding="utf-8")
    raw = directory / "raw.json"
    raw.write_text("{}\n", encoding="utf-8")
    payload = directory / "outlier_sensitivity.json"
    payload.write_text("{}\n", encoding="utf-8")
    assert verify_sensitivity(directory, tmp_path)

    data = {
        "inputs": {
            "host": {
                "raw_file": "raw.json",
                "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            }
        },
        "script_path": "scripts/sensitivity.py",
        "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
    }
    payload.write_text(json.dumps(data), encoding="utf-8")
    assert verify_sensitivity(directory, tmp_path) == []
    data["inputs"]["host"]["raw_sha256"] = "0" * 64
    payload.write_text(json.dumps(data), encoding="utf-8")
    assert verify_sensitivity(directory, tmp_path)


def test_raw_script_hashes_checks_contention_artifacts(tmp_path: Path) -> None:
    directory = tmp_path / "results"
    directory.mkdir()
    script = tmp_path / "scripts" / "runner.py"
    script.parent.mkdir()
    script.write_text("# runner\n", encoding="utf-8")
    digest = hashlib.sha256(script.read_bytes()).hexdigest()
    raw = directory / "buttercup-contention.json"
    raw.write_text(json.dumps({"script_sha256": {"scripts/runner.py": digest}}), encoding="utf-8")
    assert verify_raw_script_hashes(directory, tmp_path) == []
    raw.write_text(json.dumps({"script_sha256": {"scripts/runner.py": "0" * 64}}), encoding="utf-8")
    assert verify_raw_script_hashes(directory, tmp_path)


def test_raw_script_hashes_accepts_known_historical_source_hash(tmp_path: Path) -> None:
    directory = tmp_path / "results"
    directory.mkdir()
    target = tmp_path / "src" / "mansio_v1" / "mailbox.py"
    target.parent.mkdir(parents=True)
    target.write_text("# current source\n", encoding="utf-8")
    historical = "358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd"
    raw = directory / "buttercup-contention.json"
    raw.write_text(
        json.dumps({"script_sha256": {"src/mansio_v1/mailbox.py": historical}}),
        encoding="utf-8",
    )
    assert verify_raw_script_hashes(directory, tmp_path) == []
    unknown = "0" * 64
    raw.write_text(
        json.dumps({"script_sha256": {"src/mansio_v1/mailbox.py": unknown}}),
        encoding="utf-8",
    )
    errors = verify_raw_script_hashes(directory, tmp_path)
    assert any("dependency hash mismatch" in error for error in errors)


def test_raw_script_hashes_accepts_known_historical_scheduler_hash(tmp_path: Path) -> None:
    directory = tmp_path / "results"
    directory.mkdir()
    target = tmp_path / "src" / "mansio_v1" / "scheduler.py"
    target.parent.mkdir(parents=True)
    target.write_text("# current scheduler source\n", encoding="utf-8")
    historical = "ecb527e0f0e02801d022343873529dbe6befac42f1e4ff8958cc8aa762bc5383"
    raw = directory / "buttercup-contention.json"
    raw.write_text(
        json.dumps({"script_sha256": {"src/mansio_v1/scheduler.py": historical}}),
        encoding="utf-8",
    )
    assert verify_raw_script_hashes(directory, tmp_path) == []
    unknown = "0" * 64
    raw.write_text(
        json.dumps({"script_sha256": {"src/mansio_v1/scheduler.py": unknown}}),
        encoding="utf-8",
    )
    errors = verify_raw_script_hashes(directory, tmp_path)
    assert any("dependency hash mismatch" in error for error in errors)


def test_verify_all_rejects_unlisted_artifact_files(tmp_path: Path) -> None:
    directory = tmp_path / "research" / "overlap_arrival_skew" / "results"
    directory.mkdir(parents=True)
    artifact = directory / "raw.json"
    artifact.write_text("{}\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    manifest = directory / "SHA256SUMS"
    manifest.write_text(f"{digest}  raw.json\n", encoding="utf-8")
    assert verify_all(tmp_path) == []
    extra = directory / "unlisted.json"
    extra.write_text("{}\n", encoding="utf-8")
    errors = verify_all(tmp_path)
    assert any("unlisted artifact" in error for error in errors)
