"""Fixes for the FAIL review of 3b1ab60 (P1 runner): key never in outputs, pinned runtime per agent, pinned gate table, G5/G6/G9
content, baseline step, timeout retry, T0 nits, launcher hardening, flaky-test margin. Offline only (fake transport)."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy import p1_report, run_p1
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy.hypothesis import Hypothesis, _patch_check, t0_check
from research.v1_scale.snugpy.live_agent import verify_runtime
from research.v1_scale.snugpy.oracle_backend import SimBackend
from research.v1_scale.snugpy.secretscan import scan_dir

REPO = Path(__file__).resolve().parents[3]
HELD = REPO / "research/v1_scale/results/snugpy/p0/heldout-record.txt"
SCRIPT = REPO / "research/v1_scale/snugpy/protocol/p1_launch.sh"
DOC = REPO / "docs/research/SNUGPY_P1_PROTOCOL_20261223.md"


@pytest.fixture(autouse=True)
def _smoke(monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    monkeypatch.delenv("ROSETTA_API_KEY", raising=False)


def cell(tmp_path, *extra, arm="A3", agents=2, dry=None, label="c", wall="5"):
    argv = ["--arm", arm, "--agents", str(agents), "--difficulty", "D2", "--out", str(tmp_path), "--dry", "--label", label,
            "--wall-s", wall, "--drain-s", "40", "--max-explore", "6", "--oracle-workers", "2", "--fail-backoff-s", "0.05",
            "--dry-config", json.dumps(dry or {"latency": 0.01}), *extra]
    rc = run_p1.main(argv)
    d = tmp_path / label
    ev = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
    return rc, d, ev


# -- P1-1 the key never reaches an output -------------------------------------------------------------------------------------
def test_crlf_key_in_transport_error_never_appears_in_any_output(tmp_path, monkeypatch):
    fake = "FAKEKEY-abc123XYZ-notarealkey"
    monkeypatch.setenv("ROSETTA_API_KEY", fake + "\r")        # a CRLF env file would leave the CR on the value
    monkeypatch.setenv("TEST_KEY_ECHO", fake + "\r")
    rc, d, ev = cell(tmp_path, arm="A2", agents=1, dry={"latency": 0.01, "raise_with_env": "TEST_KEY_ECHO", "raise_first": 1})
    errs = [e for e in ev if e["ev"] == "call_error"]
    assert errs and any("ValueError" in e["err"] for e in errs) and all(fake not in e["err"] for e in errs)
    assert scan_dir(d, [fake]) == [], scan_dir(d, [fake])
    ck = json.loads((d / "cell_checks.json").read_text())
    assert ck["key_leak_files"] == [] and rc == 0 and not (d / "SECRET_LEAK.txt").exists()
    # review 03298f02: a failed transport call is still logged (status null), so G7 accounting stays comparable
    assert ck["accounting_ok"] is True
    assert any(e["ev"] == "model_call" and e.get("status") is None and e.get("error") == "ValueError" for e in ev)


def test_secretscan_finds_a_planted_key_by_name_only(tmp_path, monkeypatch):
    (tmp_path / "a.out").write_text("clean")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.jsonl").write_text('{"e": "token LEAKEDKEY-123456 here"}')
    assert scan_dir(tmp_path, ["LEAKEDKEY-123456"]) == ["sub/x.jsonl"]
    monkeypatch.setenv("ROSETTA_API_KEY", "LEAKEDKEY-123456\r\n")
    assert scan_dir(tmp_path) == ["sub/x.jsonl"]            # CR/LF-stripped forms are searched too


def test_run_p1_flags_and_fails_a_cell_whose_output_holds_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("ROSETTA_API_KEY", "PLANTEDKEY-99887766")
    real = RS.run

    def leaky(cfg, backend=None):
        s = real(cfg, backend=backend)
        (Path(cfg.run_dir) / "agent.out").write_text("oops PLANTEDKEY-99887766")
        return s
    monkeypatch.setattr(run_p1, "run", leaky)
    rc, d, ev = cell(tmp_path)
    assert rc == 4 and (d / "SECRET_LEAK.txt").exists()
    assert "PLANTEDKEY" not in (d / "SECRET_LEAK.txt").read_text()
    assert json.loads((d / "cell_checks.json").read_text())["key_leak_files"] == ["agent.out"]


def test_launcher_rejects_key_with_cr_without_echo():
    s = SCRIPT.read_text()
    assert '[[ "$ROSETTA_API_KEY" =~ ^[A-Za-z0-9._-]+$ ]]' in s and "value not shown" in s
    # same check as the script, on a CR-terminated value
    ok = subprocess.run(["bash", "-c", '[[ "$K" =~ ^[A-Za-z0-9._-]+$ ]] && echo ok || echo bad'], env={"PATH": os.environ["PATH"], "K": "abc-123\r"},
                        capture_output=True, text=True).stdout.strip()
    assert ok == "bad"


# -- P1-2 pinned runtime per agent -------------------------------------------------------------------------------------------
def head_of(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def _git_status_is(monkeypatch, out: str):
    """The dev worktree is dirty while editing: pin what `git status --porcelain` says (all other subprocess calls pass through)."""
    real = subprocess.run

    def fake(cmd, *a, **k):
        if isinstance(cmd, list) and cmd[:1] == ["git"] and "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return real(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", fake)


def test_verify_runtime_rejects_a_dirty_or_untracked_pinned_tree(tmp_path, monkeypatch):
    live = {"mansio_repo": str(REPO), "mansio_head": head_of(REPO)}
    _git_status_is(monkeypatch, "?? src/mansio_v1/shadow.py\n")
    r = verify_runtime(live, tmp_path, "agx")
    assert r["ok"] is False and r["clean"] is False


def test_verify_runtime_checks_path_and_head(tmp_path, monkeypatch):
    _git_status_is(monkeypatch, "")
    h = head_of(REPO)
    live = {"mansio_repo": str(REPO), "mansio_head": h}
    assert verify_runtime(live, tmp_path, "ag0")["ok"] is True
    assert verify_runtime({**live, "mansio_head": "0" * 40}, tmp_path, "ag1")["ok"] is False
    assert verify_runtime({**live, "mansio_repo": str(tmp_path)}, tmp_path, "ag2")["ok"] is False   # imported package not under it
    assert json.loads((tmp_path / "runtime.ag0.json").read_text())["head"] == h
    assert verify_runtime({}, tmp_path, "ag3")["ok"] is True                                         # no pin (offline): path recorded only


def test_runtime_mismatch_helper(tmp_path):
    live = {"mansio_repo": "/r", "mansio_head": "h1"}
    (tmp_path / "runtime.ag0.json").write_text(json.dumps({"ok": True, "repo": "/r", "head": "h1"}))
    assert RS.runtime_mismatch(tmp_path, live) == []
    (tmp_path / "runtime.ag1.json").write_text(json.dumps({"ok": True, "repo": "/r", "head": "h2"}))
    assert RS.runtime_mismatch(tmp_path, live) == ["runtime.ag1.json"]
    assert RS.runtime_mismatch(tmp_path, {}) == []


def test_cell_halts_when_agents_run_a_different_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(run_p1, "freeze_runtime", lambda sha, repo=None: {"repo": str(REPO), "head": "f" * 40, "clean": True})
    rc, d, ev = cell(tmp_path, "--mansio-sha", "ffffff0", wall="8")
    s = json.loads((d / "summary.json").read_text())
    assert s["stop_reason"] in ("halt_runtime_mismatch", "agents_exited")
    assert any(e["ev"] == "runtime_mismatch" for e in ev)
    ck = json.loads((d / "cell_checks.json").read_text())
    assert ck["runtime_mismatch"] > 0
    assert M.evaluate_gates([dict(ck, arm="A3", agents=2)], True, True, True, 0, True)["gates"]["G4_frozen_base"] is False


def test_agents_inherit_the_launcher_pythonpath():
    src = Path(RS.__file__).read_text()
    assert 'PYTHONPATH=os.environ.get("PYTHONPATH") or' in src and "out_files.append" in src and "f.close()" in src


def test_matching_runtime_passes_in_dry_cell(tmp_path, monkeypatch):
    # agents are separate processes and require a CLEAN pinned checkout: use a fresh clone of the committed HEAD (the dev worktree
    # may be dirty while editing) and point the agents' PYTHONPATH at it
    clone = tmp_path / "pinned"
    subprocess.run(["git", "clone", "-q", "--no-local", str(REPO), str(clone)], check=True, capture_output=True)
    pin = head_of(clone)
    monkeypatch.setenv("PYTHONPATH", f"{clone}/src:{clone}")
    monkeypatch.setattr(run_p1, "freeze_runtime", lambda sha, repo=None: {"repo": str(clone), "head": pin, "clean": True})
    rc, d, ev = cell(tmp_path, "--mansio-sha", "abcdef0", wall="4")
    ck = json.loads((d / "cell_checks.json").read_text())
    starts = [e for e in ev if e["ev"] == "agent_start"]
    assert ck["runtime_mismatch"] == 0 and ck["runtime_reports"] == 2 and all(e["runtime_ok"] and e["mansio_head"] for e in starts)


# -- P1-3 pinned gate table --------------------------------------------------------------------------------------------------
def test_matrix_file_matches_the_pin_in_report_and_doc():
    live = hashlib.sha256(Path(M.__file__).read_bytes()).hexdigest()
    assert p1_report.PINNED_MATRIX_SHA256 == live, f"p1_matrix.py changed: new sha256 {live} (needs an amendment + new pin)"
    assert live in DOC.read_text()


def test_report_fails_closed_when_the_table_differs_from_the_pin(tmp_path, monkeypatch):
    rc, d, ev = cell(tmp_path, label="p1-D2-A3-n2-s11")
    monkeypatch.setattr(p1_report, "PINNED_MATRIX_SHA256", "0" * 64)
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    assert rep["matrix_pin"]["ok"] is False and rep["gates"]["pass"] is False
    assert "PIN_MISMATCH:p1_matrix.py" in rep["gates"]["failed"]
    # a manifest written under another table is also a mismatch
    monkeypatch.setattr(p1_report, "PINNED_MATRIX_SHA256", hashlib.sha256(Path(M.__file__).read_bytes()).hexdigest())
    mf = d / "MANIFEST_P1.json"
    m = json.loads(mf.read_text())
    assert p1_report.matrix_pin_status([d])["ok"] is True
    mf.write_text(json.dumps(dict(m, p1_matrix_sha256="1" * 64)))
    assert p1_report.matrix_pin_status([d])["ok"] is False


def test_thresholds_live_in_the_pinned_file():
    assert p1_report.noise_ok is M.noise_ok and p1_report.leak_terms is M.leak_terms
    assert M.NOISE_MAX_FRAC == 0.10 and M.MIN_T2_AUDITS == 5


# -- P1-4 G5 / G6 / G9 -------------------------------------------------------------------------------------------------------
GOOD_ISO = {"host": "lambda10", "started": "2026-12-24T03:00:00Z", "ended": "2026-12-24T09:00:00Z", "build_cores": "36-47",
            "timing_cores": "12-15", "forbidden_cores_touched": [], "build_concurrent_with_timing": False, "a7_block_state": "idle"}


def test_isolation_evidence_content_is_validated(tmp_path):
    f = tmp_path / "iso.json"
    assert M.isolation_ok(f) is False and M.isolation_ok(None) is False
    f.write_text("{}")
    assert M.isolation_ok(f) is False                                  # exists but empty
    f.write_text(json.dumps(GOOD_ISO))
    assert M.isolation_ok(f) is True
    for k, v in (("host", "pding-x1"), ("build_cores", "0-11"), ("forbidden_cores_touched", [3]),
                 ("build_concurrent_with_timing", True), ("a7_block_state", "unknown"), ("ended", "2026-12-24T01:00:00Z"),
                 ("started", "yesterday")):
        f.write_text(json.dumps({**GOOD_ISO, k: v}))
        assert M.isolation_ok(f) is False, k
    f.write_text(json.dumps({k: v for k, v in GOOD_ISO.items() if k != "a7_block_state"}))
    assert M.isolation_ok(f) is False
    f.write_text("not json")
    assert M.isolation_ok(f) is False


OK_CELL = {"arm": "A3", "agents": 4, "difficulty": "D1", "lost_tasks": [], "empty_acks": 0, "accounting_ok": True, "max_inflight": 2,
           "burst_halt": False, "t2_audit_rate": 0.0, "infra_leaked": 0, "active_agents": 4, "n_t2_audits": 5, "n_t2_audit_flips": 0,
           "prompt_leaks": 0, "key_leak_files": [], "runtime_mismatch": 0}


def test_g9_needs_enough_audits_and_a_low_flip_rate():
    g = lambda cs: M.evaluate_gates(cs, True, True, True, 0, True)["gates"]["G9_oracle_sound"]   # noqa: E731
    assert g([OK_CELL]) is True
    assert g([dict(OK_CELL, n_t2_audits=0)]) is False                  # zero audits = insufficient evidence, not a pass
    assert g([dict(OK_CELL, n_t2_audits=4)]) is False
    assert g([OK_CELL, dict(OK_CELL, n_t2_audits=0)]) is True          # pooled over the (arm, difficulty) family
    assert g([dict(OK_CELL, n_t2_audits=10, n_t2_audit_flips=2)]) is False
    assert g([dict(OK_CELL, infra_leaked=1)]) is False
    # a second family without evidence fails the gate
    assert g([OK_CELL, dict(OK_CELL, arm="A2", n_t2_audits=1)]) is False


def test_g5_counts_prompt_leaks_and_key_files():
    g5 = lambda c: M.evaluate_gates([c], True, True, True, 0, True)["gates"]["G5_no_heldout_leak"]   # noqa: E731
    assert g5(OK_CELL) is True and g5(dict(OK_CELL, prompt_leaks=1)) is False and g5(dict(OK_CELL, key_leak_files=["a.out"])) is False
    assert "NOT stored as text" in M.GATES["G5_no_heldout_leak"] and "sha256 + length" in M.GATES["G5_no_heldout_leak"]


def test_prompts_are_logged_as_hash_and_length_only(tmp_path):
    rc, d, ev = cell(tmp_path)
    ps = [e for e in ev if e["ev"] == "prompt"]
    assert ps and all(re.fullmatch(r"[0-9a-f]{64}", e["sha256"]) and e["n_chars"] > 0 and e["leak_hits"] == 0 for e in ps)
    assert all("text" not in e and "prompt" not in e for e in ps)
    assert json.loads((d / "cell_checks.json").read_text())["prompt_leaks"] == 0


def test_prompt_with_a_heldout_term_is_never_sent(tmp_path):
    # amendment 7: the agent recomputes leak_terms inside its own process, so the dry config carries the test term set
    # (a monkeypatch of run_p1.leak_terms cannot cross the process boundary any more)
    rc, d, ev = cell(tmp_path, agents=1, arm="A2", wall="3", dry={"latency": 0.0, "leak_terms": ["[[TASK"]})
    assert any(e["ev"] == "prompt" and e["leak_hits"] for e in ev)
    assert not [e for e in ev if e["ev"] == "model_call"]               # nothing reached the model
    assert any(e["ev"] == "call_error" and "held-out" in e["err"] for e in ev)
    assert json.loads((d / "cell_checks.json").read_text())["prompt_leaks"] > 0
    assert "[[TASK" not in (d / "events.jsonl").read_text().split('"ev": "start"')[1].split("\n")[0]   # terms are not dumped in the start event


# -- P1-5 baseline step measures and compares -------------------------------------------------------------------------------
def test_launcher_baseline_step_measures_and_pins_size_and_hash():
    s = SCRIPT.read_text()
    assert "snugpy_build.cli measure 3.14 static-lean linux-x86_64" in s
    assert "core_stripped_bytes" in s and "$P0DIR/metrics.json" in s and "baseline not reproduced" in s
    assert "interpreter.sha256" in s
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env={"PATH": os.environ["PATH"], "P1_DRY": "1", "P1_STEP": "baseline",
                                                                                   "SNUGPY_CODE": str(REPO), "SNUGPY_BASE": "/nonexistent/b/snugpy"})
    assert r.returncode == 0 and "measure 3.14 static-lean" in r.stdout and "interpreter.sha256" in r.stdout
    pin = json.loads((REPO / "research/v1_scale/results/snugpy/p0/metrics.json").read_text())["core_stripped_bytes"]
    assert pin == 3947032


# -- N1 timeout retry ---------------------------------------------------------------------------------------------------------
class TimeoutBackend(SimBackend):
    def __init__(self, repeat, **kw):
        super().__init__(**kw)
        self.repeat, self.seen = repeat, {}

    def run(self, tier, cand, ctx):
        if tier == "T1":
            n = self.seen[cand["hash"]] = self.seen.get(cand["hash"], 0) + 1
            if n == 1 or self.repeat:
                return {"tier": tier, "ok": False, "cls": "timeout:T1_build", "cost_s": 5.0, "metrics": {}, "gates": {}, "timing": {},
                        "improved": {}, "extra": {}}
        return super().run(tier, cand, ctx)


@pytest.mark.parametrize("repeat", [False, True])
def test_timeout_is_retried_once_then_shared_with_the_retry_count(tmp_path, repeat):
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=1, wall_s=2.0, max_explore=2, seed=5, drain_s=20.0), backend=TimeoutBackend(repeat, seed=5))
    ev = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
    retries = [e for e in ev if e["ev"] == "timeout_retry"]
    neg = [e for e in ev if e["ev"] == "evidence" and str(e.get("cls") or "").startswith("timeout:")]
    assert retries                                                      # never shared on the first timeout
    if repeat:
        assert neg and all(e["cls"] == "timeout:T1_build|retries=1" for e in neg)
    else:
        assert not neg                                                  # the retry succeeded: no negative evidence at all


# -- T0 nits ------------------------------------------------------------------------------------------------------------------
GOOD = "--- a/Python/x.c\n+++ b/Python/x.c\n@@ -1 +1 @@\n-a\n+b\n"


def test_t0_index_lines_mode_symlink_and_ldflags():
    assert _patch_check(GOOD) is None
    for bad in ("Index: ../../etc/x\n" + GOOD, "Index: /etc/x\n" + GOOD, "diff --git a/Python/x b/Python/x\nindex abc..def 120000\n" + GOOD):
        assert _patch_check(bad), bad
    assert _patch_check("Index: Python/x.c\n" + GOOD) is None
    for flag in ("-Wl,--output=x", "-Wl,--dependency-file=x", "-Wl,-o,x", "-Wl,--print-map"):
        ok, why = t0_check(Hypothesis("F1", "d", {"ldflags_add": [flag]}))
        assert not ok and why == "t0:ldflag_not_whitelisted", flag
    assert t0_check(Hypothesis("F1", "d", {"ldflags_add": ["-Wl,--gc-sections"]}))[0]


# -- N3 / N5 launcher and smoke bypass ---------------------------------------------------------------------------------------
def test_launcher_hardening_strings():
    s = SCRIPT.read_text()
    assert "ROOT=/var/tmp/pding/snugpy-flagship" in s
    assert "${P1_ROOT" not in s                                           # no environment override of the pinned root
    assert "setsid -w" in s and 'ps -o sid= -p $$' in s and "session leader" in s
    assert "fail closed" in s and "SECRET_LEAK.txt" in s


def test_smoke_bypass_refused_on_lambda10(tmp_path, monkeypatch):
    import socket
    from research.v1_scale.snugpy import live_agent
    monkeypatch.setattr(socket, "gethostname", lambda: "lambda10.cels.anl.gov")
    cfgf = tmp_path / "a.json"
    cfgf.write_text(json.dumps({"cfg": {"run_dir": str(tmp_path)}, "agent": "ag0", "proj": "P0", "run_dir": str(tmp_path), "db": "x",
                                "deadline": 0, "live": {"models": ["mansio/nemochonk-flash"], "dry": {}}, "model": "mansio/nemochonk-flash"}))
    with pytest.raises(SystemExit, match="refused on lambda10"):
        live_agent.main(str(cfgf))


# --- round 3: zombie tickets (the kill-arm hang) -------------------------------------------------------------------
def test_zombie_holder_ticket_is_reaped(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    from research.v1_scale.stage_d.fileslots import FileSlots, pid_alive
    fs = FileSlots(tmp_path, 1)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (fs.tickets / "000000000000").write_text(str(child.pid))
    os.kill(child.pid, signal.SIGKILL)
    for _ in range(200):  # wait until the kernel made it a zombie, WITHOUT wait()
        if not pid_alive(child.pid):
            break
        import time
        time.sleep(0.01)
    os.kill(child.pid, 0)  # still answers: this is what hid the dead holder
    assert not pid_alive(child.pid)
    fs._reap_dead()
    assert not (fs.tickets / "000000000000").exists()
    child.wait()
    assert not pid_alive(child.pid)


# -- round 3 F1: the T2 audit and the timeout retry live in separate job-key namespaces -----------------------------------------
def test_job_keys_audit_retry_and_infra_retry_are_distinct():
    from research.v1_scale.snugpy.live_backend import job_key
    ks = {job_key("T2", "abc"), job_key("T2", "abc", rerun=1), job_key("T2", "abc", rerun=1, audit=1),
          job_key("T2", "abc", rerun=2), job_key("T2", "abc", rerun=2, audit=1)}
    assert len(ks) == 5


class T2TimeoutBackend(SimBackend):
    """T2 times out in every normal run (and in the retry); the audit rerun (ctx.audit) is the only successful T2 run."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.t2_calls = []

    def run(self, tier, cand, ctx):
        if tier == "T2":
            self.t2_calls.append((cand["hash"], int(ctx.get("rerun", 0)), int(ctx.get("audit", 0)), int(ctx.get("timeouts", 0))))
            if not ctx.get("audit"):
                return {"tier": tier, "ok": False, "cls": "timeout:T2_regrtest", "cost_s": 5.0, "metrics": {}, "gates": {},
                        "timing": {}, "improved": {}, "extra": {}}
        return super().run(tier, cand, ctx)


