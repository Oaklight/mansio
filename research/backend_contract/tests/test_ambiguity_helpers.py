"""Pure validation tests for the H3.8 ambiguous-commit/contention study."""

from __future__ import annotations

from copy import deepcopy

import pytest

from research.backend_contract.run_ambiguity_study import (
    _parse_seeds,
    validate_claim_ambiguous_flow,
    validate_contract_suite,
    validate_release_ack_race,
    validate_release_ambiguous_flow,
    validate_successor_lock_flow,
)


def _res(payload: dict) -> dict:
    return {"ok": True, "returncode": 0, "json": payload, "timeout": False}


def _row(
    id_: str,
    status: str,
    *,
    body: str = "payload",
    result=None,
    fence: int = 1,
    attempt: int = 1,
    revision: int = 2,
    owner: str | None = "holder-A",
    lease_until_ms: int | None = 9000,
) -> dict:
    return {
        "id": id_,
        "recipient": "r",
        "body": body,
        "status": status,
        "result": result,
        "fence": fence,
        "attempt": attempt,
        "revision": revision,
        "claim_owner": owner,
        "lease_until_ms": lease_until_ms,
    }


def _stale(**overrides) -> dict:
    out = {
        "ok": True,
        "renew_rejected": True,
        "ack_rejected": True,
        "release_rejected": True,
        "ack_with_messages_rejected": True,
        "renew_error_type": "ContractStale",
        "ack_error_type": "ContractStale",
        "release_error_type": "ContractStale",
        "ack_with_messages_error_type": "ContractStale",
        "successor_rows": [None],
        "row": _row("m", "pending", fence=2, attempt=1, revision=3, owner=None, lease_until_ms=None),
    }
    out.update(overrides)
    return out


def test_contract_suite_counts_and_seeds() -> None:
    sqlite = {"ok": True, "returncode": 0, "stdout": "3 passed, 1 skipped, 4 deselected in 4.2s"}
    postgres = {"ok": True, "returncode": 0, "stdout": "4 passed, 4 deselected in 5.1s"}
    assert validate_contract_suite(sqlite, "sqlite")["ok"] is True
    assert validate_contract_suite(postgres, "postgres")["ok"] is True
    assert validate_contract_suite({**postgres, "stdout": "3 passed, 1 skipped"}, "postgres")["ok"] is False
    assert validate_contract_suite(None, "sqlite")["ok"] is False
    assert _parse_seeds("20261227,20261228") == [20261227, 20261228]
    with pytest.raises(ValueError):
        _parse_seeds("1,1")


