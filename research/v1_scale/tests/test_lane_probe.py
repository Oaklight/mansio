import json
import threading

import pytest
from research.v1_scale import lane_probe as LP
from research.v1_scale.lane_probe import CALL_CAP, probe_model, summarize
from research.v1_scale.stage_c.ledger import Governor, PriceError, load_prices

M = "mansio/test-free"


def _gov(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({M: {"in_usd_per_mtok": 0, "out_usd_per_mtok": 0, "source": "free"}}))
    return Governor(str(tmp_path / "l.jsonl"), 1.0, load_prices(str(p), [M], require_verified=False),
                    max_in_tokens=20000, max_out_tokens=20000)


def _state():
    return {"lock": threading.Lock(), "calls": 0, "halt": None, "errs": []}


def ok(model, text, mt, to):
    return 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 8, "completion_tokens": 2}}


def test_clean_lane(tmp_path):
    st = _state()
    recs = probe_model(_gov(tmp_path), M, ok, st)
    s = summarize(recs)[M]
    assert len(recs) == 15 and s["lane_clean_c1"] and s["lane_clean_c2"] and st["halt"] is None


def test_sequential_call_cap_is_exact_and_clean(tmp_path):
    st = _state()
    recs = probe_model(_gov(tmp_path), M, ok, st, call_cap=6, sequential_only=True)
    s = summarize(recs)[M]
    assert len(recs) == 6 and st["calls"] == 6 and st["halt"] is None
    assert {r["wave"] for r in recs} == {"base", "seq"}
    assert s["calls"] == s["clean"] == 6 and s["non200"] == 0 and s["lane_clean_c1"]


def _main_args(tmp_path, *, verified=True, out_rate=0):
    price = tmp_path / "price.json"
    price.write_text(json.dumps({M: {"in_usd_per_mtok": 0, "out_usd_per_mtok": out_rate,
                                    "source": "TEST-free", "verified": verified}}))
    return ["--models", M, "--out", str(tmp_path / "result.json"),
            "--ledger", str(tmp_path / "ledger.jsonl"), "--price-file", str(price),
            "--sequential-only", "--call-cap", "6"]


def _allow_fake_main(monkeypatch):
    monkeypatch.setattr("research.v1_scale.hostguard.require_lambda10", lambda purpose: None)
    monkeypatch.setenv("MANSIO_STAGE_D_APPROVAL", "1")
    monkeypatch.setenv("MANSIO_ROSETTA_API_KEY", "TEST-only")
    monkeypatch.setattr(LP, "http_transport", ok)


def test_sequential_main_passes_only_six_clean_zero_rate_calls(tmp_path, monkeypatch):
    _allow_fake_main(monkeypatch)
    assert LP.main(_main_args(tmp_path)) == 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"] is True and result["calls"] == 6 and result["halt"] is None
    assert result["call_cap"] == 6 and result["sequential_only"] is True
    assert {r["model"] for r in result["records"]} == {M}


@pytest.mark.parametrize("verified,out_rate,error,message", [
    (True, 1, SystemExit, "zero-rate"),
    (False, 0, PriceError, "not marked verified"),
])
def test_sequential_main_rejects_unverified_or_paid_routes(
        tmp_path, monkeypatch, verified, out_rate, error, message):
    _allow_fake_main(monkeypatch)
    with pytest.raises(error, match=message):
        LP.main(_main_args(tmp_path, verified=verified, out_rate=out_rate))
    assert not (tmp_path / "result.json").exists()


def test_sequential_main_fails_on_unclean_response(tmp_path, monkeypatch):
    _allow_fake_main(monkeypatch)
    monkeypatch.setattr(LP, "http_transport", lambda *args: (503, None))
    assert LP.main(_main_args(tmp_path)) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"] is False and result["calls"] == 3 and result["halt"] == "error_burst"


@pytest.mark.parametrize("extra", [["--call-cap", "0"], ["--call-cap", "8"],
                                   ["--models", M + ",mansio/other"]])
def test_sequential_main_rejects_unsafe_arguments_before_host_or_key_checks(tmp_path, extra):
    args = _main_args(tmp_path)
    if extra[0] == "--models":
        args[args.index("--models") + 1] = extra[1]
    else:
        args[args.index("--call-cap") + 1] = extra[1]
    with pytest.raises(SystemExit):
        LP.main(args)


def test_error_burst_halts_and_never_falls_back(tmp_path):
    models_seen = set()

    def bad(model, text, mt, to):
        models_seen.add(model)
        return 503, None

    st = _state()
    recs = probe_model(_gov(tmp_path), M, bad, st)
    assert st["halt"] == "error_burst" and models_seen == {M} and len(recs) < 15


def test_empty_content_not_clean(tmp_path):
    def empty(model, text, mt, to):
        return 200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                     "usage": {"prompt_tokens": 8, "completion_tokens": 256}}

    s = summarize(probe_model(_gov(tmp_path), M, empty, _state()))[M]
    assert s["empty"] == 15 and not s["lane_clean_c1"]


def test_call_cap(tmp_path):
    st = _state()
    st["calls"] = CALL_CAP
    assert probe_model(_gov(tmp_path), M, ok, st) == [] and st["halt"] == "call_cap"


def test_transport_exception_halts_with_class_name_only(tmp_path):
    """Review 03298f02: an http.client ValueError can quote the Authorization header; the probe must never print it."""
    fixture_value = "-".join(("FAKEKEY", "abc123XYZ"))   # built from parts: no credential-looking literal in the tree (CI secret scan)
    calls = []

    def boom(model, text, mt, to):
        calls.append(model)
        raise ValueError("Invalid header value b'Bearer %s\\r'" % fixture_value)

    st = _state()
    recs = probe_model(_gov(tmp_path), M, boom, st)
    assert recs == [] and st["halt"] == "transport:ValueError" and len(calls) == 1 and fixture_value not in st["halt"]
