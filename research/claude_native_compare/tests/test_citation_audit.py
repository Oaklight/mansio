from __future__ import annotations

import json
from pathlib import Path

from research.claude_native_compare import citation_audit


def _write_evidence(path: Path, repositories: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "task_id": "T1_durable_workflows",
        "kind": "literature",
        "project": "P1",
        "summary": "probe",
        "findings": [
            {
                "source_title": "repo",
                "url": "https://github.com/example/repo",
                "date_text": "unverified",
                "claim": "claim",
                "relevance": "relevance",
            }
        ],
        "repositories": repositories,
        "notes_markdown": "notes",
        "messages": [],
        "subtasks": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _repo(commit: str, paths: list[str], name: str = "example/repo") -> dict:
    return {"repo": name, "url": f"https://github.com/{name}", "commit": commit, "ref": "main", "source_paths": paths}


def test_per_entry_commit_path_binding_no_cross_commit_checks(tmp_path: Path, monkeypatch) -> None:
    arm = tmp_path / "arm"
    commit_a = "a" * 40
    commit_b = "b" * 40
    _write_evidence(
        arm / "evidence" / "T1.json",
        [
            _repo(commit_a, ["path_a.py:1-2"]),
            _repo(commit_b, ["path_b.py:3-4"]),
            _repo("unverified", ["path_c.py"]),
            _repo("abc1234", ["path_d.py"]),
        ],
    )
    requested: list[str] = []

    def fake_curl(url: str, timeout: int = 20) -> int:
        requested.append(url)
        return 200

    monkeypatch.setattr(citation_audit, "curl_status", fake_curl)
    result = citation_audit.audit_dir(arm)
    assert result["per_entry_binding"] is True
    assert result["repository_entries"] == 4
    assert result["unique_repos"] == 1
    assert result["path_checks_count"] == 4
    assert result["commit_strings_checked"] == 4
    assert result["invalid_commit_entries"] == 1
    assert result["unverified_commit_entries"] == 1
    assert result["commit_checks_count"] == 2

    path_requests = [u for u in requested if "raw.githubusercontent.com" in u]
    assert path_requests == [
        f"https://raw.githubusercontent.com/example/repo/{commit_a}/path_a.py",
        f"https://raw.githubusercontent.com/example/repo/{commit_b}/path_b.py",
    ]
    # No cross-product: commit_a is never used for entry 2's path, nor vice versa.
    assert not any(commit_b in u and "path_a.py" in u for u in requested)
    assert not any(commit_a in u and "path_b.py" in u for u in requested)
    assert result["bad_paths"] == []
    assert result["unresolved_paths_count"] == 2
    statuses = {p["status"] for p in result["unresolved_paths"]}
    assert statuses == {"unverified_no_commit", "invalid_commit_no_path_check"}
    assert result["invalid_commits"][0]["commit"] == "abc1234"
    assert result["invalid_commits"][0]["entry_id"].startswith("evidence/T1.json#")


def test_per_entry_binding_keeps_unverified_commit_entry_unresolved_even_if_repo_has_valid_commit(
    tmp_path: Path, monkeypatch
) -> None:
    arm = tmp_path / "arm"
    commit = "c" * 40
    _write_evidence(
        arm / "artifacts" / "T1.json",
        [
            _repo(commit, ["good.py"]),
            _repo("unverified", ["other.py"]),
        ],
    )
    monkeypatch.setattr(citation_audit, "curl_status", lambda url, timeout=20: 200)
    result = citation_audit.audit_dir(arm)
    assert result["path_checks_count"] == 2
    unresolved = result["unresolved_paths"]
    assert len(unresolved) == 1
    assert unresolved[0]["source_path"] == "other.py"
    assert unresolved[0]["commit"] == "unverified"
    assert unresolved[0]["status"] == "unverified_no_commit"


def test_extract_entries_ignores_legacy_repo_mapping_cross_product(tmp_path: Path) -> None:
    arm = tmp_path / "arm"
    commit_a = "d" * 40
    commit_b = "e" * 40
    _write_evidence(
        arm / "evidence" / "T1.json",
        [_repo(commit_a, ["a.py"]), _repo(commit_b, ["b.py"])],
    )
    entries = citation_audit.extract_entries([arm / "evidence" / "T1.json"])["entries"]
    assert [(e["commit_raw"], e["source_paths"]) for e in entries] == [
        (commit_a, ["a.py"]),
        (commit_b, ["b.py"]),
    ]


def test_duplicate_basenames_across_evidence_and_artifacts_have_distinct_entry_ids(
    tmp_path: Path, monkeypatch
) -> None:
    arm = tmp_path / "arm"
    commit_a = "1" * 40
    commit_b = "2" * 40
    _write_evidence(arm / "evidence" / "same.json", [_repo(commit_a, ["a.py"])])
    _write_evidence(arm / "artifacts" / "same.json", [_repo(commit_b, ["b.py"])])
    monkeypatch.setattr(citation_audit, "curl_status", lambda url, timeout=20: 200)
    result = citation_audit.audit_dir(arm)
    assert result["repository_entries"] == 2
    entry_ids = [entry["entry_id"] for entry in result["repository_entries_detail"]]
    assert entry_ids == ["evidence/same.json#0:0", "artifacts/same.json#0:0"]
    assert len(set(entry_ids)) == 2
    assert [entry["path_checks"] for entry in result["repository_entries_detail"]] == [1, 1]
    assert sum(entry["path_checks"] for entry in result["repository_entries_detail"]) == result["path_checks_count"] == 2
