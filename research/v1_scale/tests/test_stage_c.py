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


def test_unpriced_governor_enforces_token_caps_and_records_usage(tmp_path):
    g = Governor(str(tmp_path / "l.jsonl"), 0.0, {}, max_in_tokens=100, max_out_tokens=100, unpriced=True)
    assert g.unpriced is True
    ok = governed_chat(
        g, M, "hi", 100, "u",
        transport=lambda *a: (200, {"choices": [{"message": {"content": "x"}}],
                                    "usage": {"prompt_tokens": 3, "completion_tokens": 1}}),
    )
    assert ok["usd"] == 0.0 and ok["usd_basis"] == "unpriced_scientific"
    assert ok["reasoning"] == 0 and ok["cached"] == 0
    rows = [json.loads(ln) for ln in (tmp_path / "l.jsonl").read_text().splitlines()]
    settle = next(r for r in rows if r["k"] == "settle")
    assert settle["usd"] == 0.0 and settle["basis"] == "usage"
    assert settle["in"] == 3 and settle["out"] == 1
    summary = g.summary()
    assert summary["unpriced"] is True and summary["usd_budget_enforced"] is False
    assert summary["usd_basis"] == "unpriced_scientific"
    assert summary["total_usd"] == 0.0
    assert summary["tokens_in_committed"] == 3 and summary["tokens_out_reasoning_committed"] == 1
    with pytest.raises(BudgetExceeded):
        governed_chat(g, M, "x" * 100, 100, "u2", transport=lambda *a: pytest.fail("over token cap"))


def test_unpriced_governor_auto_when_prices_empty(tmp_path):
    g = Governor(str(tmp_path / "l.jsonl"), 0.0, {})
    assert g.unpriced is True
    rid, usd = g.reserve(M, "hello", 10, "auto")
    assert usd == 0.0 and g.settle(rid, M, 200, 5, 2, 0, 0, 1.0) == 0.0
    assert g.summary()["unpriced"] is True and g.summary()["usd_basis"] == "unpriced_scientific"


def test_priced_governor_reports_basis_and_reasoning_metadata(tmp_path):
    pr = load_prices(prices(tmp_path), [M])
    g = Governor(str(tmp_path / "l.jsonl"), 1.0, pr)
    ok = governed_chat(
        g, M, "hi", 100, "p",
        transport=lambda *a: (200, {"choices": [{"message": {"content": "x"}}],
                                    "usage": {"prompt_tokens": 10, "completion_tokens": 4,
                                              "prompt_tokens_details": {"cached_tokens": 3},
                                              "completion_tokens_details": {"reasoning_tokens": 2}}}),
    )
    assert ok["usd_basis"] == "priced" and ok["cached"] == 3 and ok["reasoning"] == 2
    assert g.summary()["usd_basis"] == "priced"
