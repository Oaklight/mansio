"""Pure validation tests for the multi-host study orchestrator (no network)."""

from __future__ import annotations

import json
from pathlib import Path

from research.backend_contract.multihost_client import (
    claim_from_receipt,
    safe_error,
)
from research.backend_contract.contract_core import LeaseClaim
from research.backend_contract.run_multihost_study import (
    parse_json_lines,
    parse_last_json,
    validate_claim_race,
    validate_contract_suite,
    validate_reclaim_flow,
)


def _claim_race_host(prefix: str, winner_owner: str | None) -> dict:
    results = []
    for i in range(8):
        owner = f"{prefix}-{i}"
        claimed = owner == winner_owner
        results.append(
            {
                "owner": owner,
                "claimed": claimed,
                "claim": (
                    {
                        "message_id": "m1",
                        "recipient": "r1",
                        "owner": owner,
                        "fence": 1,
                        "revision": 2,
                        "attempt": 1,
                        "lease_until_ms": 1000,
                        "backend_pid": 10 + i,
                    }
                    if claimed
                    else None
                ),
                "ack_ok": True if claimed else None,
            }
        )
    return {
        "ok": True,
        "claimers": 8,
        "results": results,
        "errors": [],
        "row": {
            "id": "m1",
            "recipient": "r1",
            "status": "acked" if winner_owner else "pending",
            "fence": 1 if winner_owner else 0,
            "attempt": 1 if winner_owner else 0,
            "revision": 2 if winner_owner else 1,
            "result": f"winner:{winner_owner}" if winner_owner else None,
        },
        "status": "acked" if winner_owner else "pending",
    }


def test_validate_claim_race_accepts_one_cross_host_winner() -> None:
    a = {"returncode": 0, "json": _claim_race_host("A", "A-3")}
    b = {"returncode": 0, "json": _claim_race_host("B", "A-3")}
    result = validate_claim_race(a, b)
    assert result["ok"] is True, result["errors"]
    assert len(result["winners"]) == 1
    assert result["total_claimers"] == 16


def test_validate_claim_race_rejects_duplicate_or_missing_winners() -> None:
    a = {"returncode": 0, "json": _claim_race_host("A", None)}
    b = {"returncode": 0, "json": _claim_race_host("B", None)}
    assert validate_claim_race(a, b)["ok"] is False

    # Rewrite host B to also claim A-3: synthetic duplicate winner across hosts.
    a_win = _claim_race_host("A", "A-3")
    b_dup = _claim_race_host("B", None)
    b_dup["results"][0] = dict(a_win["results"][3])
    result = validate_claim_race({"returncode": 0, "json": a_win}, {"returncode": 0, "json": b_dup})
    assert result["ok"] is False
    assert any("expected 1 winner" in e for e in result["errors"])


def test_validate_contract_suite_counts_passed_tests() -> None:
    ok = {"ok": True, "returncode": 0, "stdout": "...... [100%]\n6 passed in 0.4s"}
    assert validate_contract_suite(ok)["ok"] is True
    assert validate_contract_suite({**ok, "stdout": "5 passed"})["ok"] is False
    assert validate_contract_suite(None)["ok"] is False


def _reclaim_fixture() -> dict:
    holder_receipt = {
        "message_id": "m1",
        "recipient": "r1",
        "owner": "holder-A",
        "fence": 1,
        "revision": 2,
        "attempt": 1,
        "lease_until_ms": 1500,
        "backend_pid": 101,
    }
    reclaimed = {
        **holder_receipt,
        "owner": "reclaim-B",
        "fence": 2,
        "revision": 4,
        "attempt": 2,
        "backend_pid": 202,
    }
    row = {
        "id": "m1",
        "recipient": "r1",
        "status": "acked",
        "fence": 2,
        "attempt": 2,
        "revision": 4,
        "result": "sigkill-result-r0",
    }
    return {
        "holder_marker": {
            "event": "claimed",
            "pid": 4242,
            "backend_pid": 101,
            "receipt": holder_receipt,
        },
        "holder_action": {
            "kind": "sigkill",
            "kill_ok": True,
            "process_gone": True,
        },
        "reclaim": {"json": {"ok": True, "receipt": reclaimed, "status": "claimed", "row": {**row, "status": "claimed"}}},
        "pre_stale": {
            "json": {
                "ok": True,
                "ack_rejected": True,
                "release_rejected": True,
                "ack_error_type": "ContractStale",
                "release_error_type": "ContractStale",
            }
        },
        "ack": {"json": {"ok": True, "row": row, "status": "acked"}},
        "replay": {"json": {"ok": True, "row": row, "status": "acked"}},
        "post_stale": {
            "json": {
                "ok": True,
                "ack_rejected": True,
                "release_rejected": True,
                "ack_error_type": "ContractInvalid",
                "release_error_type": "ContractInvalid",
            }
        },
        "status": {"json": {"ok": True, "row": row, "status": "acked"}},
        "status_a": {"json": {"ok": True, "row": row, "status": "acked"}},
        "expected_result": "sigkill-result-r0",
    }


