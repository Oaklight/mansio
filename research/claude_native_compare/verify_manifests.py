#!/usr/bin/env python3
"""Verify redaction manifests against current raw and sanitized locations.

Historical manifests are immutable: path strings are not rewritten. When a raw
archive directory was relocated, an explicit relocation mapping is applied and
the result is reported as relocated. Missing raw files are reported explicitly
and are never reconstructed or fabricated.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

DEFAULT_RELOCATIONS = {
    "preflight_superseded_7e01402": "/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/preflight/9c080a83",
    "preflight_superseded_6516248": "/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/preflight/456f0371",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(
    manifest_path: Path,
    *,
    relocations: dict[str, str] | None = None,
) -> dict[str, Any]:
    relocations = relocations or {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_dir = manifest_path.parent
    recorded_raw_dir = manifest.get("raw_dir")
    recorded_sanitized_dir = manifest.get("sanitized_dir")
    relocation_target = (
        relocations.get(manifest_dir.name)
        or relocations.get(str(manifest_dir))
        or relocations.get(str(recorded_raw_dir))
    )
    recorded_raw_exists = bool(recorded_raw_dir and Path(recorded_raw_dir).is_dir())
    if relocation_target:
        effective_raw_dir = Path(relocation_target)
        relocation_applied = True
    else:
        effective_raw_dir = Path(recorded_raw_dir or "")
        relocation_applied = False
    sanitized_base = manifest_dir / "sanitized"
    if not sanitized_base.is_dir() and recorded_sanitized_dir:
        sanitized_base = Path(recorded_sanitized_dir)
    entries: list[dict[str, Any]] = []
    missing_raw: list[str] = []
    missing_sanitized: list[str] = []
    raw_matches = 0
    sanitized_matches = 0
    raw_present = 0
    sanitized_present = 0
    for item in manifest.get("files", []):
        rel = item.get("path")
        if not isinstance(rel, str):
            continue
        raw_path = effective_raw_dir / rel
        sanitized_path = sanitized_base / rel
        rec: dict[str, Any] = {
            "path": rel,
            "raw_present": raw_path.is_file(),
            "sanitized_present": sanitized_path.is_file(),
            "expected_original_sha256": item.get("original_sha256"),
            "expected_sanitized_sha256": item.get("sanitized_sha256"),
        }
        if raw_path.is_file():
            raw_present += 1
            rec["actual_original_sha256"] = _sha256(raw_path)
            rec["original_sha256_matches"] = (
                rec["actual_original_sha256"] == item.get("original_sha256")
            )
            if rec["original_sha256_matches"]:
                raw_matches += 1
        else:
            missing_raw.append(rel)
            rec["raw_status"] = "missing_not_reconstructed"
        if sanitized_path.is_file():
            sanitized_present += 1
            rec["actual_sanitized_sha256"] = _sha256(sanitized_path)
            rec["sanitized_sha256_matches"] = (
                rec["actual_sanitized_sha256"] == item.get("sanitized_sha256")
            )
            if rec["sanitized_sha256_matches"]:
                sanitized_matches += 1
        else:
            missing_sanitized.append(rel)
            rec["sanitized_status"] = "missing"
        entries.append(rec)
    total = len(entries)
    if missing_raw or missing_sanitized:
        status = "incomplete_explicit_missing"
    elif raw_matches == total and sanitized_matches == total:
        status = "verified_relocated" if relocation_applied else "verified"
    else:
        status = "hash_mismatch"
    return {
        "manifest": str(manifest_path),
        "manifest_rel_dir": str(manifest_dir),
        "recorded_raw_dir": recorded_raw_dir,
        "recorded_sanitized_dir": recorded_sanitized_dir,
        "recorded_raw_dir_exists": recorded_raw_exists,
        "relocation_applied": relocation_applied,
        "relocated_raw_dir": str(effective_raw_dir) if relocation_applied else None,
        "effective_raw_dir": str(effective_raw_dir),
        "effective_sanitized_dir": str(sanitized_base),
        "manifest_entries": total,
        "raw_present": raw_present,
        "raw_missing": len(missing_raw),
        "missing_raw_paths": missing_raw,
        "raw_hash_matches": raw_matches,
        "sanitized_present": sanitized_present,
        "sanitized_missing": len(missing_sanitized),
        "missing_sanitized_paths": missing_sanitized,
        "sanitized_hash_matches": sanitized_matches,
        "raw_fabricated": False,
        "status": status,
        "entries": entries,
    }


def verify_tree(
    results_root: Path,
    *,
    relocations: dict[str, str] | None = None,
) -> dict[str, Any]:
    relocations = relocations if relocations is not None else DEFAULT_RELOCATIONS
    manifests = sorted(results_root.rglob("redaction_manifest.json"))
    records = []
    for manifest_path in manifests:
        records.append(verify_manifest(manifest_path, relocations=relocations))
    return {
        "results_root": str(results_root),
        "manifest_count": len(records),
        "all_verified_strict": all(
            r["status"] in ("verified", "verified_relocated") for r in records
        ),
        "all_verified_or_explicit": all(
            r["status"] in ("verified", "verified_relocated", "incomplete_explicit_missing")
            for r in records
        ),
        "statuses": {r["manifest_rel_dir"]: r["status"] for r in records},
        "manifests": records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", action="append", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--relocation",
        action="append",
        default=[],
        help="key=/path override; key is directory name or recorded raw_dir",
    )
    args = parser.parse_args(argv)
    relocations = dict(DEFAULT_RELOCATIONS)
    for item in args.relocation:
        key, sep, value = item.partition("=")
        if sep:
            relocations[key] = value
    roots = [Path(root) for root in args.results_root]
    output: dict[str, Any] = {}
    for root in roots:
        output[str(root)] = verify_tree(root, relocations=relocations)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                root: {
                    "manifest_count": summary["manifest_count"],
                    "all_verified_or_explicit": summary["all_verified_or_explicit"],
                    "statuses": summary["statuses"],
                }
                for root, summary in output.items()
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
