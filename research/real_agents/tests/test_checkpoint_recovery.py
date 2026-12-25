"""Real local subprocess fault tests using only Stage D's dry/fake transport."""

import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest
from research.real_agents import run as R
from research.v1_scale.stage_d import run_d


def _price(tmp_path):
    path = tmp_path / "prices.json"
    path.write_text(json.dumps({"mansio/gpt-6-luna": {
        "in_usd_per_mtok": 0, "out_usd_per_mtok": 0, "source": "TEST-free", "verified": True}}))
    return path


def _args(tmp_path, *extra):
    return ["--dry", "--group", "2", "--label", "recovery", "--out", str(tmp_path / "out"),
            "--price-file", str(_price(tmp_path)), "--scratch", str(tmp_path), "--agents", "4",
            "--limit", "2", "--k", "3", "--wall-cap", "120", "--backoff-s", "0.01",
            "--poll-s", "0.02", "--oracle-limit-s", "8", "--oracle-slots", "4",
            "--lease-ms", "10000", "--est-call-s", "0.01", "--dry-config", '{"latency":0.2}', *extra]


def _events(out: Path, agents=None):
    rows = []
    paths = [out / f"recovery.agent{i}.jsonl" for i in agents] if agents is not None else out.glob("recovery.agent[0-9]*.jsonl")
    for path in paths:
        rows.extend(json.loads(line) for line in path.read_text().splitlines())
    return rows


def _wait_for(predicate, timeout=30, errors=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if errors:
            pytest.fail(f"runner failed while waiting: {errors!r}")
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail(f"condition did not become true before timeout; runner errors={errors!r}")


def test_sigkill_leaves_checkpoint_and_surviving_shard_resumes(tmp_path, monkeypatch):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    real_run = run_d.run
    captured = {}

    def run_with_fault(a):
        captured["args"] = a
        a.kill = False  # the test enables the existing fault arm only after durable evidence exists
        return real_run(a)

    monkeypatch.setattr(run_d, "run", run_with_fault)
    errors = []

    def target():
        try:
            R.main(_args(tmp_path))
        except BaseException as exc:  # noqa: BLE001 - propagate runner exits to the test thread
            errors.append(exc)

    thread = threading.Thread(target=target)
    thread.start()
    try:
        _wait_for(lambda: "args" in captured, errors=errors)
        out = tmp_path / "out"
        def saved_identity():
            if not out.exists():
                return None
            return next((e["agent"] for e in _events(out) if e.get("ev") == "checkpoint"
                         and e.get("action") == "save"), None)

        _wait_for(lambda: saved_identity() is not None, errors=errors)
        victim = saved_identity()
        captured["args"].kill = True
        captured["args"].kill_agent = victim
        captured["args"].kill_after = 0
        thread.join(timeout=120)
        assert not thread.is_alive() and not errors
    finally:
        thread.join(timeout=10)
    assert not thread.is_alive() and not errors
    out = tmp_path / "out"
    raw = json.loads((out / "recovery.json").read_text())
    report = json.loads((out / "recovery.real_agents.postcheck.json").read_text())
    events = _events(out)
    checkpoints = [e for e in events if e.get("ev") == "checkpoint"]
    assert raw["end_reason"] == "all_done" and raw["units"]["open"] == 0
    assert raw["units"]["verified"] > 0 and raw["faults"]
    victim_shard = int(victim[1:]) // 2
    domain = {f"a{i}" for i in range(victim_shard * 2, victim_shard * 2 + 2)}
    survivors = {f"a{i}" for i in range(4)} - domain
    assert all(f["killed"] in domain and f["shard"] == victim_shard for f in raw["faults"])
    assert any(f["killed"] == victim for f in raw["faults"])
    assert report["passed"], report
    assert any(e.get("action") == "save" for e in checkpoints)
    assert any(e.get("action") == "load" for e in checkpoints)
    assert any(e.get("action") == "resume_call" for e in checkpoints)
    loads = [e for e in checkpoints if e.get("action") == "load"]
    assert all(e["agent"] in survivors for e in loads)


def test_sigstop_sigcont_preserves_shard_and_finishes(tmp_path, monkeypatch):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    captured = {}
    real_install = R.install

    def capture(*args, **kwargs):
        leaders, previous = real_install(*args, **kwargs)
        captured["leaders"] = leaders
        return leaders, previous

    monkeypatch.setattr(R, "install", capture)
    errors = []

    def target():
        try:
            R.main(_args(tmp_path))
        except BaseException as exc:  # noqa: BLE001 - propagate runner exits to the test thread
            errors.append(exc)

    thread = threading.Thread(target=target)
    thread.start()
    leader = None
    stopped = False
    try:
        _wait_for(lambda: "leaders" in captured and 0 in captured["leaders"], errors=errors)
        leader = captured["leaders"][0]
        out = tmp_path / "out"
        _wait_for(lambda: out.exists() and any(e.get("ev") == "checkpoint" and e.get("action") == "save"
                                               for e in _events(out)), errors=errors)
        os.kill(leader.pid, signal.SIGSTOP)
        stopped = True
        before = len(_events(out, agents=(0, 1)))
        time.sleep(0.4)
        assert len(_events(out, agents=(0, 1))) == before  # both identity threads in this shard are paused
        os.kill(leader.pid, signal.SIGCONT)
        stopped = False
        thread.join(timeout=120)
        assert not thread.is_alive() and not errors
    finally:
        if stopped and leader is not None:
            os.kill(leader.pid, signal.SIGCONT)
        thread.join(timeout=10)
        if thread.is_alive() and leader is not None:
            leader.kill()
            thread.join(timeout=10)
    assert not thread.is_alive() and not errors
    raw = json.loads((tmp_path / "out" / "recovery.json").read_text())
    report = json.loads((tmp_path / "out" / "recovery.real_agents.postcheck.json").read_text())
    events = _events(tmp_path / "out")
    assert raw["end_reason"] == "all_done" and raw["units"]["open"] == 0 and raw["units"]["verified"] > 0
    assert report["passed"], report
    starts = [e for e in events if e.get("ev") == "agent_start"]
    assert len(starts) == 4 and len({e["pid"] for e in starts}) == 2  # continue, not restart
    assert not [e for e in events if e.get("ev") == "checkpoint" and e.get("action") == "load"]
