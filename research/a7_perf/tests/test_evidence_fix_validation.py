import json

from research.a7_perf import validate_evidence_fix as validation
from research.v1_scale import runner


def test_frozen_validation_cells():
    cells = validation.validation_cells()
    assert [(c.n, c.seed, c.k, c.fault, c.cap_s) for c in cells] == [
        (64, 20270141, 2, "", 120.0),
        (64, 20270142, 2, "crash", 120.0),
        (64, 20270143, 2, "pause", 120.0),
    ]


def passing_result(cell):
    return {
        "status": "ok", "end_reason": "drained", "aborted": "", "forced_kill": None,
        "counts": {"verified": 12 * cell.n, "wrong_result": 0, "missing_rows": 0},
        "checks": {"dep_order_violations": 0, "double_accepted_ack": 0},
        "errors": {}, "fault_log": [], "events_sha256": "0" * 64,
    }


def test_cell_pass_requires_drain_correctness_and_expected_fault():
    normal, crash, pause = validation.validation_cells()
    assert validation.cell_pass(normal, passing_result(normal), None)
    crashed = passing_result(crash)
    assert not validation.cell_pass(crash, crashed, None)
    crashed["fault_log"] = [{"event": "SIGKILL shard0"}, {"event": "respawn shard0"}]
    assert validation.cell_pass(crash, crashed, None)
    paused = passing_result(pause)
    paused["fault_log"] = [{"event": "SIGSTOP shard0"}, {"event": "SIGCONT shard0"}]
    assert validation.cell_pass(pause, paused, None)
    paused["counts"]["wrong_result"] = 1
    assert not validation.cell_pass(pause, paused, None)


def test_artifact_error_rejects_malformed_output(tmp_path):
    cell = validation.validation_cells()[0]
    result = passing_result(cell)
    for name in ("shard0", "shard1", "producer"):
        (tmp_path / f"{name}.out.json").write_text(json.dumps({
            "role": "producer" if name == "producer" else "shard"
        }))
    (tmp_path / "shard1.out.json").write_text("{} }")
    assert "invalid" in validation.artifact_error(cell, result, tmp_path)
