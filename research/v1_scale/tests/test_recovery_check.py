import json

from research.v1_scale.stage_c.ledger import Governor, load_prices
from research.v1_scale.stage_c.recovery_check import PLAN, run_check


def _gov(tmp_path):
    models = sorted(set(PLAN))
    p = tmp_path / "p.json"
    p.write_text(json.dumps({m: {"in_usd_per_mtok": 1.0, "out_usd_per_mtok": 5.0, "source": "t"} for m in models}))
    return Governor(str(tmp_path / "l.jsonl"), 1.0, load_prices(str(p), models, require_verified=False),
                    max_in_tokens=25000, max_out_tokens=56000)


def _ok(model, text, mt, to):
    return 200, {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 2}}


def test_recovery_pass(tmp_path):
    r = run_check(_gov(tmp_path), PLAN, _ok)
    assert r["passed"] and r["n_calls"] == len(PLAN) and r["luna_pattern"] == "O" * 8


def test_recovery_fails_on_alternating_anomaly(tmp_path):
    n = {"i": 0}

    def alt(model, text, mt, to):
        n["i"] += 1
        if n["i"] % 2 == 0:
            return 200, {"choices": [], "id": "x"}
        return _ok(model, text, mt, to)

    r = run_check(_gov(tmp_path), PLAN, alt)
    assert not r["passed"] and r["luna_pattern"].startswith("OXOX")
    assert all("content" not in json.dumps(c) for c in r["calls"])


def test_recovery_fails_on_non200(tmp_path):
    r = run_check(_gov(tmp_path), PLAN, lambda m, t, mt, to: (500, None))
    assert not r["passed"]
