import json
import threading

from research.v1_scale.lane_probe import CALL_CAP, probe_model, summarize
from research.v1_scale.stage_c.ledger import Governor, load_prices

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