def test_retry_followed_by_audit_actually_runs_the_audit(tmp_path):
    d = tmp_path / "r"
    be = T2TimeoutBackend(seed=7)
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=1, wall_s=2.0, max_explore=2, seed=7, drain_s=20.0, audit_frac=1.0), backend=be)
    ev = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
    aud = [e for e in ev if e["ev"] == "audit" and e.get("tier") == "T2"]
    assert aud and all(e["rerun_ok"] is True for e in aud)               # the audit ran (and passed): not a replayed timeout
    by_hash = {}
    for h, rerun, audit, timeouts in be.t2_calls:
        by_hash.setdefault(h, []).append((rerun, audit, timeouts))
    for h, calls in by_hash.items():
        assert (0, 0, 0) in calls and (1, 0, 1) in calls and (1, 1, 0) in calls, calls   # original, timeout retry, audit
    neg = [e for e in ev if e["ev"] == "evidence" and str(e.get("cls") or "").startswith("timeout:")]
    assert neg and all(e["cls"] == "timeout:T2_regrtest|retries=1" for e in neg)


# -- round 3: G9 handling of A1, adapter pin, held-out record, leak scan, a1_vs_n, launcher ------------------------------------
def test_g9_a1_family_may_be_insufficient_others_may_not():
    ev = lambda cs: M.evaluate_gates(cs, True, True, True, 0, True)   # noqa: E731
    a1 = dict(OK_CELL, arm="A1", agents=1, n_t2_audits=1)
    r = ev([OK_CELL, a1])
    assert r["gates"]["G9_oracle_sound"] is True and r["g9_insufficient_families"] == ["A1-D1"]   # reported, not blocking
    assert ev([a1])["gates"]["G9_oracle_sound"] is False                                           # nothing evaluable
    assert ev([OK_CELL, dict(a1, arm="A2")])["gates"]["G9_oracle_sound"] is False                  # only A1 is exempt
    assert ev([OK_CELL, dict(a1, infra_leaked=1)])["gates"]["G9_oracle_sound"] is False            # a leak fails whatever the count
    assert ev([OK_CELL])["g9_insufficient_families"] == []


