import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy.protocol import isolation_report as R
from research.v1_scale.snugpy.protocol import isolation_sampler as S

PROTOCOL = Path(S.__file__).parent
BASE_MONO = 1_000_000_000


def proc(role, affinity, cpu, pid=100):
    return {"pid": pid, "ppid": 1, "role": role, "affinity": affinity, "cpu": cpu}


def sample(processes, ts="2026-12-25T00:00:00.000000Z", a7_locks=None, a7_processes=None, errors=None):
    return {"type": "sample", "ts": ts, "load": [0.1, 0.2, 0.3], "processes": processes,
            "a7_locks": a7_locks or [], "a7_processes": a7_processes or [], "errors": errors or []}


def records(samples, run_id="p1b-test"):
    data = [{"type": "start", "run_id": run_id, "sid": 42, "sampler_sid": 999, "host": "lambda10",
             "started": "2026-12-25T00:00:00Z", "interval_s": 30,
             "build_cores": "36-47", "timing_cores": "12-15"},
            *samples,
            {"type": "end", "ended": "2026-12-25T00:01:00Z", "launcher_state": "exited"}]
    for sequence, record in enumerate(data):
        record["sequence"] = sequence
        record["monotonic_ns"] = BASE_MONO + sequence * 1_000_000_000
    return data


def valid_records():
    return records([sample([proc("controller", "36-47", 36), proc("build", "36-47", 37)]),
                    sample([proc("timing", "12-15", 12)], ts="2026-12-25T00:00:30.000000Z")])


def attestation(state="idle"):
    return {"run_id": "p1b-test", "host": "lambda10", "started": "2026-12-24T23:59:00Z",
            "ended": "2026-12-25T00:02:00Z", "state": state, "source": "coordinator-record"}


def analyze(data, run_id="p1b-test", sid=42, a7="default", host="lambda10"):
    return S.analyze_records(data, expected_host=host, expected_run_id=run_id, expected_sid=sid,
                             a7_attestation=attestation() if a7 == "default" else a7)


def write_valid_evidence(tmp_path):
    log = tmp_path / "samples.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in valid_records()))
    attest = tmp_path / "a7.json"
    attest.write_text(json.dumps(attestation()))
    evidence = tmp_path / "evidence.json"
    rc = S.analyzer_main(["--run-id", "p1b-test", "--sid", "42", "--sampler-log", str(log),
                          "--a7-attestation", str(attest), "--output", str(evidence)])
    assert rc == 0
    return log, attest, evidence


def test_valid_direct_observations_and_attestation_pass_content_gate(tmp_path):
    result = analyze(valid_records())
    assert result["valid"] is True and result["evidence_complete"] is True
    assert result["sampler_instants_with_build_workers"] == 1
    assert result["sampler_instants_with_timing_workers"] == 1
    path = tmp_path / "isolation.json"
    path.write_text(json.dumps(result))
    assert M.isolation_ok(path)


def test_wrong_timing_affinity_fails_even_with_complete_records(tmp_path):
    data = valid_records()
    data[2]["processes"] = [proc("timing", "36-47", 36)]
    result = analyze(data)
    assert result["valid"] is False and result["worker_affinity_violations"] == 1
    path = tmp_path / "isolation.json"
    path.write_text(json.dumps(result))
    assert not M.isolation_ok(path)


def test_build_and_timing_in_one_instant_fail_concurrency_check():
    result = analyze(records([sample([proc("build", "36-47", 36), proc("timing", "12-15", 12)])]))
    assert result["build_concurrent_with_timing"] is True and result["valid"] is False


def test_missing_direct_timing_observation_fails_closed():
    result = analyze(records([sample([proc("build", "36-47", 36)])]))
    assert result["valid"] is False and result["evidence_complete"] is False
    assert any("timing_ab" in error for error in result["forbidden_cores_touched"])


def test_missing_schema_fields_cannot_be_treated_as_idle():
    for key in ("sid", "sampler_sid", "run_id", "host", "started", "interval_s", "sequence", "monotonic_ns"):
        data = valid_records()
        del data[0][key]
        assert analyze(data)["valid"] is False, key
    for key in ("a7_processes", "a7_locks", "errors", "processes", "load", "sequence", "monotonic_ns"):
        data = valid_records()
        del data[1][key]
        assert analyze(data)["valid"] is False, key