def _release_kwargs() -> dict:
    return {
        "claim": _res({"ok": True, "receipt": {"revision": 2, "lease_until_ms": 9000}}),
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "release_committed_before_kill", "pid": 1},
        "status_a": _res({"row": _row("m", "pending", fence=2, attempt=1, revision=3, owner=None, lease_until_ms=None)}),
        "status_b": _res({"row": _row("m", "pending", fence=2, attempt=1, revision=3, owner=None, lease_until_ms=None)}),
        "stale_ops": _res(_stale()),
        "reclaim": _res(
            {
                "ok": True,
                "receipt": {
                    "owner": "reclaim-B",
                    "fence": 3,
                    "attempt": 2,
                    "revision": 4,
                    "lease_until_ms": 15000,
                },
                "row": _row("m", "claimed", fence=3, attempt=2, revision=4, owner="reclaim-B"),
            }
        ),
        "ack": _res({"committed": True}),
        "final_a": _res({"row": _row("m", "acked", result="r", fence=3, attempt=2, revision=5)}),
        "final_b": _res({"row": _row("m", "acked", result="r", fence=3, attempt=2, revision=5)}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_release_ambiguous_flow() -> None:
    kwargs = _release_kwargs()
    assert validate_release_ambiguous_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["marker"] = None
    assert validate_release_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["ack_with_messages_error_type"] = "ContractInvalid"
    assert validate_release_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_release_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["reclaim"]["json"]["receipt"]["fence"] = 2
    assert validate_release_ambiguous_flow(**bad)["ok"] is False


def _claim_kwargs() -> dict:
    return {
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "claim_committed_before_kill", "pid": 1},
        "status_a": _res({"row": _row("m", "claimed", fence=1, attempt=1, revision=2, owner="lost-B", lease_until_ms=9000)}),
        "status_b": _res({"row": _row("m", "claimed", fence=1, attempt=1, revision=2, owner="lost-B", lease_until_ms=9000)}),
        "second_claim": _res({"ok": False, "event": "no_claim"}),
        "ack": _res({"committed": True}),
        "final_a": _res({"row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3, owner="lost-B")}),
        "final_b": _res({"row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3, owner="lost-B")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
        "owner": "lost-B",
        "before_now_ms": 1000,
    }


def test_validate_claim_ambiguous_flow() -> None:
    kwargs = _claim_kwargs()
    assert validate_claim_ambiguous_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["second_claim"]["json"]["event"] = "claimed"
    assert validate_claim_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["status_b"]["json"]["row"]["lease_until_ms"] = 500
    assert validate_claim_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["status_a"]["json"]["row"]["revision"] = 3
    assert validate_claim_ambiguous_flow(**bad)["ok"] is False


def _lock_kwargs() -> dict:
    return {
        "claim": _res({"ok": True, "receipt": {"revision": 2}}),
        "marker": {"event": "successor_lock_held", "backend_pid": 12, "lease_until_ms": 4000},
        "ack_blocked": _res(
            {
                "ok": True,
                "committed": False,
                "rejected": True,
                "error_type": "ContractStale",
                "successor_rows": [None],
                "row": _row("m", "claimed", fence=1, attempt=1, revision=2, owner="lock-owner", lease_until_ms=4000),
            }
        ),
        "holder_exit": {
            "exit_code": 0,
            "stdout": '{"event":"successor_lock_released","waiter_seen":true,"expired_while_holding":true}',
        },
        "reclaim": _res(
            {
                "ok": True,
                "receipt": {
                    "owner": "reclaim-B",
                    "fence": 2,
                    "attempt": 2,
                    "revision": 4,
                    "lease_until_ms": 12000,
                },
                "row": _row("m", "claimed", fence=2, attempt=2, revision=4, owner="reclaim-B"),
            }
        ),
        "ack_recover": _res({"committed": True}),
        "final_a": _res({"row": _row("m", "acked", result="r", fence=2, attempt=2, revision=5)}),
        "final_b": _res({"row": _row("m", "acked", result="r", fence=2, attempt=2, revision=5)}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_successor_lock_flow() -> None:
    kwargs = _lock_kwargs()
    assert validate_successor_lock_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["holder_exit"]["stdout"] = '{"event":"successor_lock_released","waiter_seen":false,"expired_while_holding":true}'
    assert validate_successor_lock_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["ack_blocked"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_successor_lock_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["ack_blocked"]["json"]["error_type"] = "ContractInvalid"
    assert validate_successor_lock_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["holder_exit"]["exit_code"] = None
    assert validate_successor_lock_flow(**bad)["ok"] is False


def _race_kwargs_release_wins() -> dict:
    return {
        "release_res": _res({"ok": True, "released": True, "rejected": False}),
        "ack_res": _res({"ok": True, "committed": False, "rejected": True, "error_type": "ContractStale"}),
        "status_a": _res({"row": _row("m", "pending", body="trigger", fence=2, attempt=1, revision=3, owner=None, lease_until_ms=None)}),
        "status_b": _res({"row": _row("m", "pending", body="trigger", fence=2, attempt=1, revision=3, owner=None, lease_until_ms=None)}),
        "successor_a": _res({"row": None}),
        "successor_b": _res({"row": None}),
        "expected_result": "r",
        "successor_id": "s",
    }


def _race_kwargs_ack_wins() -> dict:
    return {
        "release_res": _res({"ok": True, "released": False, "rejected": True, "error_type": "ContractInvalid"}),
        "ack_res": _res({"ok": True, "committed": True, "rejected": False}),
        "status_a": _res({"row": _row("m", "acked", body="trigger", result="r", fence=1, attempt=1, revision=3, owner="race-A")}),
        "status_b": _res({"row": _row("m", "acked", body="trigger", result="r", fence=1, attempt=1, revision=3, owner="race-A")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_release_ack_race() -> None:
    rel = _race_kwargs_release_wins()
    result = validate_release_ack_race(**rel)
    assert result["ok"] is True and result["winner"] == "release"
    bad = deepcopy(rel)
    bad["ack_res"]["json"]["error_type"] = "ContractInvalid"
    assert validate_release_ack_race(**bad)["ok"] is False
    bad = deepcopy(rel)
    bad["successor_a"] = _res({"row": _row("s", "pending")})
    assert validate_release_ack_race(**bad)["ok"] is False

    ack = _race_kwargs_ack_wins()
    result = validate_release_ack_race(**ack)
    assert result["ok"] is True and result["winner"] == "ack_with_messages"
    bad = deepcopy(ack)
    bad["release_res"]["json"]["error_type"] = "ContractStale"
    assert validate_release_ack_race(**bad)["ok"] is False
    bad = deepcopy(ack)
    bad["status_b"]["json"]["row"]["revision"] = 2
    assert validate_release_ack_race(**bad)["ok"] is False
    bad = deepcopy(ack)
    bad["ack_res"]["json"]["committed"] = True
    bad["release_res"]["json"]["released"] = True
    assert validate_release_ack_race(**bad)["ok"] is False
