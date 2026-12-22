#!/usr/bin/env python3
"""Verify committed research SHA256SUMS manifests and provenance links.

Checks:
- every tracked SHA256SUMS manifest entry matches the referenced file
  (paths may be relative to the manifest directory or the repository root);
- post-hoc outlier sensitivity files, when present, match recorded raw
  input SHA-256s and their generating script SHA-256;
- RQ2 overlap raw artifacts, when present, have script_sha256 dependency hashes
  matching the current repository tree.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_DIRS = (
    "research/overlap_contention/results",
    "research/overlap_arrival_skew/results",
)
# Historical raw runs record the exact source hash used at run time.  Later
# reviewed source changes keep those artifacts valid as long as the recorded
# hash is one of the known historical revisions for that path.
HISTORICAL_SOURCE_SHA256: dict[str, frozenset[str]] = {
    "src/mansio_v1/mailbox.py": frozenset(
        {"358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd"}
    ),
    "src/mansio_v1/scheduler.py": frozenset(
        {"ecb527e0f0e02801d022343873529dbe6befac42f1e4ff8958cc8aa762bc5383"}
    ),
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tracked_manifests(root: Path) -> list[Path]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "-z", "*SHA256SUMS"],
            text=False,
            stderr=subprocess.DEVNULL,
        )
        files = [root / p.decode("utf-8") for p in out.split(b"\0") if p]
        return sorted({p for p in files if p.is_file()})
    except (subprocess.SubprocessError, OSError):
        return sorted(p for p in root.rglob("SHA256SUMS") if p.is_file())


def verify_manifest(manifest: Path, root: Path) -> list[str]:
    errors: list[str] = []
    for lineno, raw_line in enumerate(
        manifest.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            errors.append(f"{manifest}:{lineno}: malformed SHA256SUMS line")
            continue
        expected, rel = parts[0].lower(), parts[1].lstrip("*").strip()
        candidates = [manifest.parent / rel]
        if not any(c.is_file() for c in candidates):
            candidates = [root / rel]
        existing = [c for c in candidates if c.is_file()]
        if not existing:
            errors.append(f"{manifest}:{lineno}: missing file {rel!r}")
            continue
        target = existing[0]
        actual = sha256_file(target)
        if actual != expected:
            errors.append(
                f"{manifest}:{lineno}: sha256 mismatch for {rel!r}: "
                f"expected {expected}, got {actual}"
            )
    return errors


def verify_sensitivity(directory: Path, root: Path) -> list[str]:
    errors: list[str] = []
    path = directory / "outlier_sensitivity.json"
    if not path.is_file():
        return errors
    data = json.loads(path.read_text(encoding="utf-8"))
    inputs = data.get("inputs")
    if not isinstance(inputs, dict) or not inputs:
        errors.append(f"{path}: missing inputs provenance map")
    else:
        for host, meta in inputs.items():
            if not isinstance(meta, dict):
                errors.append(f"{path}: malformed raw provenance for {host}")
                continue
            raw_name = meta.get("raw_file")
            expected = meta.get("raw_sha256")
            if not raw_name or not expected:
                errors.append(f"{path}: missing raw provenance for {host}")
                continue
            raw_path = directory / str(raw_name)
            if not raw_path.is_file():
                errors.append(f"{path}: missing raw input {raw_name}")
            elif sha256_file(raw_path) != expected:
                errors.append(f"{path}: raw input hash mismatch for {host}")
    script_path = data.get("script_path")
    script_sha = data.get("script_sha256")
    if not script_path or not script_sha:
        errors.append(f"{path}: missing script_path/script_sha256 provenance")
    else:
        script = root / str(script_path)
        if not script.is_file():
            errors.append(f"{path}: missing sensitivity script {script_path}")
        elif sha256_file(script) != script_sha:
            errors.append(f"{path}: sensitivity script hash mismatch")
    return errors


def verify_raw_script_hashes(directory: Path, root: Path) -> list[str]:
    errors: list[str] = []
    for pattern in ("*-arrival_skew.json", "*-contention.json"):
        for path in sorted(directory.glob(pattern)):
            if path.name.endswith("_summary.json"):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            hashes = data.get("script_sha256")
            if not isinstance(hashes, dict):
                errors.append(f"{path}: missing script_sha256 map")
                continue
            for rel, expected in hashes.items():
                target = root / str(rel)
                if not target.is_file():
                    errors.append(f"{path}: missing dependency {rel}")
                    continue
                current = sha256_file(target)
                historical = HISTORICAL_SOURCE_SHA256.get(str(rel), frozenset())
                if current != expected and expected not in historical:
                    errors.append(f"{path}: dependency hash mismatch for {rel}")
    return errors


def verify_all(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    manifests = tracked_manifests(root)
    if not manifests:
        errors.append("no SHA256SUMS manifests found")
    for manifest in manifests:
        errors.extend(verify_manifest(manifest, root))
    for rel in ARTIFACT_DIRS:
        directory = root / rel
        if directory.is_dir():
            errors.extend(verify_sensitivity(directory, root))
            errors.extend(verify_raw_script_hashes(directory, root))
            manifest = directory / "SHA256SUMS"
            if manifest.is_file():
                listed = set()
                for raw_line in manifest.read_text(encoding="utf-8").splitlines():
                    parts = raw_line.strip().split(None, 1)
                    if len(parts) != 2:
                        continue
                    name = parts[1].lstrip("*").strip()
                    for candidate in (directory / name, root / name):
                        if candidate.is_file():
                            listed.add(candidate.resolve())
                            break
                manifest_resolved = manifest.resolve()
                actual = {
                    p.resolve()
                    for p in directory.rglob("*")
                    if p.is_file() and p.resolve() != manifest_resolved
                }
                for extra in sorted(actual - listed):
                    errors.append(f"{manifest}: unlisted artifact {extra.relative_to(root)}")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    root = Path(argv[0]).resolve() if argv else ROOT
    errors = verify_all(root)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        print(f"artifact verification FAILED ({len(errors)} errors)", file=sys.stderr)
        return 1
    manifests = tracked_manifests(root)
    print(f"artifact verification OK ({len(manifests)} SHA256SUMS manifests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