def test_report_requires_heldout_record_and_one_unchanged_adapter(tmp_path):
    rc, d, ev = cell(tmp_path, label="p1-D2-A3-n2-s11")
    with pytest.raises(SystemExit):
        p1_report.report(tmp_path)                                    # no --heldout-record: refuse, do not evaluate G5
    with pytest.raises(SystemExit):
        p1_report.report(tmp_path, heldout_record=str(tmp_path / "nope.txt"))
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    assert rep["adapter_pin"]["ok"] is True
    mf = d / "MANIFEST_P1.json"
    m = json.loads(mf.read_text())
    m["adapter_sources"]["run_snugpy.py"] = "0" * 64                  # a cell produced by different code
    mf.write_text(json.dumps(m))
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    assert rep["adapter_pin"]["ok"] is False and rep["gates"]["pass"] is False
    assert "PIN_MISMATCH:adapter_sources" in rep["gates"]["failed"]


def test_leak_scan_covers_every_file_but_raw_oracle_logs(tmp_path):
    d = tmp_path / "c"
    (d / "oracle-out" / "j1").mkdir(parents=True)
    (d / "notes").mkdir()
    terms = ["heldout/kernels.py"]
    (d / "oracle-out" / "j1" / "t4.log").write_text("ran heldout/kernels.py\n")      # the oracle names its own harness
    assert p1_report.leak_scan([d], terms) == 0
    (d / "notes" / "x.md").write_text("see heldout/kernels.py")                      # any other file counts
    assert p1_report.leak_scan([d], terms) == 1
    (d / "oracle-out" / "j1" / "result.json").write_bytes(b"\x00heldout/kernels.py")  # typed results given to agents count too
    assert p1_report.leak_scan([d], terms) == 2


