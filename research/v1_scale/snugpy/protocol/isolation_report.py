#!/usr/bin/env python3
"""Mandatory new-run G6 revalidation wrapper around the pinned P1 report.

The frozen p1_matrix.isolation_ok intentionally remains unchanged.  New evidence
must pass this wrapper, which recomputes analysis from the raw JSONL and external
attestation and requires the supplied evidence to match exactly, including hashes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from research.v1_scale.snugpy import p1_report
from research.v1_scale.snugpy.protocol import isolation_sampler as sampler


def validate_evidence(evidence: Path, sampler_log: Path, attestation: Path,
                      run_id: str, sid: int) -> dict:
    """Return evidence only if fresh analysis reproduces the complete JSON object."""
    try:
        supplied = json.loads(evidence.read_text(encoding="utf-8"))
        sampler_bytes = sampler_log.read_bytes()
        attestation_bytes = attestation.read_bytes()
        records = [json.loads(line) for line in sampler_bytes.decode().splitlines() if line.strip()]
        external = json.loads(attestation_bytes)
    except Exception as exc:
        raise ValueError(f"cannot read isolation inputs: {type(exc).__name__}: {exc}") from exc
    if not isinstance(supplied, dict):
        raise ValueError("isolation evidence must be a JSON object")
    recomputed = sampler.analyze_records(records, expected_run_id=run_id, expected_sid=sid,
                                         a7_attestation=external)
    recomputed["sampler_log_sha256"] = hashlib.sha256(sampler_bytes).hexdigest()
    recomputed["a7_attestation_sha256"] = hashlib.sha256(attestation_bytes).hexdigest()
    recomputed["analyzer_sha256"] = hashlib.sha256(Path(sampler.__file__).read_bytes()).hexdigest()
    if supplied.get("valid") is not True or supplied.get("evidence_complete") is not True:
        raise ValueError("isolation evidence is not valid and complete")
    if supplied.get("run_id") != run_id or supplied.get("sid") != sid:
        raise ValueError("isolation evidence run/SID mismatch")
    if supplied != recomputed:
        raise ValueError("isolation evidence differs from fresh raw-log/attestation analysis")
    if not p1_report.M.isolation_ok(evidence):
        raise ValueError("revalidated evidence does not satisfy the frozen G6 content gate")
    return supplied


def report_with_isolation(runs_dir: Path, heldout_record: Path, evidence: Path,
                          sampler_log: Path, attestation: Path, run_id: str, sid: int) -> dict:
    checked = validate_evidence(evidence, sampler_log, attestation, run_id, sid)
    if Path(runs_dir).name != run_id:
        raise ValueError("runs directory name does not match the evidenced run id")
    result = p1_report.report(str(runs_dir), str(heldout_record), str(evidence))
    result["isolation_revalidation"] = {
        "valid": True, "run_id": run_id, "sid": sid,
        "sampler_log_sha256": checked["sampler_log_sha256"],
        "a7_attestation_sha256": checked["a7_attestation_sha256"],
        "analyzer_sha256": checked["analyzer_sha256"],
        "wrapper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-dir", required=True, type=Path)
    parser.add_argument("--heldout-record", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--sampler-log", required=True, type=Path)
    parser.add_argument("--a7-attestation", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sid", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = report_with_isolation(args.runs_dir, args.heldout_record, args.evidence,
                                       args.sampler_log, args.a7_attestation, args.run_id, args.sid)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n")
    except Exception as exc:
        print(f"isolation report refused: {type(exc).__name__}: {exc}")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