def test_end_without_confirmed_whole_session_exit_fails_closed():
    data = valid_records()
    del data[-1]["launcher_state"]
    assert analyze(data)["valid"] is False
    data = valid_records()
    data[-1]["launcher_state"] = "alive"
    assert analyze(data)["valid"] is False


def test_truncated_log_identity_mismatch_and_process_errors_fail_closed():
    assert analyze(valid_records()[:-1])["valid"] is False
    assert "run id mismatch" in analyze(valid_records(), run_id="p1b-other")["errors"]
    assert "session id mismatch" in analyze(valid_records(), sid=43)["errors"]
    assert analyze([[]])["valid"] is False
    data = valid_records()
    data[1]["errors"] = ["unreadable process pid=100"]
    assert analyze(data)["valid"] is False


def test_unknown_process_role_fails_closed():
    data = valid_records()
    data[1]["processes"].append(proc("unknown", "12-15", 12, pid=101))
    result = analyze(data)
    assert result["valid"] is False
    assert any("unclassified" in error for error in result["errors"])


def test_a7_activity_affinity_and_attestation_are_enforced():
    data = valid_records()
    data[1]["a7_locks"] = ["/var/tmp/pding/a7/a7.lock"]
    idle = analyze(data)
    assert idle["a7_block_state"] == "unconfirmed" and idle["valid"] is False
    running = analyze(data, a7=attestation("running_cores_0-11_only"))
    assert running["valid"] is True
    uncovered = attestation("running_cores_0-11_only")
    uncovered["ended"] = "2026-12-25T00:00:10Z"
    assert analyze(data, a7=uncovered)["valid"] is False
    assert analyze(valid_records(), a7=None)["valid"] is False
    wrong_core = valid_records()
    wrong_core[1]["a7_processes"] = [{"pid": 999, "ppid": 1, "affinity": "36-47", "cpu": 36}]
    result = analyze(wrong_core, a7=attestation("running_cores_0-11_only"))
    assert result["valid"] is False and result["worker_affinity_violations"] == 1
    unavailable = valid_records()
    unavailable[1]["a7_locks"] = ["unavailable"]
    assert analyze(unavailable, a7=attestation("running_cores_0-11_only"))["valid"] is False


def _fake_proc(root, pid, sid, cpu, affinity, cmdline, ppid=0, state="S"):
    directory = root / str(pid)
    directory.mkdir()
    fields = [state, str(ppid), "0", str(sid)] + ["0"] * 32 + [str(cpu)]
    (directory / "stat").write_text(f"{pid} (worker) " + " ".join(fields))
    (directory / "status").write_text(f"Name:\tworker\nCpus_allowed_list:\t{affinity}\n")
    (directory / "cmdline").write_bytes(cmdline.encode().replace(b" ", b"\0"))


def test_proc_sampling_scopes_sid_and_inherits_real_wrapper_depth(tmp_path):
    _fake_proc(tmp_path, 42, 42, 0, "0-47", "bash p1_launch.sh")
    _fake_proc(tmp_path, 100, 42, 36, "36-47", "python -m research.v1_scale.snugpy.run_p1", ppid=42)
    parent = 100
    for pid, command in enumerate(("taskset -c 36-47", "nice -n 19", "ionice -c3", "timeout 30"), 110):
        _fake_proc(tmp_path, pid, 42, 36, "36-47", command, ppid=parent)
        parent = pid
    _fake_proc(tmp_path, 114, 42, 36, "36-47", "python -m snugpy_build.cli build", ppid=parent)
    _fake_proc(tmp_path, 120, 42, 36, "36-47", "git status", ppid=42)
    _fake_proc(tmp_path, 121, 42, 12, "12-15", "python -c isolation_sampler p1_launch.sh", ppid=42)
    _fake_proc(tmp_path, 102, 43, 36, "36-47", "python -m snugpy_build.cli build")
    _fake_proc(tmp_path, 104, 99, 0, "0-11", "bash /var/tmp/pding/a7/slot.sh")
    scoped, a7, errors = S.sample_processes(tmp_path, sid=42, own_pid=999)
    assert not errors
    by_pid = {p["pid"]: p["role"] for p in scoped}
    assert 42 not in by_pid and 102 not in by_pid
    assert all(by_pid[pid] == "build" for pid in range(110, 115))
    assert by_pid[120] == "controller_child"
    assert by_pid[121] == "controller_child"  # sampler/launcher substrings cannot hide it
    _fake_proc(tmp_path, 122, 42, 12, "12-15", "python -c work -m research.v1_scale.snugpy.timing_ab", ppid=42)
    scoped, _, _ = S.sample_processes(tmp_path, sid=42, own_pid=999)
    assert {p["pid"]: p["role"] for p in scoped}[122] == "controller_child"
    assert [p["pid"] for p in a7] == [104]
    data = records([sample(scoped), sample([proc("timing", "12-15", 12)], ts="2026-12-25T00:00:30.000000Z")])
    result = analyze(data)
    assert result["valid"] is False and result["worker_affinity_violations"] == 2