def test_validate_reclaim_flow_accepts_complete_cross_host_flow() -> None:
    result = validate_reclaim_flow(**_reclaim_fixture())
    assert result["ok"] is True, result["errors"]


def test_validate_reclaim_flow_rejects_stale_success_or_wrong_fence() -> None:
    fixture = _reclaim_fixture()
    fixture["pre_stale"]["json"]["ack_rejected"] = False
    result = validate_reclaim_flow(**fixture)
    assert result["ok"] is False
    assert any("stale receipt" in e for e in result["errors"])

    fixture = _reclaim_fixture()
    fixture["reclaim"]["json"]["receipt"]["fence"] = 1
    result = validate_reclaim_flow(**fixture)
    assert result["ok"] is False
    assert any("fence/attempt" in e for e in result["errors"])

    fixture = _reclaim_fixture()
    fixture["status_a"]["json"]["row"] = {**fixture["status_a"]["json"]["row"], "result": "wrong"}
    result = validate_reclaim_flow(**fixture)
    assert result["ok"] is False
    assert any("final host A" in e for e in result["errors"])

    # After the additive-study error-order parity fix, a stale old receipt after
    # another owner's ACK may report ContractStale instead of ContractInvalid.
    fixture = _reclaim_fixture()
    fixture["post_stale"]["json"]["ack_error_type"] = "ContractStale"
    fixture["post_stale"]["json"]["release_error_type"] = "ContractStale"
    assert validate_reclaim_flow(**fixture)["ok"] is True


def test_parse_and_receipt_helpers_redact_secret(monkeypatch) -> None:
    monkeypatch.setenv("MANSIO_PG_PASSWORD", "super-secret-value")
    assert "super-secret-value" not in safe_error(RuntimeError("bad super-secret-value"))
    receipt = {
        "message_id": "m",
        "recipient": "r",
        "owner": "o",
        "fence": 1,
        "revision": 2,
        "attempt": 1,
        "lease_until_ms": 9,
    }
    claim = claim_from_receipt(receipt)
    assert isinstance(claim, LeaseClaim)
    assert claim.fence == 1
    assert parse_last_json('log line\n{"ok":true}\n') == {"ok": True}
    assert parse_last_json("not json") is None
    assert parse_json_lines('{"a":1}\nskip\n{"b":2}\n') == [{"a": 1}, {"b": 2}]
    assert json.loads(json.dumps(receipt))["fence"] == 1
    assert Path(__file__).exists()


def test_validate_claim_race_uses_post_race_final_status() -> None:
    a = {"returncode": 0, "json": _claim_race_host("A", "A-3")}
    b_json = _claim_race_host("B", "A-3")
    # Loser host may observe the winner's still-uncommitted ACK in its inline row.
    b_json["row"] = {"id": "m1", "status": "claimed", "result": None, "fence": 1, "attempt": 1}
    b_json["status"] = "claimed"
    b = {"returncode": 0, "json": b_json}
    final_b = {"returncode": 0, "json": {"ok": True, "row": a["json"]["row"], "status": "acked"}}
    result = validate_claim_race(a, b, final_status_a=a, final_status_b=final_b)
    assert result["ok"] is True, result["errors"]
