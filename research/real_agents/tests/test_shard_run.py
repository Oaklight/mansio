import json
import signal
import threading
import time

import pytest
from research.real_agents import run as R
from research.real_agents import shard
from research.v1_scale.stage_d import run_d


def _args(tmp_path, *extra):
    pf = tmp_path / "p.json"
    pf.write_text(json.dumps({"mansio/gpt-6-luna": {"in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0,
                                                     "source": "TEST-free", "verified": True}}))
    return ["--dry", "--out", str(tmp_path / "out"), "--price-file", str(pf), "--scratch", str(tmp_path),
            "--agents", "2", "--limit", "2", "--wall-cap", "10", "--dry-config", '{"latency":0.01}', *extra]


def _result():
    return {"end_reason": "all_done", "empty_acks": 0, "units": {"open": 0, "verified": 1},
            "metrics": {"duplicate_acks": 0, "lost_tasks": 0, "isolation_violations": 0, "calls": 1},
            "children_left_running": 0, "children_needing_sigkill": 0, "key_leak_files": [], "faults": []}


class _Leader:
    def __init__(self, rc):
        self.rc = rc
        self.returncode = rc
        self.pid = 123

    def poll(self):
        return self.rc

    def terminate(self):
        self.returncode = -signal.SIGTERM
        self.rc = self.returncode


def _write_start(out, label, i):
    controller = out / f"{label}.controller.jsonl"
    if not controller.exists():
        controller.write_text("")
    (out / f"{label}.agent{i}.jsonl").write_text(json.dumps({"ev": "agent_start", "agent": f"a{i}", "t": 1.0}) + "\n")


def _shard(rc):
    leader = _Leader(rc)
    wrapped = R._Shard(leader)
    wrapped.terminate_called = rc == -signal.SIGTERM
    return wrapped