def test_proc_scan_ignores_unrelated_exit_but_records_target_read_error(tmp_path):
    _fake_proc(tmp_path, 100, 42, 36, "36-47", "python -m snugpy_build.cli build")
    _fake_proc(tmp_path, 101, 99, 36, "36-47", "unrelated")
    (tmp_path / "100" / "status").unlink()
    (tmp_path / "101" / "status").unlink()
    scoped, a7, errors = S.sample_processes(tmp_path, sid=42, own_pid=999)
    assert scoped == [] and a7 == []
    assert errors == ["unreadable target process pid=100"]


def test_launcher_exit_waits_for_all_live_session_members(tmp_path):
    _fake_proc(tmp_path, 100, 42, 36, "36-47", "python -m snugpy_build.cli build")
    assert S.launcher_state(tmp_path, 42) == "alive"
    _fake_proc(tmp_path, 101, 42, 36, "36-47", "zombie", state="Z")
    (tmp_path / "100" / "stat").unlink()
    assert S.launcher_state(tmp_path, 42) == "exited"


def test_sampler_writes_start_samples_end_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "a7_locks", lambda: [])
    (tmp_path / "loadavg").write_text("0.1 0.2 0.3 1/1 1\n")
    output = tmp_path / "samples.jsonl"
    sid = os.getsid(0) + 1000
    argv = ["--run-id", "p1b-test", "--sid", str(sid), "--output", str(output),
            "--window-s", "0.01", "--interval-s", "0.001", "--proc-root", str(tmp_path)]
    assert S.sampler_main(argv) == 0
    data = [json.loads(line) for line in output.read_text().splitlines()]
    assert data[0]["type"] == "start" and data[-1]["type"] == "end"
    assert data[-1]["launcher_state"] == "exited"
    assert any(record["type"] == "sample" for record in data)
    assert not S.schema_errors(data)
    with pytest.raises(FileExistsError):
        S.sampler_main(argv)


def test_sampler_expiry_and_proc_read_errors_invalidate_log(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "a7_locks", lambda: [])
    (tmp_path / "loadavg").write_text("0.1 0.2 0.3 1/1 1\n")
    sid = os.getsid(0) + 1000
    _fake_proc(tmp_path, sid, sid, 36, "36-47", "bash p1_launch.sh")
    output = tmp_path / "expired.jsonl"
    rc = S.sampler_main(["--run-id", "p1b-test", "--sid", str(sid), "--output", str(output),
                         "--window-s", "0.001", "--interval-s", "0.001", "--proc-root", str(tmp_path)])
    assert rc == 4
    data = [json.loads(line) for line in output.read_text().splitlines()]
    assert any(record["type"] == "error" for record in data)
    result = S.analyze_records(data, expected_run_id="p1b-test", expected_sid=sid,
                               a7_attestation={**attestation(), "sid": sid})
    assert result["valid"] is False
    (tmp_path / str(sid) / "stat").write_text("malformed")
    assert S.launcher_state(tmp_path, sid) == "unknown"


