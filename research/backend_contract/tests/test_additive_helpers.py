"""Pure validation tests for additive-L1 cross-host study orchestration."""

from __future__ import annotations

from research.backend_contract.contract_core import LeaseClaim, OutgoingMessage
from research.backend_contract.run_additive_study import (
    validate_ack_conflict_rollback,
    validate_ack_flow,
    validate_contract_suite,
    validate_release_flow,
    validate_timeout_flow,
)


def _res(payload: dict) -> dict:
    return {"returncode": 0, "json": payload}


def test_contract_suite_validation() -> None:
    ok = {"ok": True, "returncode": 0, "stdout": "......\n6 passed in 1s"}
    assert validate_contract_suite(ok)["ok"] is True
    assert validate_contract_suite({**ok, "stdout": "5 passed"})["ok"] is False
    assert validate_contract_suite(None)["ok"] is False


def _claim_result() -> dict:
    return {"ok": True, "committed": True, "rejected": False}


def _row(id_: str, status: str, result=None, fence=1, attempt=1, revision=2) -> dict:
    return {
        "id": id_,
        "status": status,
        "result": result,
        "fence": fence,
        "attempt": attempt,
        "revision": revision,
    }


def test_validate_ack_flow() -> None:
    kwargs = {
        "commit": _res(_claim_result()),
        "status_a_trigger": _res({"row": _row("m1", "acked", "r", revision=3)}),
        "status_b_trigger": _res({"row": _row("m1", "acked", "r", revision=3)}),
        "status_a_successor": _res({"row": _row("s1", "pending", fence=0, attempt=0, revision=1)}),
        "status_b_successor": _res({"row": _row("s1", "pending", fence=0, attempt=0, revision=1)}),
        "replay": _res(_claim_result()),
        "conflict_replay": _res({"ok": True, "rejected": True, "error_type": "ContractConflict"}),
        "expected_result": "r",
        "successor_id": "s1",
    }
    assert validate_ack_flow(**kwargs)["ok"] is True
    kwargs["status_b_trigger"] = _res({"row": _row("m1", "claimed", None)})
    result = validate_ack_flow(**kwargs)
    assert result["ok"] is False
    assert any("host B trigger" in e for e in result["errors"])


def test_validate_ack_conflict_rollback() -> None:
    kwargs = {
        "conflict": _res({"rejected": True, "error_type": "ContractConflict"}),
        "trigger_after": _res({"row": _row("m2", "claimed", None, revision=2)}),
        "new_successor_after": _res({"row": None}),
        "existing_after": _res({"row": _row("e1", "pending", fence=0, attempt=0, revision=1)}),
    }
    assert validate_ack_conflict_rollback(**kwargs)["ok"] is True
    kwargs["new_successor_after"] = _res({"row": _row("ns", "pending")})
    assert validate_ack_conflict_rollback(**kwargs)["ok"] is False


def _release_kwargs() -> dict:
    stale = {
        "ok": True,
        "ack_with_messages_rejected": True,
        "release_rejected": True,
        "ack_rejected": True,
        "ack_with_messages_error_type": "ContractStale",
        "release_error_type": "ContractStale",
        "ack_error_type": "ContractStale",
        "successor_rows": [None],
    }
    return {
        "release": _res(
            {
                "released": True,
                "row": _row("m", "pending", None, fence=2, attempt=1, revision=3),
            }
        ),
        "stale_before": _res(stale),
        "status_after_release": _res(
            {"row": _row("m", "pending", None, fence=2, attempt=1, revision=3)}
        ),
        "reclaim": _res(
            {
                "receipt": {
                    "fence": 3,
                    "attempt": 2,
                    "revision": 4,
                    "owner": "reclaim-B",
                }
            }
        ),
        "stale_after": _res(stale),
        "ack": _res(_claim_result()),
        "final_a": _res({"row": _row("m", "acked", "r")}),
        "final_b": _res({"row": _row("m", "acked", "r")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_release_flow() -> None:
    kwargs = _release_kwargs()
    assert validate_release_flow(**kwargs)["ok"] is True
    kwargs["stale_before"]["json"]["ack_with_messages_rejected"] = False
    assert validate_release_flow(**kwargs)["ok"] is False
    kwargs = _release_kwargs()
    kwargs["stale_before"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_release_flow(**kwargs)["ok"] is False
    kwargs = _release_kwargs()
    kwargs["successor_b"] = _res({"row": None})
    assert validate_release_flow(**kwargs)["ok"] is False


def test_validate_timeout_flow() -> None:
    kwargs = {
        "marker": {"event": "fenced_open", "pid": 1, "backend_pid": 2},
        "journal_before": _res({"count": 0}),
        "terminate": _res({"terminated": True}),
        "holder_exit": {"stdout": '{"event":"connection_lost"}'},
        "journal_after": _res({"count": 0}),
        "reclaim": _res({"receipt": {"fence": 2, "attempt": 2}}),
        "stale": _res(
            {
                "ok": True,
                "ack_with_messages_rejected": True,
                "release_rejected": True,
                "ack_rejected": True,
                "ack_with_messages_error_type": "ContractStale",
                "release_error_type": "ContractStale",
                "ack_error_type": "ContractStale",
            }
        ),
        "ack": _res(_claim_result()),
        "final_a": _res({"row": _row("m", "acked", "r")}),
        "final_b": _res({"row": _row("m", "acked", "r")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1)}),
        "expected_result": "r",
        "value": "v",
        "successor_id": "s",
    }
    assert validate_timeout_flow(**kwargs)["ok"] is True
    kwargs["journal_before"] = _res({"count": 1})
    result = validate_timeout_flow(**kwargs)
    assert result["ok"] is False
    assert any("uncommitted journal" in e for e in result["errors"])


def test_additive_contract_dataclasses() -> None:
    outgoing = OutgoingMessage(recipient="r", body="b", message_id="m")
    assert outgoing.sender == ""
    claim = LeaseClaim(
        message_id="m",
        recipient="r",
        owner="o",
        fence=1,
        revision=2,
        attempt=1,
        lease_until_ms=10,
    )
    assert claim.fence == 1