def test_a1_vs_n_direct_and_same_oracle_seconds_definition(tmp_path):
    from research.v1_scale.snugpy.analyze_snugpy import analyze, explore_oracle_s, load
    cell(tmp_path, arm="A1", agents=1, label="p1-D2-A1-n1-s11")
    cell(tmp_path, arm="A3", agents=2, label="p1-D2-A3-n2-s11")
    cells = sorted(d for d in tmp_path.iterdir() if (d / "cell_checks.json").exists())
    rows = {}
    for d in cells:
        man = json.loads((d / "MANIFEST_P1.json").read_text())
        a = analyze(d)
        rows[d.name] = {"difficulty": man["difficulty"], "arm": man["arm"], "agents": man["agents"], "seed": man["seed"],
                        "wall_s": a["wall_s"], "tokens": a["tokens"]}
    out = p1_report.a1_vs_n(cells, rows)["D2-s11"]
    orc = min(explore_oracle_s(load(d)) for d in cells)
    assert out["cut"]["oracle_s"] == pytest.approx(orc)                 # one definition for analyze, report and a1_vs_n
    assert out["cut"]["wall_s"] == min(r["wall_s"] for r in rows.values())
    assert set(out["cells"]) == {"p1-D2-A1-n1-s11", "p1-D2-A3-n2-s11"}
    assert all(c["a1"] is not None and "hv_at_wall" in c for c in out["cells"].values())


