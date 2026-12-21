"""Pure validation tests for the H3.7 lease/supersession study orchestration."""

from __future__ import annotations

from copy import deepcopy

import pytest

from research.backend_contract.run_lease_study import (
    _parse_seeds,
    validate_claim_specific_race,
    validate_contract_suite,
    validate_renew_ambiguous_flow,
    validate_renew_flow,
    validate_supersede_ambiguous_flow,
    validate_supersede_flow,
    validate_takeover_flow,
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
    lease_until_ms: int | None = 5000,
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
        "row": _row("m", "claimed", revision=3, fence=1),
    }
    out.update(overrides)
    return out


def test_contract_suite_validation_and_seeds() -> None:
    ok = {"ok": True, "returncode": 0, "stdout": "......\n6 passed in 1s"}
    assert validate_contract_suite(ok)["ok"] is True
    assert validate_contract_suite({**ok, "stdout": "5 passed"})["ok"] is False
    assert validate_contract_suite(None)["ok"] is False
    assert _parse_seeds("1,2,3") == [1, 2, 3]
    with pytest.raises(ValueError):
        _parse_seeds("1,1")
    with pytest.raises(ValueError):
        _parse_seeds("")


def test_validate_claim_specific_race() -> None:
    def host_res(prefix: str, winner: str | None) -> dict:
        results = []
        for i in range(8):
            owner = f"{prefix}-{i}"
            claimed = owner == winner
            results.append(
                {
                    "owner": owner,
                    "claimed": claimed,
                    "claim": (
                        {
                            "message_id": "target",
                            "owner": owner,
                            "fence": 1,
                            "attempt": 1,
                            "revision": 2,
                            "lease_until_ms": 5000,
                        }
                        if claimed
                        else None
                    ),
                    **({"ack_ok": True} if claimed else {}),
                }
            )
        return _res(
            {
                "ok": True,
                "claimers": 8,
                "results": results,
                "errors": [],
            }
        )

    kwargs = {
        "res_a": host_res("A", "A-0"),
        "res_b": host_res("B", None),
        "target_a": _res({"row": _row("target", "acked", result="winner:A-0", revision=3)}),
        "target_b": _res({"row": _row("target", "acked", result="winner:A-0", revision=3)}),
        "decoy_a": _res(
            {"row": _row("decoy", "pending", body="decoy", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}
        ),
        "decoy_b": _res(
            {"row": _row("decoy", "pending", body="decoy", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}
        ),
    }
    result = validate_claim_specific_race(**kwargs)
    assert result["ok"] is True, result["errors"]
    bad = deepcopy(kwargs)
    bad["res_b"]["json"]["results"][0].update({"claimed": True, "claim": {"fence": 1, "attempt": 1, "revision": 2}, "ack_ok": True})
    assert validate_claim_specific_race(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["decoy_b"]["json"]["row"]["body"] = "changed"
    assert validate_claim_specific_race(**bad)["ok"] is False


def _renew_kwargs() -> dict:
    return {
        "claim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "recipient": "r",
                    "owner": "holder-A",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 2,
                    "lease_until_ms": 4000,
                },
            }
        ),
        "renew": _res(
            {
                "ok": True,
                "renewed": True,
                "rejected": False,
                "receipt": {
                    "message_id": "m",
                    "recipient": "r",
                    "owner": "holder-A",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 3,
                    "lease_until_ms": 9000,
                },
            }
        ),
        "status_a": _res({"row": _row("m", "claimed", revision=3, lease_until_ms=9000)}),
        "status_b": _res({"row": _row("m", "claimed", revision=3, lease_until_ms=9000)}),
        "stale_ops": _res(_stale()),
        "ack": _res({"ok": True, "committed": True, "rejected": False}),
        "final_a": _res({"row": _row("m", "acked", result="r", revision=4)}),
        "final_b": _res({"row": _row("m", "acked", result="r", revision=4)}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_renew_flow() -> None:
    kwargs = _renew_kwargs()
    assert validate_renew_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["renew"]["json"]["receipt"]["lease_until_ms"] = 3000
    assert validate_renew_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["ack_rejected"] = False
    assert validate_renew_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_renew_flow(**bad)["ok"] is False


def _takeover_kwargs() -> dict:
    return {
        "claim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "owner": "same-agent",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 2,
                    "lease_until_ms": 1200,
                },
            }
        ),
        "reclaim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "owner": "same-agent",
                    "fence": 2,
                    "attempt": 2,
                    "revision": 4,
                    "lease_until_ms": 6000,
                },
            }
        ),
        "stale_ops": _res(
            _stale(
                row=_row(
                    "m",
                    "claimed",
                    fence=2,
                    attempt=2,
                    revision=4,
                    owner="same-agent",
                )
            )
        ),
        "renew": _res(
            {
                "ok": True,
                "renewed": True,
                "rejected": False,
                "receipt": {
                    "message_id": "m",
                    "owner": "same-agent",
                    "fence": 2,
                    "attempt": 2,
                    "revision": 5,
                    "lease_until_ms": 11000,
                },
            }
        ),
        "observed_b": _res(
            {
                "row": _row(
                    "m",
                    "claimed",
                    fence=2,
                    attempt=2,
                    revision=5,
                    owner="same-agent",
                    lease_until_ms=11000,
                )
            }
        ),
        "ack": _res({"ok": True, "committed": True}),
        "final_a": _res({"row": _row("m", "acked", result="r", revision=6, fence=2, attempt=2)}),
        "final_b": _res({"row": _row("m", "acked", result="r", revision=6, fence=2, attempt=2)}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_takeover_flow() -> None:
    kwargs = _takeover_kwargs()
    assert validate_takeover_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["observed_b"]["json"]["row"]["revision"] = 4
    assert validate_takeover_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["renew_error_type"] = "ContractInvalid"
    assert validate_takeover_flow(**bad)["ok"] is False


def _renew_ambiguous_kwargs() -> dict:
    return {
        "claim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "owner": "unc-A",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 2,
                    "lease_until_ms": 4000,
                },
            }
        ),
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "renew_committed_before_kill", "pid": 1},
        "status_a": _res({"row": _row("m", "claimed", revision=3, owner="unc-A", lease_until_ms=9000)}),
        "status_b": _res({"row": _row("m", "claimed", revision=3, owner="unc-A", lease_until_ms=9000)}),
        "retry": _res(
            {
                "ok": True,
                "rejected": True,
                "error_type": "ContractStale",
                "row": _row("m", "claimed", revision=3, owner="unc-A", lease_until_ms=9000),
            }
        ),
        "ack": _res({"ok": True, "committed": True}),
        "final_a": _res({"row": _row("m", "acked", result="r", revision=4, owner="unc-A")}),
        "final_b": _res({"row": _row("m", "acked", result="r", revision=4, owner="unc-A")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_renew_ambiguous_flow() -> None:
    kwargs = _renew_ambiguous_kwargs()
    assert validate_renew_ambiguous_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["marker"] = None
    assert validate_renew_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["retry"]["json"]["error_type"] = "ContractInvalid"
    assert validate_renew_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["retry"]["json"]["row"]["revision"] = 4
    assert validate_renew_ambiguous_flow(**bad)["ok"] is False


def _supersede_kwargs() -> dict:
    return {
        "claim": _res({"ok": True, "receipt": {"revision": 2}}),
        "wrong_revision": _res(
            {
                "ok": True,
                "rejected": True,
                "error_type": "ContractStale",
                "row": _row("m", "claimed", body="v1", revision=2, owner="holder-A"),
            }
        ),
        "supersede": _res(
            {
                "ok": True,
                "superseded": True,
                "rejected": False,
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=2,
                    attempt=0,
                    revision=3,
                    owner=None,
                    lease_until_ms=None,
                ),
            }
        ),
        "status_a": _res(
            {
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=2,
                    attempt=0,
                    revision=3,
                    owner=None,
                    lease_until_ms=None,
                )
            }
        ),
        "status_b": _res(
            {
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=2,
                    attempt=0,
                    revision=3,
                    owner=None,
                    lease_until_ms=None,
                )
            }
        ),
        "stale_ops": _res(
            _stale(
                row=_row(
                    "m",
                    "pending",
                    body="v2",
                    fence=2,
                    attempt=0,
                    revision=3,
                    owner=None,
                    lease_until_ms=None,
                )
            )
        ),
        "claim_specific": _res(
            {
                "ok": True,
                "claimed": True,
                "receipt": {
                    "message_id": "m",
                    "owner": "holder-B",
                    "fence": 3,
                    "attempt": 1,
                    "revision": 4,
                    "lease_until_ms": 8000,
                },
                "row": _row("m", "claimed", body="v2", fence=3, attempt=1, revision=4, owner="holder-B"),
            }
        ),
        "ack": _res({"ok": True, "committed": True}),
        "final_a": _res({"row": _row("m", "acked", body="v2", result="r", fence=3, attempt=1, revision=5, owner="holder-B")}),
        "final_b": _res({"row": _row("m", "acked", body="v2", result="r", fence=3, attempt=1, revision=5, owner="holder-B")}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_body": "v2",
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_supersede_flow() -> None:
    kwargs = _supersede_kwargs()
    assert validate_supersede_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["wrong_revision"]["json"]["row"]["body"] = "v2"
    assert validate_supersede_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_supersede_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["claim_specific"]["json"]["row"]["body"] = "v1"
    assert validate_supersede_flow(**bad)["ok"] is False


def _supersede_ambiguous_kwargs() -> dict:
    return {
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "supersede_committed_before_kill", "pid": 1},
        "status_a": _res(
            {
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=1,
                    attempt=0,
                    revision=2,
                    owner=None,
                    lease_until_ms=None,
                )
            }
        ),
        "status_b": _res(
            {
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=1,
                    attempt=0,
                    revision=2,
                    owner=None,
                    lease_until_ms=None,
                )
            }
        ),
        "retry": _res(
            {
                "ok": True,
                "rejected": True,
                "error_type": "ContractStale",
                "row": _row(
                    "m",
                    "pending",
                    body="v2",
                    fence=1,
                    attempt=0,
                    revision=2,
                    owner=None,
                    lease_until_ms=None,
                ),
            }
        ),
        "claim_specific": _res(
            {
                "ok": True,
                "claimed": True,
                "receipt": {"fence": 2, "attempt": 1, "revision": 3},
            }
        ),
        "ack": _res({"ok": True, "committed": True}),
        "final_a": _res({"row": _row("m", "acked", body="v2", result="r", revision=4)}),
        "final_b": _res({"row": _row("m", "acked", body="v2", result="r", revision=4)}),
        "successor_a": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "successor_b": _res({"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)}),
        "expected_body": "v2",
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_supersede_ambiguous_flow() -> None:
    kwargs = _supersede_ambiguous_kwargs()
    assert validate_supersede_ambiguous_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["retry"]["json"]["rejected"] = False
    assert validate_supersede_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["status_a"]["json"]["row"]["body"] = "v1"
    assert validate_supersede_ambiguous_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["crash"]["returncode"] = 0
    assert validate_supersede_ambiguous_flow(**bad)["ok"] is False
