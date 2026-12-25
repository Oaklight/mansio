import json

import pytest
from research.real_agents import health_probe as H


def _args(tmp_path, *extra):
    return ["--models", "mansio/nemochonk-flash", "--out", str(tmp_path / "result.json"),
            "--ledger", str(tmp_path / "ledger.jsonl"), "--calls", "6", "--backoff-s", "0.001", *extra]


def _allow(monkeypatch, transport):
    monkeypatch.setattr("research.v1_scale.hostguard.require_lambda10", lambda purpose: None)
    monkeypatch.setenv("MANSIO_STAGE_D_APPROVAL", "1")
    monkeypatch.setenv("MANSIO_ROSETTA_API_KEY", "TEST-only")
    monkeypatch.setattr(H, "http_transport", transport)


def ok(model, text, max_tokens, timeout):
    return 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 8, "completion_tokens": 2,
                           "prompt_tokens_details": {"cached_tokens": 1},
                           "completion_tokens_details": {"reasoning_tokens": 1}}}


def test_unpriced_health_probe_records_complete_scientific_metrics(tmp_path, monkeypatch):
    _allow(monkeypatch, ok)
    assert H.main(_args(tmp_path)) == 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"] is True and result["calls"] == result["clean_calls"] == 6
    assert result["usd_basis"] == "unpriced_scientific"
    metrics = result["scientific_metrics"]
    assert metrics["calls"] == 6 and metrics["tokens_in"] == 48 and metrics["tokens_out"] == 12
    assert metrics["cached_input_tokens"] == 6 and metrics["reasoning_tokens"] == 6
    assert metrics["metrics_complete"] is True and metrics["unpriced"] is True
    assert metrics["usd_budget_enforced"] is False and metrics["usd_basis"] == "unpriced_scientific"
    assert all(r["usd_basis"] == "unpriced_scientific" for r in result["records"])
    assert "price_file" not in result and "price_file_sha256" not in result


def test_health_probe_stops_on_provider_errors_without_fallback(tmp_path, monkeypatch):
    models = []

    def bad(model, text, max_tokens, timeout):
        models.append(model)
        return 503, None

    _allow(monkeypatch, bad)
    assert H.main(_args(tmp_path)) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"] is False and result["halt"] == "provider_error" and result["calls"] == 1
    assert models == ["mansio/nemochonk-flash"]


def test_health_probe_enforces_token_cap_before_network(tmp_path, monkeypatch):
    calls = []

    def transport(model, text, max_tokens, timeout):
        calls.append(model)
        return ok(model, text, max_tokens, timeout)

    _allow(monkeypatch, transport)
    assert H.main(_args(tmp_path, "--max-out-tokens", "1")) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["halt"] == "token_cap" and calls == []


@pytest.mark.parametrize("extra", [
    ["--models", "mansio/nemochonk-flash,mansio/ergo"],
    ["--calls", "0"], ["--calls", "7"], ["--wall-cap-s", "0"], ["--max-in-tokens", "0"],
    ["--backoff-s", "0"],
])
def test_health_probe_rejects_unsafe_arguments_before_host_check(tmp_path, extra):
    with pytest.raises(SystemExit):
        H.main(_args(tmp_path, *extra))


def test_health_probe_refuses_overwrite_and_same_output_ledger(tmp_path):
    (tmp_path / "result.json").write_text("old")
    with pytest.raises(SystemExit, match="overwrite"):
        H.main(_args(tmp_path))
    with pytest.raises(SystemExit, match="distinct"):
        H.main(["--models", "mansio/nemochonk-flash", "--out", str(tmp_path / "same"),
                "--ledger", str(tmp_path / "same")])



def test_health_probe_rejects_missing_output_usage(tmp_path, monkeypatch):
    def missing_output(model, text, max_tokens, timeout):
        return 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 8}}

    _allow(monkeypatch, missing_output)
    assert H.main(_args(tmp_path)) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"] is False and result["clean_calls"] == 0
    assert result["scientific_metrics"]["tokens_out"] == 0