def _launch(env_extra):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), **env_extra}
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60)


def test_launcher_rejects_cells_outside_the_matrix_and_odd_strings():
    base = {"P1_DRY": "1", "P1_STEP": "cells", "MANSIO_SHA": "70d87804", "MANSIO_REPO": "/x", "SNUGPY_CODE": str(REPO)}
    assert _launch({**base, "P1_CELLS": "A3:4:D1"}).returncode == 0
    for bad in ("A3:5:D1", "A1:4:D0", "A3:4:D9", "A3:4:D1;touch_x", "A3:4:D1/../x", "$(id):4:D0", "A5:1:D0"):
        r = _launch({**base, "P1_CELLS": bad})
        assert r.returncode == 2 and "not in the P1 matrix" in r.stderr, (bad, r.stderr)


def test_launcher_pins_build_cores_and_live_paths():
    s = SCRIPT.read_text()
    assert "BUILD_CORES=36-47" in s and "${BUILD_CORES:-" not in s
    r = _launch({"P1_DRY": "1", "P1_STEP": "baseline", "BUILD_CORES": "0-11", "SNUGPY_BASE": "/nonexistent/b/snugpy", "SNUGPY_CODE": str(REPO)})
    assert r.returncode == 0 and "taskset -c 0-11" not in r.stdout and "taskset -c 36-47" in r.stdout     # override is ignored
    r = _launch({"P1_STEP": "baseline", "MANSIO_STAGE_D_APPROVAL": "1", "SNUGPY_CODE": "/tmp/evil"})        # live: path must be pinned
    assert r.returncode == 2 and "SNUGPY_CODE must be" in r.stderr
    r = _launch({"P1_STEP": "baseline", "MANSIO_STAGE_D_APPROVAL": "1", "SNUGPY_TOOLCHAIN": "/tmp/evil"})
    assert r.returncode == 2 and "SNUGPY_TOOLCHAIN must be" in r.stderr
    assert "unset MANSIO_ALLOW_LOCAL_SMOKE" in s
    assert "prefix.sha256" in s and "interpreter.sha256" in s and "--baseline-sha256" in s


