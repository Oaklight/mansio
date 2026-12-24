"""Evidence-validity oracle: tiered, typed, deterministic. Agents never self-certify."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Verdict:
    ok: bool
    tier: str  # first failing tier, or "T3" when everything passed
    reason: str = ""
    evidence: dict = field(default_factory=dict)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_manifest(root: Path, manifest: Path) -> Verdict:
    """T1: recompute every hash listed in a ``sha256sum``-style manifest."""
    bad: list[str] = []
    n = 0
    for line in manifest.read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split(None, 1)
        name = name.strip().lstrip("*")
        n += 1
        p = root / name
        if not p.exists() or sha256_file(p) != digest:
            bad.append(name)
    if n == 0:
        return Verdict(False, "T1", "empty manifest")
    return Verdict(not bad, "T1", f"{len(bad)} mismatched/missing: {bad[:5]}" if bad else "", {"files": n})


def check_review(record: Path, head_sha: str) -> Verdict:
    """T2: an independent review record must name exactly this head and say PASS."""
    if not record.exists():
        return Verdict(False, "T2", "no review record")
    rec = json.loads(record.read_text())
    if rec.get("head") != head_sha:
        return Verdict(False, "T2", f"review is for {rec.get('head')!r}, not exact head {head_sha!r}")
    if rec.get("verdict") != "PASS":
        return Verdict(False, "T2", f"verdict {rec.get('verdict')!r}")
    return Verdict(True, "T2", "", {"reviewer": rec.get("reviewer", "")})


def check_ci(record: Path, head_sha: str) -> Verdict:
    """T3: CI result file ({"head":..., "conclusion":"success"}) for the exact head."""
    if not record.exists():
        return Verdict(False, "T3", "no CI record")
    rec = json.loads(record.read_text())
    if rec.get("head") != head_sha or rec.get("conclusion") != "success":
        return Verdict(False, "T3", f"CI {rec.get('conclusion')!r} for {rec.get('head')!r}")
    return Verdict(True, "T3")


def validate_evidence(*, root: Path, manifest: Path, review: Path, ci: Path, head_sha: str,
                      extra: Callable[[], Verdict] | None = None) -> Verdict:
    for v in (check_manifest(root, manifest), check_review(review, head_sha), check_ci(ci, head_sha)):
        if not v.ok:
            return v
    if extra is not None:
        v = extra()
        if not v.ok:
            return v
    return Verdict(True, "T3")
