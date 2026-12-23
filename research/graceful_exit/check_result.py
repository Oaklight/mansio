"""Sanity-check a latency.py result file before it is committed as evidence.

    python research/graceful_exit/check_result.py RESULT.json --host lambda10 \
        --src-sha 52270c601fadab2f0094c02ea05505b857fc2797

Checks sample counts, exact source commit and host, a /var/tmp or /tmp path
(node-local, not NFS) and coarse plausibility, including a SIGKILL upper bound. It does not judge performance. Exit code 1 on any failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EXPECT_N = {"release": 200, "claim": 200, "sigterm": 15, "sigkill": 5}


def check(r: dict, host: str, src_sha: str) -> list[str]:
    errs: list[str] = []
    if r.get("host") != host:
        errs.append(f"host {r.get('host')!r} != {host!r}")
    if r.get("source_commit") != src_sha:
        errs.append(f"source_commit {r.get('source_commit')!r} != {src_sha!r}")
    if r.get("source_commit") in (None, "unknown"):
        errs.append("source_commit missing")
    if not str(r.get("dir", "")).startswith(("/var/tmp/", "/tmp/")):
        errs.append(f"dir {r.get('dir')!r} is not under /var/tmp or /tmp (node-local)")
    for key, got in (
        ("release", r["l1"]["release_ms"]["n"]),
        ("claim", r["l1"]["claim_ms"]["n"]),
        ("sigterm", r["sigterm_to_pending_ms"]["n"]),
        ("sigkill", r["sigkill_to_reclaimable_ms"]["n"]),
    ):
        if got != EXPECT_N[key]:
            errs.append(f"{key} n={got}, expected {EXPECT_N[key]}")
    lease = r.get("lease_ms")
    if not isinstance(lease, int) or lease <= 0:
        return [*errs, f"lease_ms missing or invalid: {lease!r}"]
    kill = r["sigkill_to_reclaimable_ms"]
    # SIGKILL cannot beat the lease by more than the time between the child's claim
    # and the kill (small); a much shorter value means the claim was not fenced.
    if kill["p50"] < 0.5 * lease:
        errs.append(f"sigkill p50 {kill['p50']:.0f} ms is far below lease {lease} ms")
    if kill["max"] > lease + 500:
        errs.append(f"sigkill max {kill['max']:.0f} ms exceeds lease {lease} ms + 500 ms")
    if r["sigterm_to_pending_ms"]["p50"] >= 0.5 * lease:
        errs.append("sigterm p50 is not clearly below the lease")
    named = {"release": r["l1"]["release_ms"], "claim": r["l1"]["claim_ms"],
             "sigterm": r["sigterm_to_pending_ms"], "sigkill": kill}
    for name, section in named.items():
        if not (0 < section["p50"] <= section["max"]):
            errs.append(f"{name}: non-monotone distribution")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("result", type=Path)
    ap.add_argument("--host", required=True)
    ap.add_argument("--src-sha", required=True)
    a = ap.parse_args()
    errs = check(json.loads(a.result.read_text()), a.host, a.src_sha)
    for e in errs:
        print("FAIL:", e)
    print("PASS" if not errs else f"{len(errs)} problem(s)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