def test_deleted_equal_reordered_and_gapped_samples_fail_closed():
    data = records([sample([proc("build", "36-47", 36)]),
                    sample([proc("build", "0-11", 0, pid=101)], ts="2026-12-25T00:00:15.000000Z"),
                    sample([proc("timing", "12-15", 12)], ts="2026-12-25T00:00:30.000000Z")])
    deleted = [data[0], data[1], data[3], data[4]]
    deleted_result = analyze(deleted)
    assert deleted_result["valid"] is False
    assert any("sequence" in error for error in deleted_result["errors"])
    equal = valid_records()
    equal[2]["ts"] = equal[1]["ts"]
    assert analyze(equal)["valid"] is False
    reverse = valid_records()
    reverse[1]["ts"], reverse[2]["ts"] = reverse[2]["ts"], reverse[1]["ts"]
    assert analyze(reverse)["valid"] is False
    gap = valid_records()
    gap[2]["monotonic_ns"] += 100_000_000_000
    assert analyze(gap)["valid"] is False


def test_identity_cannot_be_disabled_through_api_or_cli(tmp_path):
    assert analyze(valid_records(), run_id="")["valid"] is False
    assert analyze(valid_records(), sid=0)["valid"] is False
    log, attest, evidence = write_valid_evidence(tmp_path)
    with pytest.raises(SystemExit):
        S.analyzer_main(["--run-id", "", "--sid", "0", "--sampler-log", str(log),
                         "--a7-attestation", str(attest), "--output", str(tmp_path / "other.json")])


def test_analyzer_malformed_nested_log_writes_invalid_evidence_and_refuses_overwrite(tmp_path):
    for malformed in (None, 4, {"pid": 1, "ppid": 1, "cpu": 1, "affinity": 4, "role": "build"}):
        data = valid_records()
        data[1]["processes"] = [malformed]
        assert analyze(data)["valid"] is False
    log = tmp_path / "bad.jsonl"
    log.write_text("not json\n")
    attest = tmp_path / "a7.json"
    attest.write_text(json.dumps(attestation()))
    output = tmp_path / "evidence.json"
    argv = ["--run-id", "p1b-test", "--sid", "42", "--sampler-log", str(log),
            "--a7-attestation", str(attest), "--output", str(output)]
    assert S.analyzer_main(argv) == 3
    result = json.loads(output.read_text())
    assert result["valid"] is False and not M.isolation_ok(output)
    assert result["analyzer_sha256"]
    with pytest.raises(FileExistsError):
        S.analyzer_main(argv)


def test_report_wrapper_recomputes_hashes_identity_and_exact_evidence(tmp_path, monkeypatch):
    log, attest, evidence = write_valid_evidence(tmp_path)
    checked = R.validate_evidence(evidence, log, attest, "p1b-test", 42)
    assert checked["valid"] is True
    original = json.loads(evidence.read_text())
    for mutate in ("handwritten", "tampered", "wrong-run", "wrong-sid"):
        candidate = copy.deepcopy(original)
        if mutate == "handwritten":
            candidate = {key: original[key] for key in M.ISOLATION_KEYS}
        elif mutate == "tampered":
            candidate["sampler_samples"] += 1
        path = tmp_path / f"{mutate}.json"
        path.write_text(json.dumps(candidate))
        with pytest.raises(ValueError):
            R.validate_evidence(path, log, attest,
                                "p1b-other" if mutate == "wrong-run" else "p1b-test",
                                43 if mutate == "wrong-sid" else 42)
    runs = tmp_path / "p1b-test"
    runs.mkdir()
    monkeypatch.setattr(R.p1_report, "report", lambda *args: {"gates": {"pass": False}})
    result = R.report_with_isolation(runs, tmp_path / "heldout", evidence, log, attest, "p1b-test", 42)
    assert result["isolation_revalidation"]["valid"] is True
    assert result["isolation_revalidation"]["sampler_log_sha256"] == checked["sampler_log_sha256"]
    with pytest.raises(ValueError, match="runs directory"):
        R.report_with_isolation(tmp_path, tmp_path / "heldout", evidence, log, attest, "p1b-test", 42)


def test_real_proc_parser_matches_os_session_and_parent_ids():
    pid = os.getpid()
    parsed = S._process(pid, Path(f"/proc/{pid}"))
    assert parsed is not None
    assert parsed["sid"] == os.getsid(pid)
    assert parsed["ppid"] == os.getppid()
    assert S.launcher_state(Path("/proc"), os.getsid(pid)) == "alive"


def test_shell_wrapper_syntax_and_required_scope():
    script = PROTOCOL / "isolation_sampler.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert result.returncode != 0 and "P1_RUNID" in result.stderr
