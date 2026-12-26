"""Offline fail-closed tests for the canonical matched-scale runner."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest
from research.core_polling import runner
from research.v1_scale.runner import Cell
from research.v1_scale.workload import Params, build


def _cell() -> Cell:
    return Cell(system="mansio_readiness", n=64, seed=20270250)


def test_manifest_preserves_candidate_resource_fields(tmp_path: Path) -> None:
    manifest = tmp_path / "cells.json"
    manifest.write_text(json.dumps({
        "production_head": runner.PRODUCTION_HEAD,
        "production_tree": runner.PRODUCTION_TREE,
        "baseline_harness_tree": runner.BASELINE_HARNESS_TREE,
        "window_go": "core-test-window",
        "cells": [{
            "system": "mansio_readiness", "n": 64, "seed": 20270250,
            "db_workers": 2, "work_workers": 2, "readiness_max_interval_s": 1.0,
            "max_inflight": 128,
        }],
    }))
    window, cells = runner._load_manifest(manifest)
    assert window == "core-test-window"
    assert len(cells) == 1
    cell = cells[0]
    assert isinstance(cell, runner.CoreCell)
    assert (cell.db_workers, cell.work_workers) == (2, 2)
    assert cell.readiness_max_interval_s == 1.0
    assert cell.max_inflight == 128
    assert "db2-w2-r1-i128" in cell.id


def test_max_inflight_defaults_and_validation() -> None:
    arm = runner.resolve_arm("mansio_readiness")
    assert arm is not None and arm.max_inflight == 128
    for value in (0, -1):
        with pytest.raises(ValueError, match="max_inflight"):
            runner.resolve_arm("mansio_readiness", max_inflight=value)
    cell = runner.CoreCell("mansio_readiness", 64, 20270268, max_inflight=32)
    assert cell.arm().max_inflight == 32
    assert cell.id.endswith("-i32")


def test_manifest_rejects_unknown_fields_and_duplicate_ids(tmp_path: Path) -> None:
    base = {
        "production_head": runner.PRODUCTION_HEAD,
        "production_tree": runner.PRODUCTION_TREE,
        "baseline_harness_tree": runner.BASELINE_HARNESS_TREE,
        "window_go": "core-test-window",
    }
    path = tmp_path / "cells.json"
    path.write_text(json.dumps(base | {"cells": [{"system": "mansio", "n": 64, "typo": 1}]}))
    with pytest.raises(ValueError, match="unknown cell fields"):
        runner._load_manifest(path)
    path.write_text(json.dumps(base | {"cells": [
        {"system": "mansio", "n": 64, "seed": 20270250},
        {"system": "mansio", "n": 64, "seed": 20270250},
    ]}))
    with pytest.raises(ValueError, match="not unique"):
        runner._load_manifest(path)


def test_formal_cell_wrong_window_fails_before_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "require_lambda10", lambda _: None)
    monkeypatch.setattr(runner, "verify_source_tree", lambda: {"source_head": "pinned"})
    monkeypatch.setattr(runner, "verify_slot_lock", lambda: None)
    monkeypatch.setattr(runner, "_formal_resources", lambda: (runner.MIN_MEM_AVAILABLE_KB, set(range(12)), 10))
    monkeypatch.setenv("MANSIO_A7_WINDOW_GO", "wrong-window")
    out = tmp_path / "must-not-exist"
    with pytest.raises(RuntimeError, match="MANSIO_A7_WINDOW_GO"):
        runner.main(["cell", "--system", "mansio", "--n", "64", "--out", str(out)])
    assert not out.exists()


def test_formal_cell_window_tag_and_resource_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "require_lambda10", lambda _: None)
    monkeypatch.setattr(runner, "verify_source_tree", lambda: {"source_head": "pinned"})
    monkeypatch.setattr(runner, "verify_slot_lock", lambda: None)
    monkeypatch.setenv("MANSIO_A7_WINDOW_GO", "assigned-window")
    monkeypatch.setattr(runner, "_formal_resources", lambda: (runner.MIN_MEM_AVAILABLE_KB, set(range(12)), 10))
    assert runner.verify_formal_cell(_cell(), window_tag="assigned-window") == {"source_head": "pinned"}
    for resources, match in (
        ((runner.MIN_MEM_AVAILABLE_KB - 1, set(range(12)), 10), "MemAvailable"),
        ((runner.MIN_MEM_AVAILABLE_KB, set(range(11)), 10), "taskset"),
        ((runner.MIN_MEM_AVAILABLE_KB, set(range(12)), 0), "nice"),
    ):
        monkeypatch.setattr(runner, "_formal_resources", lambda resources=resources: resources)
        with pytest.raises(RuntimeError, match=match):
            runner.verify_formal_cell(_cell(), window_tag="assigned-window")


def test_source_tree_hash_matches_git_and_detects_dirty_bytes(tmp_path: Path) -> None:
    import subprocess

    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "ignored.pyc").write_bytes(b"ignored")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    blob = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input="x = 1\n",
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    env = dict(os.environ, GIT_INDEX_FILE=str(tmp_path / "index"))
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", f"100644,{blob},a.py"],
        env=env, check=True,
    )
    tree = subprocess.run(
        ["git", "-C", str(repo), "write-tree"], env=env, text=True, capture_output=True, check=True,
    ).stdout.strip()
    assert runner._git_tree_hash(root) == tree
    (root / "a.py").write_text("x = 2\n")
    assert runner._git_tree_hash(root) != tree

def test_verify_source_tree_rejects_wrong_head_and_dirty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANSIO_A7_SOURCE_HEAD", "0" * 40)
    monkeypatch.setenv("MANSIO_A7_HARNESS_HEAD", "1" * 40)
    monkeypatch.setenv("MANSIO_A7_HARNESS_TREE", "2" * 40)
    with pytest.raises(RuntimeError, match="MANSIO_A7_SOURCE_HEAD"):
        runner.verify_source_tree()


def test_dependency_coverage_has_all_required_categories() -> None:
    coverage = runner.dependency_coverage(build(Params(n_agents=64, seed=20270250)))
    assert coverage == {
        "intra_edges": 576,
        "inter_edges": 190,
        "mixed_tasks": 190,
        "intra_only_tasks": 386,
        "inter_only_tasks": 0,
    }


def _output(path: Path, role: str = "shard") -> None:
    path.write_text(json.dumps({
        "role": role, "hist": {}, "claims": [], "errors": {}, "polls": 0,
        "lock": {}, "proc": {"threads": 2}, "extra": {},
    }))


def test_output_integrity_rejects_missing_extra_and_malformed(tmp_path: Path) -> None:
    cfg = {"role": "shard", "out": str(tmp_path / "shard0.out.json")}
    (tmp_path / "shard0.cfg.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="missing child output"):
        runner.validate_output_files(tmp_path, Cell("mansio", 64, 20270250))
    _output(tmp_path / "shard0.out.json")
    _output(tmp_path / "extra.out.json")
    with pytest.raises(ValueError, match="extra/unregistered"):
        runner.validate_output_files(tmp_path, Cell("mansio", 64, 20270250))
    (tmp_path / "extra.out.json").unlink()
    (tmp_path / "shard0.out.json").write_text('{"role": "shard"} {"extra": true}')
    with pytest.raises(ValueError, match="Extra data"):
        runner.validate_output_files(tmp_path, Cell("mansio", 64, 20270250))


def test_publish_json_no_clobber_refuses_existing(tmp_path: Path) -> None:
    path = tmp_path / "cell.json"
    runner.publish_json_no_clobber(path, {"value": 1})
    assert json.loads(path.read_text()) == {"value": 1}
    with pytest.raises(FileExistsError):
        runner.publish_json_no_clobber(path, {"value": 2})
    assert json.loads(path.read_text()) == {"value": 1}
    assert list(tmp_path.glob("*.tmp-*")) == []


def test_slot_lock_requires_slot_parent_and_matching_owner(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    pid = os.getpid()
    (proc / str(pid)).mkdir()
    (proc / str(pid) / "stat").write_text(f"{pid} (python) S 1 1 1")
    (proc / str(pid) / "cmdline").write_bytes(b"python\0runner\0")
    (proc / "1").mkdir()
    (proc / "1" / "stat").write_text("1 (init) S 0 0 0")
    (proc / "1" / "cmdline").write_bytes(b"init\0")
    lock = tmp_path / "a7.lock"
    lock.touch()
    (proc / "locks").write_text("")
    with pytest.raises(RuntimeError, match="slot.sh"):
        runner.verify_slot_lock(proc=proc, lock_path=lock)


def _fake_proc_with_slot(tmp_path: Path) -> tuple[Path, Path, int]:
    proc = tmp_path / "proc"
    proc.mkdir()
    pid = os.getpid()
    parent = pid + 1000
    for current, ppid, command in (
        (pid, parent, b"python\0runner\0"),
        (parent, 1, b"bash\0research/a7_perf/slot.sh\0core-window\0"),
        (1, 0, b"init\0"),
    ):
        (proc / str(current)).mkdir()
        (proc / str(current) / "stat").write_text(f"{current} (test) S {ppid} 0 0")
        (proc / str(current) / "cmdline").write_bytes(command)
    lock = tmp_path / "a7.lock"
    lock.touch()
    fd_root = proc / str(parent) / "fd"
    fd_root.mkdir()
    (fd_root / "8").symlink_to(lock)
    return proc, lock, parent


def test_slot_lock_accepts_matching_slot_owner(tmp_path: Path) -> None:
    proc, lock, parent = _fake_proc_with_slot(tmp_path)
    info = lock.stat()
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    (proc / "locks").write_text(f"1: FLOCK ADVISORY WRITE {parent} {device} 0 EOF\n")
    runner.verify_slot_lock(proc=proc, lock_path=lock)


def test_slot_lock_allows_transient_flock_child_owner(tmp_path: Path) -> None:
    proc, lock, parent = _fake_proc_with_slot(tmp_path)
    info = lock.stat()
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    (proc / "locks").write_text(f"1: FLOCK ADVISORY WRITE {parent + 1} {device} 0 EOF\n")
    runner.verify_slot_lock(proc=proc, lock_path=lock)


def test_slot_lock_rejects_missing_inherited_descriptor(tmp_path: Path) -> None:
    proc, lock, parent = _fake_proc_with_slot(tmp_path)
    (proc / str(parent) / "fd" / "8").unlink()
    info = lock.stat()
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    (proc / "locks").write_text(f"1: FLOCK ADVISORY WRITE {parent} {device} 0 EOF\n")
    with pytest.raises(RuntimeError, match="inherited A7 lock descriptor"):
        runner.verify_slot_lock(proc=proc, lock_path=lock)


def test_candidate_output_requires_clean_metrics_and_thread_bound(tmp_path: Path) -> None:
    cell = Cell("mansio_readiness", 64, 20270250)
    output = tmp_path / "shard0.out.json"
    cfg = {"role": "shard", "out": str(output)}
    (tmp_path / "shard0.cfg.json").write_text(json.dumps(cfg))
    value = {
        "role": "shard", "hist": {}, "claims": [], "errors": {}, "polls": 0,
        "lock": {}, "proc": {"threads": 2},
        "extra": {
            "dump_errors": [], "readiness": {"scan_errors": 0}, "elastic": {"errors": 0},
        },
    }
    output.write_text(json.dumps(value))
    runner.validate_output_files(tmp_path, cell)
    value["proc"]["threads"] = runner.MAX_CANDIDATE_THREADS_PER_SHARD + 1
    output.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="thread guard"):
        runner.validate_output_files(tmp_path, cell)
    value["proc"]["threads"] = 2
    del value["extra"]["dump_errors"]
    output.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="candidate metrics missing"):
        runner.validate_output_files(tmp_path, cell)


def _claim_log_case(tmp_path: Path, *, fault: str, shard: str = "shard0") -> tuple[Path, Cell]:
    output = tmp_path / f"{shard}.out.json"
    output.write_text(json.dumps({"claims": []}))
    log = tmp_path / f"{shard}.claims.jsonl"
    log.write_text(json.dumps(["T", "A", 1, 7, 123.0]) + "\n")
    return tmp_path, Cell("mansio_readiness", 64, 20270250, fault=fault)


def test_claim_log_reconciles_only_crashed_shard_orphans(tmp_path: Path) -> None:
    wd, cell = _claim_log_case(tmp_path, fault="crash")
    report, issues = runner.claim_log_integrity(wd, cell)
    assert issues == []
    assert report["crash_orphans_reconciled"] == 1
    wd, cell = _claim_log_case(tmp_path, fault="")
    _, issues = runner.claim_log_integrity(wd, cell)
    assert any("unreconciled claim" in issue for issue in issues)
    wd, cell = _claim_log_case(tmp_path, fault="crash", shard="shard1")
    _, issues = runner.claim_log_integrity(wd, cell)
    assert any("unreconciled claim" in issue for issue in issues)
    (tmp_path / "final").mkdir()
    wd, cell = _claim_log_case(tmp_path / "final", fault="crash")
    _, issues = runner.claim_log_integrity(wd, cell, {"T": ("dead", "x", 2, 8, 1.0)})
    assert any("final status dead" in issue for issue in issues)


def test_claim_log_rejects_duplicate_fence_and_misplaced_torn_line(tmp_path: Path) -> None:
    wd, cell = _claim_log_case(tmp_path, fault="crash")
    log = wd / "shard0.claims.jsonl"
    record = json.dumps(["T", "A", 1, 7, 123.0])
    log.write_text(record + "\n" + record + "\n")
    _, issues = runner.claim_log_integrity(wd, cell)
    assert any("duplicate durable" in issue for issue in issues)
    log.write_text(record + "\n" + "{torn\n" + record + "\n")
    _, issues = runner.claim_log_integrity(wd, cell)
    assert any("malformed claim log" in issue for issue in issues)
    log.write_text(record + "\n" + "{torn")
    report, issues = runner.claim_log_integrity(wd, cell)
    assert not any("malformed claim log" in issue for issue in issues)
    assert report["torn_crash_tails"] == 1


def test_candidate_provenance_wrapper_does_not_recurse() -> None:
    from research.v1_scale import runner as base_runner

    cell = Cell("mansio_readiness", 64, 20270250)
    arm = runner.arm_for_cell(cell)
    assert arm is not None
    with runner._run_globals(cell, arm):
        result = base_runner.provenance()
    assert "core_polling_tree" in result
    assert "core_polling_head" in result


def test_protocol_issues_accepts_analyze_result_without_status_key() -> None:
    result = {
        "counts": {
            "n_tasks": 1,
            "verified": 1,
            "wrong_result": 0,
            "missing_rows": 0,
            "final_status": {"acked": 1},
        },
        "checks": {
            "all_verified": True,
            "dep_order_violations": 0,
            "double_accepted_ack": 0,
        },
        "end_reason": "drained",
        "errors": {},
        "ops": {"claim_hit": {"p99_ms": 1.0}},
        "series": [],
        "recovery": {"claims_without_ack_record": 0},
        "fault_log": [],
    }
    coverage = {"intra_edges": 1, "inter_edges": 1, "mixed_tasks": 1}
    cell = Cell("mansio_readiness", 64, 20270250)
    assert runner.protocol_issues(result, cell, coverage) == []


def test_fault_event_issues_checks_crash_and_pause_events() -> None:
    crash = Cell("mansio_readiness", 64, 20270250, fault="crash")
    pause = Cell("mansio_readiness", 64, 20270250, fault="pause")
    assert runner.fault_event_issues(
        crash,
        {
            "fault_log": [
                {"event": "SIGKILL shard0"},
                {"event": "respawn shard0"},
            ]
        },
    ) == []
    assert any(
        "respawn" in issue
        for issue in runner.fault_event_issues(crash, {"fault_log": [{"event": "SIGKILL shard0"}]})
    )
    assert runner.fault_event_issues(
        pause,
        {"fault_log": [{"event": "SIGSTOP shard0"}, {"event": "SIGCONT shard0"}]},
    ) == []
    assert runner.fault_event_issues(pause, {}) == ["missing fault_log"]
    assert runner.fault_event_issues(Cell("mansio_readiness", 64, 20270250), {}) == []


def test_protocol_issues_crash_without_fault_log_key_does_not_raise() -> None:
    result = {
        "counts": {
            "n_tasks": 1,
            "verified": 1,
            "wrong_result": 0,
            "missing_rows": 0,
            "final_status": {"acked": 1},
        },
        "checks": {
            "all_verified": True,
            "dep_order_violations": 0,
            "double_accepted_ack": 0,
        },
        "errors": {},
        "ops": {"claim_hit": {"p99_ms": 1.0}},
        "series": [],
        "recovery": {"claims_without_ack_record": 1},
    }
    coverage = {"intra_edges": 1, "inter_edges": 1, "mixed_tasks": 1}
    cell = Cell("mansio_readiness", 64, 20270250, fault="crash")
    assert runner.protocol_issues(result, cell, coverage) == []



def _execution_manifest(cells: list[dict], mode: str | None = None) -> dict:
    value = {
        "production_head": runner.PRODUCTION_HEAD,
        "production_tree": runner.PRODUCTION_TREE,
        "baseline_harness_tree": runner.BASELINE_HARNESS_TREE,
        "window_go": "core-test-window",
        "cells": cells,
    }
    if mode is not None:
        value["execution_mode"] = mode
    return value


def _paired_raw_cells() -> list[dict]:
    return [
        cell
        for seed in (20270600, 20270601)
        for cell in (
            {"system": "mansio", "n": 64, "seed": seed, "local_write_admission": True},
            {"system": "mansio_readiness", "n": 64, "seed": seed, "local_write_admission": True},
        )
    ]


def _run_mocked_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: dict,
    outcomes: list[dict | Exception],
    *,
    env: str | None = "1",
    published_cell: dict | None = None,
    published_cell_id: str | None = None,
    raw_published: str | None = None,
) -> tuple[int, list[str]]:
    manifest = tmp_path / "cells.json"
    manifest.write_text(json.dumps(value))
    monkeypatch.setattr(
        runner, "verify_formal_cell", lambda cell, window_tag: {"cell": cell.id}
    )
    if env is None:
        monkeypatch.delenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", raising=False)
    else:
        monkeypatch.setenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", env)
    calls: list[str] = []

    def execute(cell, out, window, *, guard=None):
        calls.append(cell.id)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        result = dict(outcome)
        result.setdefault("status", "ok")
        result.setdefault("protocol_clean", True)
        result.setdefault("protocol_issues", [])
        result["cell_id"] = published_cell_id or cell.id
        result["cell"] = (
            dict(published_cell) if published_cell is not None else asdict(cell)
        )
        destination = out / f"{cell.id}.json"
        if raw_published is not None:
            destination.write_text(raw_published)
        else:
            destination.write_text(json.dumps(result, allow_nan=True))
        return result

    monkeypatch.setattr(runner, "_execute_cell", execute)
    rc = runner.main([
        "matrix", "--manifest", str(manifest), "--out", str(tmp_path / "out")
    ])
    return rc, calls


def _clean() -> dict:
    return {"status": "ok", "protocol_clean": True, "protocol_issues": []}


def _nonclean() -> dict:
    return {
        "status": "ok",
        "protocol_clean": False,
        "protocol_issues": ["errors={'claim:OperationalError': 1}"],
    }


def test_manifest_execution_mode_defaults_and_rejects_unknown(tmp_path: Path) -> None:
    path = tmp_path / "cells.json"
    path.write_text(json.dumps(_execution_manifest(_paired_raw_cells()[:2])))
    window, cells, mode = runner._load_manifest_document(path)
    assert window == "core-test-window"
    assert len(cells) == 2
    assert mode == "stop_on_first_nonclean"
    assert runner._load_manifest(path) == (window, cells)
    path.write_text(json.dumps(_execution_manifest(_paired_raw_cells()[:2], "invalid")))
    with pytest.raises(ValueError, match="execution_mode"):
        runner._load_manifest_document(path)


def test_default_execution_still_stops_on_first_nonclean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(_paired_raw_cells()),
        [_nonclean(), _clean(), _clean(), _clean()],
    )
    assert rc == 1
    assert len(calls) == 1


def test_paired_nonclean_first_runs_partner_then_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(_paired_raw_cells(), "paired_blocks"),
        [_nonclean(), _clean(), _clean(), _clean()],
    )
    assert rc == 1
    assert len(calls) == 2


def test_paired_clean_pairs_advance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(_paired_raw_cells(), "paired_blocks"),
        [_clean(), _clean(), _clean(), _clean()],
    )
    assert rc == 0
    assert len(calls) == 4


@pytest.mark.parametrize(
    "outcome",
    [
        {"status": "harness_error", "protocol_clean": False},
        {"status": "ok", "aborted": "MemAvailable < 6 GiB", "protocol_clean": False},
        {
            "status": "ok",
            "protocol_clean": False,
            "protocol_issues": ["malformed claim log shard0:1"],
        },
        RuntimeError("guard failed"),
    ],
)
def test_paired_immediate_failures_skip_partner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: dict | Exception
) -> None:
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(_paired_raw_cells(), "paired_blocks"),
        [outcome, _clean(), _clean(), _clean()],
    )
    assert rc == 1
    assert len(calls) == 1


@pytest.mark.parametrize(
    "kind", ["odd", "same_arm", "mismatched_seed", "mismatched_cap", "mismatched_lwa"]
)
def test_paired_manifest_rejects_invalid_pairs_before_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    cells = _paired_raw_cells()
    if kind == "odd":
        cells = cells[:3]
    elif kind == "same_arm":
        cells[1]["system"] = "mansio"
        cells[1]["seed"] = 20270602
    elif kind == "mismatched_seed":
        cells[1]["seed"] += 10
    elif kind == "mismatched_lwa":
        cells[1]["local_write_admission"] = False
    else:
        cells[1]["cap_s"] = 99.0
    manifest = tmp_path / "cells.json"
    manifest.write_text(json.dumps(_execution_manifest(cells, "paired_blocks")))
    monkeypatch.setattr(
        runner,
        "verify_formal_cell",
        lambda *args, **kwargs: pytest.fail("guards ran for an invalid pair"),
    )
    out = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="paired"):
        runner.main(["matrix", "--manifest", str(manifest), "--out", str(out)])
    assert not out.exists()



def test_paired_lwa_environment_is_required_before_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env in (None, "", "0", "true"):
        rc, calls = _run_mocked_manifest(
            tmp_path,
            monkeypatch,
            _execution_manifest(_paired_raw_cells()[:2], "paired_blocks"),
            [_clean(), _clean()],
            env=env,
        )
        assert rc == 1
        assert calls == []
        assert not (tmp_path / "out").exists()


def test_paired_lwa_precell_rejects_baseline_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cells = _paired_raw_cells()[:2]
    for raw in cells:
        raw["local_write_admission"] = False
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(cells, "paired_blocks"),
        [_clean(), _clean()],
    )
    assert rc == 1
    assert calls == []
    assert not (tmp_path / "out").exists()


def test_paired_lwa_precell_rejects_candidate_arm_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cell = runner.CoreCell(
        "mansio_readiness", 64, 20270999, local_write_admission=True
    )
    monkeypatch.setattr(
        runner,
        "arm_for_cell",
        lambda _: runner.ArmConfig(
            system="mansio_readiness", local_write_admission=False
        ),
    )
    with pytest.raises(RuntimeError, match="resolved arm.local_write_admission"):
        runner._assert_paired_lwa_cell(cell)


def test_frozen_w2_lwa_mismatch_fails_and_w2c_manifest_passes() -> None:
    root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="local_write_admission"):
        runner._load_manifest_document(
            root / "docs/research/CORE_MATCHED_RESOURCE_W2_MANIFEST_20261226.json"
        )
    window, cells, mode = runner._load_manifest_document(
        root / "docs/research/CORE_MATCHED_RESOURCE_W2C_MANIFEST_20261226.json"
    )
    assert window == "core-readiness-20261226-w2c-matched-resource"
    assert mode == "paired_blocks"
    assert len(cells) == 38
    runner._validate_paired_cells(cells)
    assert all(cell.local_write_admission is True for cell in cells)


def test_w2_baseline_false_candidate_true_cannot_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cells = _paired_raw_cells()[:2]
    cells[0]["local_write_admission"] = False
    cells[1]["local_write_admission"] = True
    manifest = tmp_path / "cells.json"
    manifest.write_text(json.dumps(_execution_manifest(cells, "paired_blocks")))
    monkeypatch.setenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", "1")
    monkeypatch.setattr(
        runner,
        "verify_formal_cell",
        lambda *args, **kwargs: pytest.fail("guard ran for mismatched W2 arms"),
    )
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="local_write_admission"):
        runner.main(["matrix", "--manifest", str(manifest), "--out", str(out)])
    assert not out.exists()


@pytest.mark.parametrize(
    "published",
    [
        {},
        {"local_write_admission": False},
        {"local_write_admission": "true"},
        {"local_write_admission": 1},
        {"local_write_admission": None},
    ],
)
def test_post_cell_lwa_rejects_missing_false_and_non_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, published: dict
) -> None:
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(_paired_raw_cells(), "paired_blocks"),
        [_clean(), _clean(), _clean(), _clean()],
        published_cell=published,
    )
    assert rc == 1
    assert len(calls) == 1


def test_post_cell_lwa_rejects_malformed_and_mismatched_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    malformed_root = tmp_path / "malformed"
    malformed_root.mkdir()
    rc, calls = _run_mocked_manifest(
        malformed_root,
        monkeypatch,
        _execution_manifest(_paired_raw_cells()[:2], "paired_blocks"),
        [_clean(), _clean()],
        raw_published="{not-json",
    )
    assert rc == 1
    assert len(calls) == 1

    mismatch_root = tmp_path / "mismatch"
    mismatch_root.mkdir()
    rc, calls = _run_mocked_manifest(
        mismatch_root,
        monkeypatch,
        _execution_manifest(_paired_raw_cells()[:2], "paired_blocks"),
        [_clean(), _clean()],
        published_cell_id="different-cell",
    )
    assert rc == 1
    assert len(calls) == 1


def test_post_cell_lwa_sidecar_preserves_raw_and_no_clobber(tmp_path: Path) -> None:
    cell = Cell("mansio", 64, 20270999, local_write_admission=True)
    raw = {"cell_id": cell.id, "cell": {"local_write_admission": True}, "status": "ok"}
    destination = tmp_path / f"{cell.id}.json"
    destination.write_text(json.dumps(raw))
    before = destination.read_bytes()
    guard = runner._published_lwa_guard(cell, tmp_path)
    assert destination.read_bytes() == before
    assert guard["asserted_local_write_admission"] is True
    sidecar = tmp_path / f"{cell.id}.lwa_guard.json"
    value = json.loads(sidecar.read_text())
    assert value["check_identity"] == "paired_blocks.post_cell_lwa_v1"
    assert value["cell_id"] == cell.id
    assert value["asserted_local_write_admission"] is True
    sidecar.write_text("sentinel")
    with pytest.raises(FileExistsError):
        runner._published_lwa_guard(cell, tmp_path)
    assert sidecar.read_text() == "sentinel"
    assert destination.read_bytes() == before


def test_post_cell_pair_guard_rejects_mismatch() -> None:
    cells = [
        Cell("mansio", 64, 20270999, local_write_admission=True),
        runner.CoreCell(
            "mansio_readiness", 64, 20270999, local_write_admission=True
        ),
    ]
    guards = [
        {
            "check_identity": "paired_blocks.post_cell_lwa_v1",
            "cell_id": cells[0].id,
            "asserted_local_write_admission": True,
        },
        {
            "check_identity": "paired_blocks.post_cell_lwa_v1",
            "cell_id": cells[1].id,
            "asserted_local_write_admission": False,
        },
    ]
    with pytest.raises(RuntimeError, match="LWA guard"):
        runner._assert_paired_lwa_guards(cells, guards)


def test_default_mode_does_not_apply_paired_lwa_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cells = _paired_raw_cells()
    for raw in cells:
        raw["local_write_admission"] = False
    rc, calls = _run_mocked_manifest(
        tmp_path,
        monkeypatch,
        _execution_manifest(cells),
        [_nonclean(), _clean(), _clean(), _clean()],
        env=None,
    )
    assert rc == 1
    assert len(calls) == 1



def test_paired_result_records_guard_without_rewriting_published_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cells = [
        Cell("mansio", 64, 20270999, local_write_admission=True),
        runner.CoreCell(
            "mansio_readiness", 64, 20270999, local_write_admission=True
        ),
    ]
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", "1")
    returned = []
    raw_before = {}

    def execute(cell, out, window, *, guard=None):
        result = {
            "cell_id": cell.id,
            "cell": asdict(cell),
            "status": "ok",
            "protocol_clean": True,
            "protocol_issues": [],
        }
        destination = out / f"{cell.id}.json"
        destination.write_text(json.dumps(result))
        raw_before[cell.id] = destination.read_bytes()
        returned.append(result)
        return result

    monkeypatch.setattr(runner, "_execute_cell", execute)
    guards = {cell.id: {} for cell in cells}
    assert runner._run_paired_cells(cells, out, "window", guards) == 0
    assert len(returned) == 2
    for result in returned:
        assert result["lwa_guard"]["asserted_local_write_admission"] is True
        assert result["lwa_guard"]["check_identity"] == "paired_blocks.post_cell_lwa_v1"
        assert (out / f"{result['cell_id']}.json").read_bytes() == raw_before[result["cell_id"]]



def test_second_arm_lwa_failure_stops_before_next_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "cells.json"
    manifest.write_text(json.dumps(_execution_manifest(_paired_raw_cells(), "paired_blocks")))
    _, cells, _ = runner._load_manifest_document(manifest)
    monkeypatch.setenv("MANSIO_V1_LOCAL_WRITE_ADMISSION", "1")
    monkeypatch.setattr(
        runner, "verify_formal_cell", lambda cell, window_tag: {"cell": cell.id}
    )
    calls = []
    published_lwa = iter((True, False, True, True))

    def execute(cell, out, window, *, guard=None):
        calls.append(cell.id)
        result = {
            "cell_id": cell.id,
            "cell": asdict(cell),
            "status": "ok",
            "protocol_clean": True,
            "protocol_issues": [],
        }
        result["cell"]["local_write_admission"] = next(published_lwa)
        (out / f"{cell.id}.json").write_text(json.dumps(result))
        return result

    monkeypatch.setattr(runner, "_execute_cell", execute)
    out = tmp_path / "out"
    assert runner.main(["matrix", "--manifest", str(manifest), "--out", str(out)]) == 1
    assert calls == [cells[0].id, cells[1].id]
    assert (out / f"{cells[0].id}.json").is_file()
    assert (out / f"{cells[1].id}.json").is_file()
    assert not (out / f"{cells[2].id}.json").exists()
