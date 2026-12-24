"""Smoke tests for the self-hosted workload adapter (light; no lambda10, no model calls)."""

from __future__ import annotations

import hashlib
import json

import pytest

from research.self_hosted.adapter import Attempt, run_baseline, run_mansio
from research.self_hosted.ledger import Ledger
from research.self_hosted.oracle import Verdict, check_manifest, check_review, validate_evidence
from research.self_hosted.protocol import load_graph, topo_order
from research.self_hosted.runtime_guard import assert_frozen_runtime, src_tree_hash

GRAPH = [
    {"id": "a", "title": "profile"},
    {"id": "b", "title": "impl", "requires": ["a"]},
    {"id": "c", "title": "combine", "requires": ["b"]},
]


def test_graph_validation():
    assert [t.id for t in topo_order(load_graph(GRAPH))] == ["a", "b", "c"]
    with pytest.raises(ValueError, match="cycle"):
        load_graph([{"id": "x", "requires": ["y"]}, {"id": "y", "requires": ["x"]}])
    with pytest.raises(ValueError, match="unknown"):
        load_graph([{"id": "x", "requires": ["nope"]}])
    with pytest.raises(ValueError, match="duplicate"):
        load_graph([{"id": "x"}, {"id": "x"}])


def _clock():
    t = [0.0]

    def tick():
        t[0] += 1.0
        return t[0]

    return tick


def test_mansio_arm_acks_only_valid_and_dependants_wait(tmp_path):
    tasks = load_graph(GRAPH)
    calls = []

    def execute(t):
        calls.append(t.id)
        return Attempt(head_sha=f"h-{t.id}-{len(calls)}", score=float(len(calls)), cost=0.0)

    def validate(t, a):
        # b is invalid on its first attempt only
        bad = t.id == "b" and calls.count("b") == 1
        return Verdict(not bad, "T2", "no review" if bad else "")

    ledger = Ledger(tmp_path / "l.jsonl", clock=_clock())
    ok = run_mansio(tasks, tmp_path / "q.db", execute, validate, ledger)
    assert ok == {"a": True, "b": True, "c": True}
    assert calls == ["a", "b", "b", "c"]  # b retried after an invalid attempt; c waited for b
    rows = ledger.rows()
    assert [(r["task_id"], r["valid"]) for r in rows] == [("a", True), ("b", False), ("b", True), ("c", True)]


def test_failed_task_skips_dependants_and_invalid_never_moves_best(tmp_path):
    tasks = load_graph(GRAPH)
    ledger = Ledger(tmp_path / "l.jsonl", clock=_clock())
    ran = []

    def execute(t):
        ran.append(t.id)
        return Attempt("h", 99.0 if t.id == "b" else 1.0, 0.5)

    ok = run_mansio(tasks, tmp_path / "q.db", execute,
                    lambda t, a: Verdict(t.id != "b", "T3", "ci red"), ledger, max_attempts=2)
    assert ok == {"a": True, "b": False, "c": False}
    assert "c" not in ran
    curve = ledger.best_valid_curve("mansio")
    assert max(p["best_valid"] for p in curve if p["best_valid"] is not None) == 1.0  # invalid 99 ignored
    assert curve[-1]["cum_cost"] == pytest.approx(1.5)


def test_baseline_arm_uses_same_interface(tmp_path):
    tasks = load_graph(GRAPH)
    ledger = Ledger(tmp_path / "l.jsonl", clock=_clock())
    ok = run_baseline(tasks, lambda t: Attempt("h", 1.0, 0.0), lambda t, a: Verdict(True, "T3"), ledger)
    assert all(ok.values()) and {r["arm"] for r in ledger.rows()} == {"baseline"}


def test_oracle_tiers(tmp_path):
    f = tmp_path / "raw.json"
    f.write_text("data")
    man = tmp_path / "SHA256SUMS"
    man.write_text(f"{hashlib.sha256(b'data').hexdigest()}  raw.json\n")
    assert check_manifest(tmp_path, man).ok
    f.write_text("tampered")
    v = check_manifest(tmp_path, man)
    assert not v.ok and v.tier == "T1"
    f.write_text("data")
    rev, ci = tmp_path / "rev.json", tmp_path / "ci.json"
    rev.write_text(json.dumps({"head": "H1", "verdict": "PASS"}))
    ci.write_text(json.dumps({"head": "H1", "conclusion": "success"}))
    assert validate_evidence(root=tmp_path, manifest=man, review=rev, ci=ci, head_sha="H1").ok
    stale = validate_evidence(root=tmp_path, manifest=man, review=rev, ci=ci, head_sha="H2")
    assert not stale.ok and stale.tier == "T2"  # review is for another head
    assert not check_review(tmp_path / "missing.json", "H1").ok


def test_frozen_runtime_guard(tmp_path):
    rt = tmp_path / "rt" / "src"
    rt.mkdir(parents=True)
    (rt / "m.py").write_text("x = 1\n")
    pinned = src_tree_hash(rt)
    other = tmp_path / "target"
    other.mkdir()
    assert_frozen_runtime(rt, pinned, [other])
    with pytest.raises(RuntimeError, match="overlaps"):
        assert_frozen_runtime(rt, pinned, [tmp_path / "rt"])
    (rt / "m.py").write_text("x = 2\n")
    with pytest.raises(RuntimeError, match="changed"):
        assert_frozen_runtime(rt, pinned, [other])