def test_live_run_refuses_a_baseline_interpreter_that_does_not_match_its_pin(tmp_path, monkeypatch):
    py = tmp_path / "python3"
    py.write_text("#!/bin/sh\n")
    base = ["--arm", "A3", "--agents", "2", "--difficulty", "D2", "--out", str(tmp_path / "o"), "--mansio-sha", "abcdef0",
            "--base-dir", str(tmp_path), "--baseline-py", str(py), "--price-file", str(tmp_path / "p.json")]
    monkeypatch.setenv("MANSIO_STAGE_D_APPROVAL", "1")
    monkeypatch.setenv("ROSETTA_API_KEY", "x")
    import research.v1_scale.hostguard as hg
    monkeypatch.setattr(hg, "require_lambda10", lambda *_a, **_k: None)
    with pytest.raises(SystemExit, match="mansio-repo"):
        run_p1.main(base)                                                 # live without the pinned repo is refused
    with pytest.raises(SystemExit, match="sha256"):
        run_p1.main(base + ["--mansio-repo", str(REPO), "--baseline-sha256", "0" * 64])
    with pytest.raises(SystemExit, match="sha256"):
        run_p1.main(base + ["--mansio-repo", str(REPO)])


def test_empty_old_ticket_is_reaped_fresh_one_is_not_and_publish_is_atomic(tmp_path):
    import os
    import time
    from research.v1_scale.stage_d.fileslots import FileSlots
    fs = FileSlots(tmp_path, 1)
    old, fresh = fs.tickets / "000000000000", fs.tickets / "000000000001"
    old.write_text("")                                    # a writer killed between create and write (the old non-atomic publish)
    fresh.write_text("")
    os.utime(old, (time.time() - 60, time.time() - 60))
    fs._reap_dead()
    assert not old.exists() and fresh.exists()
    fresh.unlink()
    h = fs.acquire(timeout=5)                             # an acquire publishes via rename: no dot-temp file is left behind
    assert [p.name for p in fs.tickets.iterdir()] == []
    h.release()