def test_shards_run_identities_in_few_processes(tmp_path, monkeypatch):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    (tmp_path / "p.json").write_text(json.dumps({"mansio/gpt-6-luna": {
        "in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0, "source": "TEST-free", "verified": True}}))
    R.main(["--group", "4", "--dry", "--out", str(tmp_path / "out"), "--price-file", str(tmp_path / "p.json"),
            "--scratch", str(tmp_path), "--agents", "8", "--limit", "2", "--topology", "inter", "--m", "2",
            "--k", "3", "--wall-cap", "90", "--backoff-s", "0.01", "--poll-s", "0.05", "--oracle-limit-s", "1.0",
            "--dry-config", '{"latency":0.01}'])
    assert run_d.subprocess.Popen is original
    report = json.loads((tmp_path / "out" / "inter-k8.real_agents.postcheck.json").read_text())
    assert report["passed"], report
    assert report["shard_returncodes"] == {"0": -signal.SIGTERM, "1": -signal.SIGTERM}
    ev = [json.loads(line) for i in range(8) for line in
          (tmp_path / "out" / f"inter-k8.agent{i}.jsonl").read_text().splitlines()]
    assert len({e["agent"] for e in ev if e["ev"] == "agent_start"}) == 8
    assert len({e["pid"] for e in ev if e["ev"] == "agent_start"}) == 2


def test_fault_records_cover_the_whole_shard_only():
    class Proc:
        fault_domain = ("a0", "a1")
        shard = 0

    rows = [("a0", "task0", 1, 10), ("a2", "task2", 1, 10), ("a1", "task1", 2, 20)]
    records = run_d.fault_records(rows, "a1", Proc(), 10.0)
    assert [(f["killed"], f["task"], f["shard"]) for f, _ in records] == [
        ("a0", "task0", 0), ("a1", "task1", 0)]
    assert [(e["agent"], e["task"]) for _, e in records] == [("a0", "task0"), ("a1", "task1")]

    class Plain:
        pass

    assert len(run_d.fault_records(rows, "a2", Plain(), 10.0)) == 1


def test_shard_sigkill_recovers_claims_on_surviving_shard(tmp_path, monkeypatch):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    real_run = run_d.run
    captured = {}

    def run_with_fault(a):
        captured["args"] = a
        a.kill = False  # enable the existing controller fault only after the selected claim is durable
        return real_run(a)

    monkeypatch.setattr(run_d, "run", run_with_fault)
    errors = []

    def target():
        try:
            R.main(["--group", "2", "--dry", "--out", str(tmp_path / "out"), "--price-file", str(tmp_path / "p.json"),
                    "--scratch", str(tmp_path), "--agents", "4", "--limit", "2", "--topology", "intra", "--k", "4",
                    "--wall-cap", "120", "--backoff-s", "0.01", "--poll-s", "0.02", "--oracle-limit-s", "8.0",
                    "--dry-config", '{"latency":0.02}', "--lease-ms", "10000", "--est-call-s", "0.01",
                    "--oracle-slots", "4"])
        except BaseException as exc:  # noqa: BLE001 - propagate runner exits to the test thread
            errors.append(exc)

    (tmp_path / "p.json").write_text(json.dumps({"mansio/gpt-6-luna": {
        "in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0, "source": "TEST-free", "verified": True}}))
    thread = threading.Thread(target=target)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while "args" not in captured and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "args" in captured and not errors
        out = tmp_path / "out"
        victim = None
        while time.monotonic() < deadline and victim is None:
            if out.exists():
                for i in range(4):
                    path = out / f"intra-k4.agent{i}.jsonl"
                    if not path.exists():
                        continue
                    rows = [json.loads(line) for line in path.read_text().splitlines()]
                    if any(e.get("ev") == "claim" for e in rows):
                        victim = f"a{i}"
                        break
            if victim is None:
                time.sleep(0.01)
        assert victim is not None, "no identity claimed work"
        captured["args"].kill = True
        captured["args"].kill_agent = victim
        captured["args"].kill_after = 0
        thread.join(timeout=120)
        assert not thread.is_alive() and not errors
    finally:
        thread.join(timeout=10)
    assert not thread.is_alive() and not errors
    raw = json.loads((out / "intra-k4.json").read_text())
    report = json.loads((out / "intra-k4.real_agents.postcheck.json").read_text())
    assert raw["end_reason"] == "all_done" and raw["units"]["failed"] == 0 and raw["units"]["blocked"] == 0
    assert raw["verified_results"] > 0
    victim_shard = int(victim[1:]) // 2
    domain = {f"a{i}" for i in range(victim_shard * 2, victim_shard * 2 + 2)}
    survivors = {f"a{i}" for i in range(4)} - domain
    assert raw["faults"] and all(f["shard"] == victim_shard and f["killed"] in domain for f in raw["faults"])
    assert any(f["killed"] == victim for f in raw["faults"])
    resumed = {r["task"]: r for r in raw["metrics"]["resume"]}
    assert {f["task"] for f in raw["faults"]} <= set(resumed)
    assert all(r["resumer"] in survivors for r in resumed.values())
    assert report["passed"], report
    killed_group = str(victim_shard)
    other_group = str(1 - victim_shard)
    assert report["shard_returncodes"] == {killed_group: -signal.SIGKILL, other_group: -signal.SIGTERM}


def test_postcheck_accepts_only_matching_intentional_shard_kill(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    with (out / "current.agent0.jsonl").open("a") as f:
        f.write(json.dumps({"ev": "claim", "agent": "a0", "task": "x", "attempt": 1, "fence": 2, "t": 1.5}) + "\n")
    (out / "current.controller.jsonl").write_text(
        json.dumps({"ev": "fault", "agent": "a0", "task": "x", "attempt": 1, "fence": 2, "shard": 0, "t": 2.0}) + "\n")
    result = _result()
    result["faults"] = [{"killed": "a0", "task": "x", "attempt": 1, "fence": 2, "shard": 0}]
    leader = _shard(-signal.SIGKILL)
    leader.kill_called = True
    leader.fault_domain, leader.shard = ("a0", "a1"), 0
    report = R._postcheck(result, out, "current", 2, 2, {0: leader})
    assert report["passed"], report
    for index, (bad_faults, marker, message) in enumerate([
        ([], True, "result/controller fault mismatch"),
        (result["faults"], False, "intentional-kill marker"),
    ]):
        bad_out = tmp_path / f"bad-{index}"
        bad_out.mkdir()
        for i in range(2):
            _write_start(bad_out, "current", i)
        with (bad_out / "current.agent0.jsonl").open("a") as f:
            f.write(json.dumps({"ev": "claim", "agent": "a0", "task": "x", "attempt": 1, "fence": 2, "t": 1.5}) + "\n")
        (bad_out / "current.controller.jsonl").write_text(
            json.dumps({"ev": "fault", "agent": "a0", "task": "x", "attempt": 1, "fence": 2, "shard": 0, "t": 2.0}) + "\n")
        bad_result = _result()
        bad_result["faults"] = bad_faults
        bad_leader = _shard(-signal.SIGKILL)
        bad_leader.kill_called = marker
        bad_leader.fault_domain, bad_leader.shard = ("a0", "a1"), 0
        bad_report = R._postcheck(bad_result, bad_out, "current", 2, 2, {0: bad_leader})
        assert not bad_report["passed"] and any(message in p for p in bad_report["problems"])


@pytest.mark.parametrize("group", ["0", "-1", "bad"])
def test_invalid_group_is_rejected_before_run(tmp_path, monkeypatch, group):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("run_d.run must not be called"))
    with pytest.raises(SystemExit):
        R.main(_args(tmp_path, "--group", group))


def test_missing_group_value_is_rejected(tmp_path):
    with pytest.raises(SystemExit):
        R.main(_args(tmp_path, "--group"))


def test_nonpositive_agents_is_rejected_before_run(tmp_path, monkeypatch):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("run_d.run must not be called"))
    args = _args(tmp_path)
    args[args.index("--agents") + 1] = "0"
    with pytest.raises(SystemExit, match="agents"):
        R.main(args)


@pytest.mark.parametrize("config", ["null", "[]", "1", '"text"', "true", "{bad"])
def test_dry_config_must_be_an_object(tmp_path, monkeypatch, config):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("run_d.run must not be called"))
    args = _args(tmp_path)
    args[args.index("--dry-config") + 1] = config
    with pytest.raises(SystemExit, match="dry-config"):
        R.main(args)


def test_popen_is_restored_when_stage_d_raises(tmp_path, monkeypatch):
    sentinel = object()
    monkeypatch.setattr(run_d.subprocess, "Popen", sentinel)

    def fail(a):
        raise RuntimeError("boom")

    monkeypatch.setattr(run_d, "run", fail)
    with pytest.raises(RuntimeError, match="boom"):
        R.main(_args(tmp_path))
    assert run_d.subprocess.Popen is sentinel


def test_existing_label_artifacts_are_not_overwritten(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "intra-k2.agent0.jsonl").write_text("old evidence\n")
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("run_d.run must not be called"))
    with pytest.raises(SystemExit, match="fresh label"):
        R.main(_args(tmp_path))
    assert (out / "intra-k2.agent0.jsonl").read_text() == "old evidence\n"


def test_postcheck_ignores_old_labels_and_preserves_raw_result(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    label = "current"
    for i in range(2):
        _write_start(out, label, i)
    (out / "old.agent0.jsonl").write_text(json.dumps({"ev": "identity_error", "agent": "a0"}) + "\n")
    raw = out / f"{label}.json"
    raw.write_bytes(b"raw stage-d result\n")
    report = R._postcheck(_result(), out, label, 2, 2, {0: _shard(-signal.SIGTERM)})
    assert report["passed"], report
    assert raw.read_bytes() == b"raw stage-d result\n"


def test_postcheck_reads_current_error_sidecar(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    (out / "current.agent1.error.jsonl").write_text(
        json.dumps({"ev": "identity_error", "agent": "a1", "error": "boom"}) + "\n")
    report = R._postcheck(_result(), out, "current", 2, 2, {})
    assert not report["passed"]
    assert any("identity_error" in p for p in report["problems"])


@pytest.mark.parametrize("contents", ["{bad\n", "[]\n", "{}\n"])
def test_postcheck_rejects_malformed_current_log(tmp_path, contents):
    out = tmp_path / "out"
    out.mkdir()
    _write_start(out, "current", 0)
    (out / "current.agent1.jsonl").write_text(contents)
    report = R._postcheck(_result(), out, "current", 2, 2, {})
    assert not report["passed"]
    assert any("current.agent1.jsonl:1" in p for p in report["problems"])


def test_postcheck_rejects_missing_current_log(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    _write_start(out, "current", 0)
    report = R._postcheck(_result(), out, "current", 2, 2, {})
    assert not report["passed"]
    assert any("current.agent1.jsonl" in p and "unreadable" in p for p in report["problems"])


@pytest.mark.parametrize("field,value,message", [
    ("end_reason", "wall_cap", "end_reason"),
    ("empty_acks", 1, "empty_acks"),
    ("children_left_running", 1, "child processes"),
    ("children_needing_sigkill", 1, "SIGKILL"),
])
def test_postcheck_enforces_result_invariants(tmp_path, field, value, message):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    result = _result()
    result[field] = value
    report = R._postcheck(result, out, "current", 2, 2, {})
    assert not report["passed"]
    assert any(message in p for p in report["problems"])


@pytest.mark.parametrize("units,metric,message", [
    ({"open": 1}, "duplicate_acks", "open units"),
    ({"open": 0}, "duplicate_acks", "duplicate_acks"),
    ({"open": 0}, "lost_tasks", "lost_tasks"),
    ({"open": 0}, "isolation_violations", "isolation_violations"),
])
def test_postcheck_enforces_units_and_metrics(tmp_path, units, metric, message):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    result = _result()
    result["units"] = units
    result["metrics"][metric] = 1
    report = R._postcheck(result, out, "current", 2, 2, {})
    assert not report["passed"]
    assert any(message in p for p in report["problems"])


@pytest.mark.parametrize("rc,terminated,passed", [
    (0, False, True), (-signal.SIGTERM, True, True), (-signal.SIGTERM, False, False),
    (1, False, False), (-signal.SIGKILL, True, False), (None, False, False),
])
def test_postcheck_classifies_shard_returncodes(tmp_path, rc, terminated, passed):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    leader = _shard(rc)
    leader.terminate_called = terminated
    report = R._postcheck(_result(), out, "current", 2, 2, {0: leader})
    assert report["passed"] is passed, report


def test_postcheck_requires_model_call_for_implementation_verdict(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    (out / "current.agent0.jsonl").write_text(
        (out / "current.agent0.jsonl").read_text() +
        json.dumps({"ev": "verdict", "agent": "a0", "task": "x", "kind": "impl", "t": 2.0}) + "\n")
    report = R._postcheck(_result(), out, "current", 2, 2, {})
    assert not report["passed"]
    assert any("impl verdict by a0 without its model call" in p for p in report["problems"])


def test_model_call_from_another_agent_does_not_satisfy_verdict(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    with (out / "current.agent0.jsonl").open("a") as f:
        f.write(json.dumps({"ev": "call", "agent": "a1", "task": "x", "t0": 1.0, "t1": 1.1}) + "\n")
        f.write(json.dumps({"ev": "verdict", "agent": "a0", "task": "x", "kind": "impl", "t": 2.0}) + "\n")
    report = R._postcheck(_result(), out, "current", 2, 2, {})
    assert not report["passed"]
    assert any("impl verdict by a0 without its model call" in p for p in report["problems"])


def test_install_preserves_explicit_empty_child_environment(tmp_path, monkeypatch):
    captured = {}

    class _Process:
        pid = 123

    def fake_popen(cmd, *args, **kwargs):
        captured.update(kwargs)
        return _Process()

    monkeypatch.setattr(run_d.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("SECRET_TEST_VALUE", "must-not-leak")
    leaders, previous = R.install(1, 1, tmp_path, "current")
    try:
        cmd = ["python", "-m", "research.v1_scale.stage_d.agent_d", str(tmp_path / "agent0.cfg.json")]
        leaders[0] if False else None
        # Invoke the installed wrapper through the same module attribute Stage D uses.
        run_d.subprocess.Popen(cmd, env={})
    finally:
        run_d.subprocess.Popen = previous
    assert "SECRET_TEST_VALUE" not in captured["env"]
    assert captured["env"]["MANSIO_REAL_AGENTS_ERROR_PREFIX"] == "current"


def test_member_returncode_delegates_to_leader():
    leader = _Leader(7)
    assert R._Member(R._Shard(leader)).returncode == 7
    leader.returncode = 9
    assert R._Member(R._Shard(leader)).returncode == 9


def test_unreadable_config_leaves_output_sidecar(tmp_path, monkeypatch):
    monkeypatch.setenv("MANSIO_REAL_AGENTS_ERROR_DIR", str(tmp_path))
    monkeypatch.setenv("MANSIO_REAL_AGENTS_ERROR_PREFIX", "current")
    missing = tmp_path / "agent3.cfg.json"
    assert shard.run([str(missing)], wait_s=0) == 1
    rows = [json.loads(line) for line in (tmp_path / "current.agent3.error.jsonl").read_text().splitlines()]
    assert rows[0]["ev"] == "identity_error"
    assert rows[0]["config"] == str(missing)


@pytest.mark.parametrize("config", ["null", "[]", '{"agent":"a3"}', '{"agent":"a3","log":4}'])
def test_parseable_bad_config_still_leaves_output_sidecar(tmp_path, monkeypatch, config):
    monkeypatch.setenv("MANSIO_REAL_AGENTS_ERROR_DIR", str(tmp_path))
    monkeypatch.setenv("MANSIO_REAL_AGENTS_ERROR_PREFIX", "current")
    path = tmp_path / "agent3.cfg.json"
    path.write_text(config)
    monkeypatch.setattr(shard.agent_d, "main", lambda p: (_ for _ in ()).throw(RuntimeError("boom")))
    assert shard.run([str(path)], wait_s=0) == 1
    rows = [json.loads(line) for line in (tmp_path / "current.agent3.error.jsonl").read_text().splitlines()]
    assert rows[0]["ev"] == "identity_error"
    assert rows[0]["config"] == str(path)


def test_unpriced_dry_run_has_scientific_metadata_and_no_price_path(tmp_path, monkeypatch):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    args = _args(tmp_path, "--models", "mansio/nemochonk-flash", "--max-calls", "100",
                 "--ledger", str(tmp_path / "out" / "ledger.jsonl"))
    args = [x for i, x in enumerate(args) if x != "--price-file" and (i == 0 or args[i - 1] != "--price-file")]
    R.main(args)
    raw = json.loads((tmp_path / "out" / "intra-k2.json").read_text())
    report = json.loads((tmp_path / "out" / "intra-k2.real_agents.postcheck.json").read_text())
    assert raw["usd_basis"] == "unpriced_scientific" and raw["ledger"]["unpriced"] is True
    assert raw["ledger"]["usd_budget_enforced"] is False
    assert "price_file_sha256" not in raw and "price_file" not in raw
    assert report["passed"] and report["call_cap"] == 100
    assert report["token_caps"] == [raw["ledger"]["token_caps"][0], raw["ledger"]["token_caps"][1]]
    assert (tmp_path / "out" / "intra-k2.call_budget.json").exists()
    rows = [json.loads(line) for line in (tmp_path / "out" / "ledger.jsonl").read_text().splitlines()]
    assert rows and all(row["unpriced"] is True for row in rows)
    settles = [row for row in rows if row["k"] == "settle"]
    assert len(settles) == raw["metrics"]["calls"]
    assert all(isinstance(row["lat_ms"], (int, float)) and row["lat_ms"] >= 0 for row in settles)


@pytest.mark.parametrize("extra,message", [
    (["--price-file", "missing.json"], "native unpriced"),
    (["--estimated-rates"], "native unpriced"),
    (["--models", "mansio/ergo"], "pinned"),
    (["--limit", "3"], "limit 1 or 2"),
    (["--max-calls", "0"], "max-calls"),
    (["--max-calls", "10", "--backoff-s", "0"], "backoff"),
])
def test_live_unpriced_arguments_fail_before_run(tmp_path, monkeypatch, capsys, extra, message):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("live run must not start"))
    args = ["--out", str(tmp_path / "live-out"), "--scratch", str(tmp_path),
            "--agents", "2", "--limit", "2", "--wall-cap", "10", "--models", "mansio/nemochonk-flash",
            "--max-calls", "10", "--cap", "0", "--ledger", str(tmp_path / "live-ledger.jsonl"),
            "--backoff-s", "0.1", *extra]
    if extra == ["--max-calls", "0"]:
        with pytest.raises(SystemExit):
            R.main(args)
        assert "must be >= 1" in capsys.readouterr().err
    else:
        with pytest.raises(SystemExit, match=message):
            R.main(args)


def test_unpriced_postcheck_rejects_missing_or_incomplete_ledger(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for i in range(2):
        _write_start(out, "current", i)
    with (out / "current.agent0.jsonl").open("a") as f:
        f.write(json.dumps({"ev": "call", "agent": "a0", "task": "x", "model": "mansio/nemochonk-flash",
                            "status": 200, "n_in": 10, "n_out": 5, "t0": 1.0, "t1": 1.1, "t": 1.1}) + "\n")
    result = _result()
    result.update({"dry": False, "usd_basis": "unpriced_scientific",
                   "ledger": {"unpriced": True, "usd_budget_enforced": False, "usd_basis": "unpriced_scientific",
                              "token_caps": [100, 100],
                              "by_model": {"mansio/nemochonk-flash": {"calls": 0, "in": 0, "out": 0, "non200": 0}}}})
    result["metrics"].update({"calls": 1, "tokens": 15})
    (out / "current.call_budget.json").write_text(json.dumps({"calls": 1, "cap": 10}))
    report = R._postcheck(result, out, "current", 2, 2, {}, unpriced=True,
                          token_caps=(100, 100), call_cap=10)
    assert not report["passed"]
    assert any("ledger call count" in p for p in report["problems"])



def test_live_unpriced_requires_call_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("live run must not start"))
    with pytest.raises(SystemExit, match="max-calls"):
        R.main(["--out", str(tmp_path / "live-out"), "--scratch", str(tmp_path), "--agents", "2",
                "--limit", "2", "--wall-cap", "10", "--models", "mansio/nemochonk-flash",
                "--cap", "0", "--ledger", str(tmp_path / "live-ledger.jsonl"), "--backoff-s", "0.1"])



def test_live_unpriced_requires_persistent_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("live run must not start"))
    with pytest.raises(SystemExit, match="--ledger"):
        R.main(["--out", str(tmp_path / "live-out"), "--scratch", str(tmp_path), "--agents", "2",
                "--limit", "2", "--wall-cap", "10", "--models", "mansio/nemochonk-flash",
                "--max-calls", "10", "--cap", "0", "--backoff-s", "0.1"])



def test_live_unpriced_requires_zero_usd_cap_and_fresh_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(run_d, "run", lambda a: pytest.fail("live run must not start"))
    base = ["--out", str(tmp_path / "live-out"), "--scratch", str(tmp_path), "--agents", "2",
            "--limit", "2", "--wall-cap", "10", "--models", "mansio/nemochonk-flash",
            "--max-calls", "10", "--backoff-s", "0.1"]
    with pytest.raises(SystemExit, match="--cap 0"):
        R.main(base)
    ledger = tmp_path / "existing.jsonl"
    ledger.write_text("old evidence\n")
    with pytest.raises(SystemExit, match="fresh --ledger"):
        R.main([*base, "--cap", "0", "--ledger", str(ledger)])
