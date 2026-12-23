import json
import threading

import pytest

from research.v1_scale.stage_c import workload as W
from research.v1_scale.stage_c.client import governed_chat
from research.v1_scale.stage_c.dry import fake_transport
from research.v1_scale.stage_c.ledger import BudgetExceeded, Governor, PriceError, load_prices
from research.v1_scale.stage_c.run_c0 import ROUTES, check

M = "mansio/test-model"


def prices(tmp_path, verified=True):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({M: {"in_usd_per_mtok": 1.0, "out_usd_per_mtok": 5.0, "source": "test", "verified": verified}}))
    return str(p)


def test_unverified_price_refused(tmp_path):
    with pytest.raises(PriceError):
        load_prices(prices(tmp_path, False), [M])
    with pytest.raises(PriceError):
        load_prices(prices(tmp_path), ["missing"])


def test_cap_enforced_and_reservation_charged(tmp_path):
    pr = load_prices(prices(tmp_path), [M])
    g = Governor(str(tmp_path / "l.jsonl"), 0.01, pr)  # enforced 0.009
    big = "x" * 300
    r1 = governed_chat(g, M, big, 1000, "a", transport=lambda *a: (200, {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}))
    assert r1["usd"] == pytest.approx((100 * 1 + 10 * 5) / 1e6)
    with pytest.raises(BudgetExceeded):
        governed_chat(g, M, big, 4000, "b", transport=lambda *a: pytest.fail("no network call after cap"))
    # a crashed (status None) call keeps its reservation charged
    before = g.spent()
    governed_chat(g, M, big, 1000, "c", transport=lambda *a: (None, None))
    assert g.spent() > before + 0.004


def test_preload_counts_and_threads(tmp_path):
    pr = load_prices(prices(tmp_path), [M])
    g = Governor(str(tmp_path / "l.jsonl"), 0.02, pr)
    g.preload(M, 10, 10, 0.005, "smoke")
    ok = []

    def one():
        try:
            governed_chat(g, M, "hi", 500, "t", transport=lambda *a: (200, {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 400}}))
            ok.append(1)
        except BudgetExceeded:
            ok.append(0)

    th = [threading.Thread(target=one) for _ in range(20)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert g.spent() <= 0.02 * 0.9 + 1e-9  # never exceeds the enforced cap, concurrent reservations included
    assert 0 < sum(ok) < 20


def test_ledger_has_no_secrets_or_text(tmp_path, monkeypatch):
    monkeypatch.setenv("ROSETTA_API_KEY", "sk-SECRETVALUE")
    pr = load_prices(prices(tmp_path), [M])
    g = Governor(str(tmp_path / "l.jsonl"), 1.0, pr)
    governed_chat(g, M, "PROMPTTEXT", 100, "t", transport=lambda *a: (200, {"choices": [{"message": {"content": "RESP"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}))
    s = open(tmp_path / "l.jsonl").read()
    assert "SECRETVALUE" not in s and "PROMPTTEXT" not in s and "RESP" not in s


def test_reference_solutions_pass_and_mutants_fail():
    tasks = W.build(jobs=2)
    for t in tasks:
        status, j = fake_transport("m", f"Write `{W.fname(t)}(", 100, 1)
        from research.v1_scale.stage_b.pipeline import extract_code

        src = extract_code(j["choices"][0]["message"]["content"])
        ok, err = check(t, src, W.hidden_inputs(t))
        assert ok, (t["id"], err)
    t = tasks[0]
    ok, _ = check(t, "def j0_parse(lines):\n    return []\n", W.hidden_inputs(t))
    assert not ok


def test_routes_are_the_four_owner_routes():
    assert set(ROUTES.values()) == {"mansio/gpt-6-luna", "mansio/claude-haiku-5.5", "mansio/gemini-3.5-flash-lite", "mansio/gemini-3.8-flash"}