def test_wall_cap_diag_names_the_owner_of_every_ticket(tmp_path):
    import subprocess
    import sys
    from research.v1_scale.stage_d.run_d import wall_cap_diag
    (tmp_path / "limiter" / "tickets").mkdir(parents=True)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (tmp_path / "limiter" / "tickets" / "000000000000").write_text(str(child.pid))
    (tmp_path / "limiter" / "tickets" / "000000000001").write_text("")
    d = wall_cap_diag(tmp_path, {"a0": child})
    child.kill()
    child.wait()
    assert d["procs"]["a0"]["alive"] is True and d["tickets"]["limiter"]["000000000000"]["alive"] is True
    assert d["tickets"]["limiter"]["000000000001"] == {"text": "", "alive": None}


def test_launcher_guard_ignores_vanished_pgrep_subshell():
    """Live finding (2026-12-24): pgrep's own $(...) subshell has the script's cmdline and exits before `ps` runs; an empty sid must
    not count as another launcher (false refusal), while a process in another session must still count."""
    from pathlib import Path
    s = (Path(__file__).parents[1] / "snugpy" / "protocol" / "p1_launch.sh").read_text()
    assert '[ -z "$s" ] || [ "$s" = "$mysid" ] || others=$((others + 1))' in s


def test_launcher_guard_survives_set_e_pipefail_when_pid_vanishes(tmp_path):
    """Regression found live: under `set -euo pipefail` a vanished pid makes `ps` exit 1, so `s=$(ps ... | tr ...)` aborted the
    launcher silently (rc=1, no output). Run the real guard lines under the same shell options."""
    import re
    import subprocess
    from pathlib import Path
    src = (Path(__file__).parents[1] / "snugpy" / "protocol" / "p1_launch.sh").read_text()
    m = re.search(r"  mysid=\$\(ps.*?\n  \[ \"\$others\" -le 0 \][^\n]*\n", src, re.S)
    assert m, "guard block not found"
    script = "set -euo pipefail\n$$VANISH\n" .replace("$$VANISH", "pgrep() { echo 99999999; }") + "\n".join(
        l[2:] if l.startswith("  ") else l for l in m.group(0).splitlines()) + "\necho guard-ok\n"
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "guard-ok" in r.stdout, (r.returncode, r.stderr)


