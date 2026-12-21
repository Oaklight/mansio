#!/usr/bin/env python3
"""Deterministic citation/repository audit for three-arm study results."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
from pathlib import Path
from typing import Any

URL_RE = re.compile(r"https?://[^\s<>)\]\"'`]+")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
PATH_LINE_RE = re.compile(r"^(.*?)(?::\d+(?:-\d+)?)?$")


def curl_status(url: str, timeout: int = 20) -> int | str:
    try:
        proc = subprocess.run(
            [
                "curl",
                "-L",
                "-sS",
                "--max-time",
                str(timeout),
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=timeout + 10,
            check=False,
        )
        code = proc.stdout.strip()
        return int(code) if code.isdigit() else code or f"curl_rc_{proc.returncode}"
    except Exception as exc:  # noqa: BLE001
        return f"error:{exc}"


def _iter_result_dicts(obj: Any):
    if isinstance(obj, dict):
        if isinstance(obj.get("findings"), list) or isinstance(obj.get("repositories"), list):
            yield obj
        if isinstance(obj.get("result"), dict):
            yield from _iter_result_dicts(obj["result"])
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_result_dicts(item)


def extract_evidence(paths: list[Path]) -> dict[str, Any]:
    urls: set[str] = set()
    repos: dict[str, dict[str, Any]] = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for res in _iter_result_dicts(obj):
            for finding in res.get("findings") or []:
                if isinstance(finding, dict) and isinstance(finding.get("url"), str):
                    urls.add(finding["url"].strip())
            for repo in res.get("repositories") or []:
                if not isinstance(repo, dict):
                    continue
                name = str(repo.get("repo") or "").strip()
                if not name:
                    continue
                entry = repos.setdefault(
                    name,
                    {
                        "commits": set(),
                        "invalid_commits": set(),
                        "unverified_commits": set(),
                        "paths": set(),
                        "urls": set(),
                    },
                )
                if isinstance(repo.get("url"), str):
                    entry["urls"].add(repo["url"].strip())
                    urls.add(repo["url"].strip())
                raw_commit = repo.get("commit")
                commit = str(raw_commit).strip() if isinstance(raw_commit, str) else ""
                if COMMIT_RE.fullmatch(commit):
                    entry["commits"].add(commit)
                elif not commit or commit.lower() in {
                    "unverified",
                    "unknown",
                    "none",
                    "n/a",
                    "na",
                }:
                    entry["unverified_commits"].add(commit or "(empty)")
                else:
                    entry["invalid_commits"].add(commit)
                for sp in repo.get("source_paths") or []:
                    if isinstance(sp, str) and sp.strip():
                        entry["paths"].add(sp.strip())
    return {"urls": urls, "repos": repos}


def audit_dir(arm_dir: Path) -> dict[str, Any]:
    evidence_files: list[Path] = []
    if (arm_dir / "evidence").is_dir():
        evidence_files.extend(sorted((arm_dir / "evidence").glob("*.json")))
    if (arm_dir / "artifacts").is_dir():
        evidence_files.extend(sorted((arm_dir / "artifacts").glob("*.json")))
    extracted = extract_evidence(evidence_files)
    report_urls: set[str] = set()
    report_path = arm_dir / "report.md"
    report_text = ""
    if report_path.is_file():
        report_text = report_path.read_text(encoding="utf-8", errors="replace")
        for raw in URL_RE.findall(report_text):
            report_urls.add(raw.rstrip(".,;:"))
    all_urls = sorted(extracted["urls"] | report_urls)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        url_results = {url: pool.submit(curl_status, url) for url in all_urls}
        url_status = {url: fut.result() for url, fut in url_results.items()}

    commit_checks: list[dict[str, Any]] = []
    invalid_commits: list[dict[str, Any]] = []
    unverified_commits: list[dict[str, Any]] = []
    path_checks: list[dict[str, Any]] = []
    repo_entries = len(extracted["repos"])
    for name, info in sorted(extracted["repos"].items()):
        for commit in sorted(info["commits"]):
            url = f"https://github.com/{name}/commit/{commit}"
            commit_checks.append({"repo": name, "commit": commit, "url": url, "status": curl_status(url)})
        for commit in sorted(info["invalid_commits"]):
            if COMMIT_RE.fullmatch(commit):
                reason = "valid_40hex_but_not_checked_unexpected"
            elif len(commit) != 40:
                reason = f"not_40_hex_length_{len(commit)}"
            elif not re.fullmatch(r"[0-9a-f]{40}", commit):
                reason = "non_lowercase_hex"
            else:
                reason = "invalid_commit_format"
            invalid_commits.append(
                {
                    "repo": name,
                    "commit": commit,
                    "length": len(commit),
                    "reason": reason,
                }
            )
        for commit in sorted(info["unverified_commits"]):
            unverified_commits.append({"repo": name, "commit": commit})
        for sp in sorted(info["paths"]):
            matches = [c for c in sorted(info["commits"])]
            token = sp.strip().split()[0] if sp.strip() else sp
            token = token.split(":", 1)[0].strip()
            if not matches:
                path_checks.append({"repo": name, "source_path": sp, "normalized_path": token, "status": "unverified_no_commit"})
                continue
            if token.endswith("/") or "directory" in sp.lower():
                path_checks.append(
                    {
                        "repo": name,
                        "commit": matches[0],
                        "source_path": sp,
                        "normalized_path": token,
                        "status": "unresolved_directory",
                    }
                )
                continue
            rel = token.lstrip("/")
            for commit in matches:
                url = f"https://raw.githubusercontent.com/{name}/{commit}/{rel}"
                path_checks.append(
                    {
                        "repo": name,
                        "commit": commit,
                        "source_path": sp,
                        "normalized_path": token,
                        "url": url,
                        "status": curl_status(url),
                    }
                )
    bad_urls = {u: s for u, s in url_status.items() if s != 200}
    bad_commits = [c for c in commit_checks if c["status"] != 200]
    bad_paths = [p for p in path_checks if isinstance(p["status"], int) and p["status"] != 200]
    unresolved_paths = [p for p in path_checks if not isinstance(p["status"], int)]
    return {
        "arm_dir": str(arm_dir),
        "evidence_files": [str(p) for p in evidence_files],
        "unique_urls": len(all_urls),
        "url_status": url_status,
        "bad_urls": bad_urls,
        "repo_entries": repo_entries,
        "commit_checks": commit_checks,
        "commit_strings_checked": len(commit_checks)
        + len(invalid_commits)
        + len(unverified_commits),
        "bad_commits": bad_commits,
        "invalid_commits": invalid_commits,
        "unverified_commits": unverified_commits,
        "path_checks_count": len(path_checks),
        "bad_paths": bad_paths,
        "unresolved_paths_count": len(unresolved_paths),
        "report_exists": report_path.is_file(),
        "report_chars": len(report_text),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    root = Path(args.results_dir)
    out: dict[str, Any] = {}
    for arm_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        if arm_dir.name.startswith("preflight"):
            continue
        out[arm_dir.name] = audit_dir(arm_dir)
    Path(args.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: {"unique_urls": v["unique_urls"], "bad_urls": len(v["bad_urls"]), "bad_commits": len(v["bad_commits"]), "invalid_commits": len(v["invalid_commits"]), "bad_paths": len(v["bad_paths"])} for k, v in out.items()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
