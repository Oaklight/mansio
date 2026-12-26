"""Fixes for the FAIL review of 03298f02: report integrity (no dry/partial/crashed cell can pass), T4 final-phase budget,
T2 module list / held-out kit pins, no smoke-flag host-guard bypass, Stage D live limit and free-only enforcement.
Offline only (dry/fake transports)."""

import json
import socket
from pathlib import Path

import pytest

from research.v1_scale.snugpy import p1_report, run_p1
from research.v1_scale.snugpy import run_snugpy as RS

REPO = Path(__file__).resolve().parents[3]
HELD = REPO / "research/v1_scale/results/snugpy/p0/heldout-record.txt"
PRICE_FREE = {"mansio/gpt-6-luna": {"in_usd_per_mtok": 0.0, "out_usd_per_mtok": 0.0, "source": "TEST-free", "verified": True}}
PRICE_PAID = {"mansio/gpt-6-luna": {"in_usd_per_mtok": 0.1, "out_usd_per_mtok": 0.1, "source": "TEST", "verified": True}}


@pytest.fixture(autouse=True)
def _smoke(monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    monkeypatch.delenv("ROSETTA_API_KEY", raising=False)


def cell(tmp_path, label="p1-D2-A3-n4-s11", dry=None, agents=4):
    argv = ["--arm", "A3", "--agents", str(agents), "--difficulty", "D2", "--out", str(tmp_path), "--dry", "--label", label,
            "--wall-s", "4", "--drain-s", "30", "--max-explore", "3", "--oracle-workers", "2", "--fail-backoff-s", "0.05",
            "--dry-config", json.dumps(dry or {"latency": 0.01})]
    rc = run_p1.main(argv)
    assert rc == 0
    return rc, tmp_path / label


# -- report integrity -----------------------------------------------------------------------------------------------------
def test_report_recomputes_checks_and_never_passes_dry_or_partial(tmp_path):
    _, d = cell(tmp_path)
    mf = d / "MANIFEST_P1.json"
    m = json.loads(mf.read_text())
    m["dry"] = False                      # present the cell as a live matrix cell, then forge its per-cell checks
    mf.write_text(json.dumps(m))
    (d / "cell_checks.json").write_text(json.dumps({"arm": "A3", "agents": 4, "lost_tasks": ["fake"], "max_inflight": 9,
                                                    "accounting_ok": False, "key_leak_files": ["fake"]}))
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    ck = rep["cell_checks"][0]
    assert ck["max_inflight"] != 9 and ck["lost_tasks"] == [] and ck["accounting_ok"] is True and ck["key_leak_files"] == []
    assert rep["cells"] and rep["integrity"]["missing_cells"]
    assert rep["gates"]["pass"] is False and "integrity" in rep["gates"]["failed"]


def test_report_fails_closed_on_a_crashed_cell_dir_and_an_abnormal_stop(tmp_path):
    _, d = cell(tmp_path)
    m = json.loads((d / "MANIFEST_P1.json").read_text())
    m["dry"] = False                      # pretend a live cell that halted
    (d / "MANIFEST_P1.json").write_text(json.dumps(m))
    s = json.loads((d / "summary.json").read_text())
    s["stop_reason"] = "halt_error_burst"
    s["in_flight_at_stop"] = ["x.1"]
    (d / "summary.json").write_text(json.dumps(s))
    crashed = tmp_path / "p1-D0-A1-n1-s11"   # a launch that died before the runner wrote anything
    crashed.mkdir()
    (crashed / "MANIFEST_P1.json").write_text(json.dumps(m))
    integ = p1_report.integrity_status(tmp_path, [d, crashed])
    assert integ["ok"] is False
    assert integ["abnormal_stop"] and integ["incomplete_run"] == [crashed.name]
    assert integ["incomplete_dirs"] == [crashed.name]


def test_report_rejects_a_noncommitted_heldout_record(tmp_path):
    cell(tmp_path)
    other = tmp_path / "record.txt"
    other.write_text(HELD.read_text() + "\n")
    with pytest.raises(SystemExit):
        p1_report.report(tmp_path, heldout_record=str(other))


def test_report_requires_regrtest_and_heldout_pins(tmp_path):
    _, d = cell(tmp_path)
    m = json.loads((d / "MANIFEST_P1.json").read_text())
    assert all(m.get(k) for k in ("regrtest_dev_sha256", "heldout_kit_sha256", "heldout_record_sha256"))
    m.pop("regrtest_dev_sha256")
    (d / "MANIFEST_P1.json").write_text(json.dumps(m))
    assert p1_report.pins_status([d])["ok"] is False
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    assert rep["gates"]["pass"] is False and "PIN_MISMATCH:regrtest_heldout" in rep["gates"]["failed"]


# -- final/T4 phase budget ------------------------------------------------------------------------------------------------
def test_final_phase_budget_covers_serial_t4_finalists():
    cfg = RS.Cfg(run_dir="/x", finalize_k=2, drain_s=1800.0)
    assert RS.final_phase_budget_s(cfg) >= 1800 + 2 * (7200 + 900)
    assert "cfg.drain_s + 3600" not in Path(RS.__file__).read_text()


# -- host guard and Stage D live prerequisites ----------------------------------------------------------------------------
def test_smoke_flag_does_not_bypass_the_lambda10_guard(monkeypatch):
    from research.v1_scale import hostguard
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    monkeypatch.setattr(socket, "gethostname", lambda: "pding-x1")
    with pytest.raises(SystemExit, match="only on lambda10"):
        hostguard.require_lambda10("unit test")


def _live_args(monkeypatch, tmp_path, price, extra):
    from research.v1_scale.stage_d import oracle, run_d
    monkeypatch.setattr(socket, "gethostname", lambda: "lambda10")
    monkeypatch.setenv("MANSIO_STAGE_D_APPROVAL", "1")
    monkeypatch.delenv("MANSIO_ALLOW_LOCAL_SMOKE", raising=False)
    monkeypatch.setattr(oracle, "NET_ISOLATED", True)
    pf = tmp_path / "p.json"
    pf.write_text(json.dumps(price))
    a = run_d.parser().parse_args(["--out", str(tmp_path / "o"), "--price-file", str(pf), "--scratch", str(tmp_path / "scratch"), *extra])
    return run_d, a


def test_stage_d_live_requires_limit_1_or_2(monkeypatch, tmp_path):
    for bad in ("0", "4"):
        run_d, a = _live_args(monkeypatch, tmp_path, PRICE_FREE, ["--limit", bad])
        with pytest.raises(SystemExit, match="--limit"):
            run_d.run(a)


def test_stage_d_live_refuses_a_non_free_price(monkeypatch, tmp_path):
    run_d, a = _live_args(monkeypatch, tmp_path, PRICE_PAID, ["--limit", "2"])
    with pytest.raises(SystemExit, match="non-zero price"):
        run_d.run(a)


# -- review 80bbcee -------------------------------------------------------------------------------------------------------
def test_report_returns_fail_closed_gates_on_a_crashed_cell_dir(tmp_path):
    """A manifest-only directory (the shape of the recorded first live attempt) must fail the report, not crash it."""
    cell(tmp_path)
    crashed = tmp_path / "p1-D0-A1-n1-s11"
    crashed.mkdir()
    (crashed / "MANIFEST_P1.json").write_text((tmp_path / "p1-D2-A3-n4-s11" / "MANIFEST_P1.json").read_text())
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    assert rep["integrity"]["incomplete_dirs"] == [crashed.name]
    assert rep["gates"]["pass"] is False and "integrity" in rep["gates"]["failed"]


def test_cell_exit_code_stops_the_matrix_on_leftover_work():
    from research.v1_scale.snugpy.run_p1 import cell_exit_code
    assert cell_exit_code({"stop_reason": "max_explore"}, []) == 0
    assert cell_exit_code({"stop_reason": "max_explore"}, ["x"]) == 4
    for s in ({"stop_reason": "final_cap"}, {"stop_reason": "wall", "in_flight_at_stop": ["t"]},
              {"stop_reason": "wall", "unstarted_at_stop": ["t"]},
              {"stop_reason": "wall", "oracle_threads_alive_at_end": [0]}, {"stop_reason": "halt_error_burst"}):
        assert cell_exit_code(s, []) == 5


def test_launcher_stops_on_final_cap_and_unknown_stop_reasons():
    t = (REPO / "research/v1_scale/snugpy/protocol/p1_launch.sh").read_text()
    assert "halt_*|agents_exited|final_cap" in t and "wall|max_explore|token_budget|call_budget|oracle_budget" in t


def test_report_pins_the_committed_p0_metrics_and_noise(tmp_path):
    _, d = cell(tmp_path)
    m = json.loads((d / "MANIFEST_P1.json").read_text())
    assert set(m["p0_files_sha256"]) == {"baseline-patch.json", "metrics.json", "noise-s0.json", "noise-s1.json",
                                         "heldout-record.txt", "heldout-baseline.json"}
    m["p0_files_sha256"]["metrics.json"] = "0" * 64
    (d / "MANIFEST_P1.json").write_text(json.dumps(m))
    assert p1_report.pins_status([d])["ok"] is False


def test_integrity_flags_an_unexpected_cell_label(tmp_path):
    _, d = cell(tmp_path, label="p1-D0-A9-n3-s11")
    integ = p1_report.integrity_status(tmp_path, [d])
    assert integ["unexpected_cells"] == ["p1-D0-A9-n3-s11"] and integ["ok"] is False
