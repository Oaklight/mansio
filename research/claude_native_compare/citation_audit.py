#!/usr/bin/env python3
"""Deterministic citation/repository audit for three-arm study results.

Repository entries are audited with per-entry commit/path binding: each entry's
own commit string governs its own source_paths. Commits and paths from different
entries that name the same repository are never merged or cross-checked.
"""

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
UNVERIFIED_TOKENS = {"unverified", "unknown", "none", "n/a", "na"}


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


def _classify_commit(raw_commit: Any) -> tuple[str, str]:
    """Return (normalized_commit, status) where status is valid/unverified/invalid."""
    commit = str(raw_commit).strip() if isinstance(raw_commit, str) else ""
    if COMMIT_RE.fullmatch(commit):
        return commit, "valid"
    if not commit or commit.lower() in UNVERIFIED_TOKENS:
        return commit, "unverified"
    return commit, "invalid"


def _normalize_source_path(source_path: str) -> str:
    token = source_path.strip().split()[0] if source_path.strip() else source_path
    return token.split(":", 1)[0].strip()


def _display_file(path: Path, base_dir: Path | None) -> str:
    if base_dir is not None:
        try:
            return path.relative_to(base_dir).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def extract_entries(
    paths: list[Path], *, base_dir: Path | None = None
) -> dict[str, Any]:
    """Extract URL set and repository entries with their own commit/path binding."""
    urls: set[str] = set()
    entries: list[dict[str, Any]] = []
    counter = 0
    for path in paths:
        if not path.is_file():
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        display_file = _display_file(path, base_dir)
        for result_index, res in enumerate(_iter_result_dicts(obj)):
            for finding in res.get("findings") or []:
                if isinstance(finding, dict) and isinstance(finding.get("url"), str):
                    urls.add(finding["url"].strip())
            task_id = res.get("task_id") if isinstance(res.get("task_id"), str) else None
            for repo_index, repo in enumerate(res.get("repositories") or []):
                if not isinstance(repo, dict):
                    continue
                name = str(repo.get("repo") or "").strip()
                if not name:
                    continue
                counter += 1
                commit, commit_status = _classify_commit(repo.get("commit"))
                entry_url = repo.get("url").strip() if isinstance(repo.get("url"), str) else None
                if entry_url:
                    urls.add(entry_url)
                source_paths: list[str] = []
                for sp in repo.get("source_paths") or []:
                    if isinstance(sp, str) and sp.strip():
                        source_paths.append(sp.strip())
                entries.append(
                    {
                        "entry_id": f"{display_file}#{result_index}:{repo_index}",
                        "file": display_file,
                        "task_id": task_id,
                        "repo": name,
                        "url": entry_url,
                        "commit_raw": commit,
                        "commit_status": commit_status,
                        "ref": str(repo.get("ref") or ""),
                        "source_paths": source_paths,
                        "entry_counter": counter,
                    }
                )
    return {"urls": urls, "entries": entries}


def extract_evidence(paths: list[Path]) -> dict[str, Any]:
    """Backward-compatible helper returning unique URLs and repo-name mapping.

    The repository-name mapping is informational only; path checks in audit_dir
    use per-entry binding from extract_entries(), never this merged mapping.
    """
    extracted = extract_entries(paths)
    repos: dict[str, dict[str, Any]] = {}
    for entry in extracted["entries"]:
        info = repos.setdefault(
            entry["repo"],
            {
                "commits": set(),
                "invalid_commits": set(),
                "unverified_commits": set(),
                "paths": set(),
                "urls": set(),
            },
        )
        if entry["url"]:
            info["urls"].add(entry["url"])
        status = entry["commit_status"]
        if status == "valid":
            info["commits"].add(entry["commit_raw"])
        elif status == "unverified":
            info["unverified_commits"].add(entry["commit_raw"] or "(empty)")
        else:
            info["invalid_commits"].add(entry["commit_raw"])
        info["paths"].update(entry["source_paths"])
    return {"urls": extracted["urls"], "repos": repos, "entries": extracted["entries"]}