def test_process_mode_does_not_build_the_sim_fake_model(tmp_path):
    """Live finding (2026-12-24, first live P1 cell): run() built FakeModel(backend.universe()) even in process mode, so the
    LiveBackend (no universe()) crashed the cell before an agent was spawned. Process mode uses the governed per-agent model;
    the in-process FakeModel belongs to the threads/sim path only."""
    class BareBackend:
        pass   # like LiveBackend: no universe()
    cfg = RS.Cfg(run_dir=str(tmp_path / "r"), agent_mode="process", live={})
    assert RS.fallback_model(cfg, BareBackend()) is None
    m = RS.fallback_model(RS.Cfg(run_dir=str(tmp_path / "r"), agent_mode="thread"), SimBackend(seed=1))
    assert isinstance(m, RS.FakeModel)


def test_propose_result_code_is_leak_safe():
    """Amendment 3: the propose_result event carries only a short fixed code, never model text or proposal arguments."""
    from research.v1_scale.snugpy.run_snugpy import propose_code
    assert propose_code("accepted ab12cd34ef567890; queued for the oracle") == "accepted"
    assert propose_code("rejected by T0: t0:bad_family") == "t0:bad_family"
    assert propose_code("rejected by T0: t0:key_not_allowed:secret,other") == "t0:key_not_allowed"
    assert propose_code("already claimed by ag0 (hash ab12)") == "already_claimed"
    assert propose_code("error: family F2 is not allowed in this tier; use one of F1, F3") == "family_not_allowed"
    assert propose_code("error: proposal limit reached; call submit") == "proposal_limit"
    assert propose_code("rejected by T0: ???") == "t0:other"
    assert propose_code("weird") == "error"


def test_prompt_v2_lists_the_t0_schema_for_the_difficulty():
    """Amendment 4: prompt v2 puts T0's per-family config_delta allow-list into the prompt; prompt v1 did not."""
    from research.v1_scale.snugpy.p1_matrix import DIFFICULTY
    from research.v1_scale.snugpy.run_snugpy import family_schema
    d0 = family_schema(DIFFICULTY["D0"])
    assert "cflags_add" in d0 and "ldflags_remove" in d0 and "post" in d0 and "configure_add" not in d0
    assert "strip-all" in d0
    d2 = family_schema(DIFFICULTY["D2"])
    assert "configure_add" in d2 and "pack" in d2 and "pyc-compile" in d2
    src = (Path(__file__).parents[1] / "snugpy" / "run_snugpy.py").read_text()
    assert "family_schema(tier)," in src   # build_prompt actually sends it


def test_stale_claim_release_and_ack_never_kill_the_agent():
    """Amendment 6: an expired lease on release/ack is logged and the agent continues (live p1b-cells4: it exited rc=1)."""
    import types
    from research.v1_scale.snugpy.run_snugpy import AGENT_LEASE_MS, safe_done, safe_release
    ev = []

    def emit(**kw):
        ev.append(kw)

    class Q:
        def release(self, *a, **k):
            raise PermissionError("stale claim on 't': lease_expired")

        def done(self, *a, **k):
            raise PermissionError("stale claim on 't': lease_expired")

    class OK:
        def release(self, *a, **k):
            return None

        def done(self, *a, **k):
            return None

    task = types.SimpleNamespace(id="t", claim=object())
    assert safe_release(Q(), "ag0", task, emit, agent="ag0") is False
    assert safe_done(Q(), "ag0", task, {"x": 1}, emit, agent="ag0") is False
    assert [e["ev"] for e in ev] == ["stale_release", "stale_ack"]
    assert safe_release(OK(), "ag0", task, emit) is True and safe_done(OK(), "ag0", task, {}, emit) is True
    assert AGENT_LEASE_MS >= 300000

