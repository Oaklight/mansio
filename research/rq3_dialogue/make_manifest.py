"""Generate SHA256SUMS and MANIFEST.json from committed host result files."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

HOST_FILES = {
    "monolith": ("monolith-run.json", "monolith-summary.json"),
    "buttercup": ("buttercup-run.json", "buttercup-summary.json"),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest(results_dir: Path) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    files: list[tuple[str, str]] = []
    hosts: dict[str, Any] = {}
    raw_by_host: dict[str, dict[str, Any]] = {}
    summary_by_host: dict[str, dict[str, Any]] = {}
    for host, (run_name, summary_name) in HOST_FILES.items():
        run_path = results_dir / run_name
        summary_path = results_dir / summary_name
        files.append((_sha256(run_path), run_name))
        files.append((_sha256(summary_path), summary_name))
        raw = json.loads(run_path.read_text(encoding="utf-8"))
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        raw_by_host[host] = raw
        summary_by_host[host] = summary
        hosts[host] = {
            "run_file": run_name,
            "summary_file": summary_name,
            "run_sha256": _sha256(run_path),
            "summary_sha256": _sha256(summary_path),
            "git_head": raw.get("git_head"),
            "source_dirty": raw.get("source_dirty"),
            "host": raw.get("host"),
            "platform": raw.get("platform"),
            "probe": raw.get("probe"),
            "budgets": raw.get("budgets"),
            "protocols": summary.get("protocols"),
            "comparison": summary.get("comparison"),
        }
    commits = {host: data["git_head"] for host, data in hosts.items()}
    trials = [t for raw in raw_by_host.values() for t in raw.get("trials", [])]
    protocol_names = sorted({p for summary in summary_by_host.values() for p in summary.get("protocols", {})})
    cross_protocols: dict[str, Any] = {}
    for protocol in protocol_names:
        host_rates: dict[str, Any] = {}
        for host, summary in summary_by_host.items():
            info = summary.get("protocols", {}).get(protocol)
            if info is not None:
                host_rates[host] = {
                    "correctness_rate": info.get("correctness_rate"),
                    "trials": info.get("trials"),
                    "ok_trials": info.get("ok_trials"),
                    "model_calls_total": info.get("model_calls_total"),
                    "tokens_total": info.get("tokens_total"),
                    "crash_events_total": info.get("crash_events_total"),
                    "wall_ms": info.get("wall_ms"),
                    "call_duration_ms": info.get("call_duration_ms"),
                }
        cross_protocols[protocol] = host_rates
    code_sizes = summary_by_host.get("monolith", {}).get("code_sizes")
    manifest = {
        "experiment": "rq3_sigkill_dialogue",
        "source_commits": commits,
        "same_source_commit": len(set(commits.values())) == 1,
        "source_dirty_by_host": {h: d["source_dirty"] for h, d in hosts.items()},
        "all_trials_ok": all(bool(t.get("ok")) for t in trials),
        "trials_total": len(trials),
        "model_calls_total": sum(int(t.get("model_calls", 0)) for t in trials),
        "sigkill_events_total": sum(int(t.get("crash_events", 0)) for t in trials),
        "protocols": cross_protocols,
        "code_sizes": code_sizes,
        "negative_or_equivalence_result": (
            "Both protocols satisfy oracle correctness, matched budgets, 27 model "
            "calls/trial, and 3 real SIGKILL/resume events/trial with no query-loss "
            "or duplicate calls on monolith and buttercup. No correctness, model "
            "call, token, or material latency advantage is shown for Mansio L3; "
            "the explicit minimal-queue baseline repeats the same semantics in "
            "fewer application lines. A shared-journal wrong-sender recovery "
            "defect was found in Mansio L3 during SIGKILL validation and fixed."
        ),
        "hosts": hosts,
    }
    files.sort(key=lambda item: item[1])
    return manifest, files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--results-dir",
        default=str(Path(__file__).resolve().parent / "results"),
    )
    args = parser.parse_args(argv)
    results_dir = Path(args.results_dir)
    manifest, files = build_manifest(results_dir)
    (results_dir / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    sums = "\n".join(f"{digest}  {name}" for digest, name in files) + "\n"
    (results_dir / "SHA256SUMS").write_text(sums, encoding="utf-8")
    print(f"wrote {results_dir / 'MANIFEST.json'} and {results_dir / 'SHA256SUMS'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