def audit_dir(arm_dir: Path) -> dict[str, Any]:
    evidence_files: list[Path] = []
    if (arm_dir / "evidence").is_dir():
        evidence_files.extend(sorted((arm_dir / "evidence").glob("*.json")))
    if (arm_dir / "artifacts").is_dir():
        evidence_files.extend(sorted((arm_dir / "artifacts").glob("*.json")))
    extracted = extract_entries(evidence_files, base_dir=arm_dir)
    entries = extracted["entries"]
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

    # Commit checks are deduplicated by (repo, commit) but retain entry binding.
    commit_check_map: dict[tuple[str, str], dict[str, Any]] = {}
    invalid_commits: list[dict[str, Any]] = []
    unverified_commits: list[dict[str, Any]] = []
    for entry in entries:
        status = entry["commit_status"]
        commit = entry["commit_raw"]
        if status == "valid":
            key = (entry["repo"], commit)
            record = commit_check_map.get(key)
            if record is None:
                url = f"https://github.com/{entry['repo']}/commit/{commit}"
                record = {
                    "repo": entry["repo"],
                    "commit": commit,
                    "url": url,
                    "status": None,
                    "entries": [],
                }
                commit_check_map[key] = record
            record["entries"].append(
                {
                    "entry_id": entry["entry_id"],
                    "file": entry["file"],
                    "task_id": entry["task_id"],
                }
            )
        elif status == "invalid":
            if len(commit) != 40:
                reason = f"not_40_hex_length_{len(commit)}"
            elif not re.fullmatch(r"[0-9a-f]{40}", commit):
                reason = "non_lowercase_hex"
            else:
                reason = "invalid_commit_format"
            invalid_commits.append(
                {
                    "entry_id": entry["entry_id"],
                    "file": entry["file"],
                    "task_id": entry["task_id"],
                    "repo": entry["repo"],
                    "commit": commit,
                    "length": len(commit),
                    "reason": reason,
                }
            )
        else:
            unverified_commits.append(
                {
                    "entry_id": entry["entry_id"],
                    "file": entry["file"],
                    "task_id": entry["task_id"],
                    "repo": entry["repo"],
                    "commit": commit or "(empty)",
                    "ref": entry["ref"],
                }
            )
    commit_checks: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            key: pool.submit(curl_status, record["url"])
            for key, record in commit_check_map.items()
        }
        for key in sorted(commit_check_map):
            record = commit_check_map[key]
            record["status"] = futures[key].result()
            commit_checks.append(record)

    # Path checks are strictly per repository entry, using that entry's commit.
    path_checks: list[dict[str, Any]] = []
    for entry in entries:
        for sp in entry["source_paths"]:
            token = _normalize_source_path(sp)
            base = {
                "entry_id": entry["entry_id"],
                "file": entry["file"],
                "task_id": entry["task_id"],
                "repo": entry["repo"],
                "source_path": sp,
                "normalized_path": token,
                "commit": entry["commit_raw"] or None,
            }
            if entry["commit_status"] == "unverified":
                path_checks.append(
                    {
                        **base,
                        "status": "unverified_no_commit",
                        "binding": "entry_commit_unverified",
                    }
                )
                continue
            if entry["commit_status"] == "invalid":
                path_checks.append(
                    {
                        **base,
                        "status": "invalid_commit_no_path_check",
                        "binding": "entry_commit_invalid",
                    }
                )
                continue
            if token.endswith("/") or "directory" in sp.lower():
                path_checks.append(
                    {
                        **base,
                        "status": "unresolved_directory",
                        "binding": "entry_commit_valid",
                    }
                )
                continue
            rel = token.lstrip("/")
            url = f"https://raw.githubusercontent.com/{entry['repo']}/{entry['commit_raw']}/{rel}"
            path_checks.append(
                {
                    **base,
                    "url": url,
                    "status": curl_status(url),
                    "binding": "entry_commit_valid",
                }
            )

    bad_urls = {u: s for u, s in url_status.items() if s != 200}
    bad_commits = [c for c in commit_checks if c["status"] != 200]
    bad_paths = [p for p in path_checks if isinstance(p["status"], int) and p["status"] != 200]
    unresolved_paths = [p for p in path_checks if not isinstance(p["status"], int)]
    entry_detail = []
    for entry in entries:
        entry_paths = [p for p in path_checks if p["entry_id"] == entry["entry_id"]]
        entry_detail.append(
            {
                "entry_id": entry["entry_id"],
                "file": entry["file"],
                "task_id": entry["task_id"],
                "repo": entry["repo"],
                "commit": entry["commit_raw"],
                "commit_status": entry["commit_status"],
                "ref": entry["ref"],
                "path_checks": len(entry_paths),
                "bad_paths": sum(
                    1
                    for p in entry_paths
                    if isinstance(p["status"], int) and p["status"] != 200
                ),
                "unresolved_paths": sum(
                    1 for p in entry_paths if not isinstance(p["status"], int)
                ),
            }
        )
    unique_repos = sorted({entry["repo"] for entry in entries})
    return {
        "arm_dir": str(arm_dir),
        "evidence_files": [str(p) for p in evidence_files],
        "per_entry_binding": True,
        "unique_urls": len(all_urls),
        "url_status": url_status,
        "bad_urls": bad_urls,
        "repo_entries": len(entries),
        "unique_repos": len(unique_repos),
        "repository_entries": len(entries),
        "repository_entries_detail": entry_detail,
        "commit_checks": commit_checks,
        "commit_checks_count": len(commit_checks),
        "commit_strings_checked": len(entries),
        "bad_commits": bad_commits,
        "invalid_commits": invalid_commits,
        "invalid_commit_entries": len(invalid_commits),
        "unverified_commits": unverified_commits,
        "unverified_commit_entries": len(unverified_commits),
        "path_checks_count": len(path_checks),
        "bad_paths": bad_paths,
        "unresolved_paths_count": len(unresolved_paths),
        "unresolved_paths": unresolved_paths,
        "report_exists": report_path.is_file(),
        "report_chars": len(report_text),
    }


def audit_results_dir(results_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for arm_dir in sorted(p for p in results_dir.iterdir() if p.is_dir()):
        if arm_dir.name.startswith("preflight"):
            continue
        out[arm_dir.name] = audit_dir(arm_dir)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = audit_results_dir(Path(args.results_dir))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: {
                    "unique_urls": v["unique_urls"],
                    "bad_urls": len(v["bad_urls"]),
                    "repo_entries": v["repo_entries"],
                    "unique_repos": v["unique_repos"],
                    "bad_commits": len(v["bad_commits"]),
                    "invalid_commits": len(v["invalid_commits"]),
                    "bad_paths": len(v["bad_paths"]),
                    "unresolved_paths": v["unresolved_paths_count"],
                    "per_entry_binding": v["per_entry_binding"],
                }
                for k, v in out.items()
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
