"""Pure validation tests for the H3.9 replay/fencing/TCP-cut study."""

from __future__ import annotations

from copy import deepcopy

import pytest

from research.backend_contract.run_replay_study import (
    _parse_seeds,
    validate_ack_replay_flow,
    validate_contract_suite,
    validate_fenced_replay_flow,
    validate_renew_ack_race,
    validate_tcp_cut_flow,
)


def _res(payload: dict, *, ok: bool = True) -> dict:
    return {"ok": ok, "returncode": 0, "json": payload, "timeout": False}


def _row(
    id_: str,
    status: str,
    *,
    body: str = "payload",
    result=None,
    fence: int = 1,
    attempt: int = 1,
    revision: int = 2,
    owner: str | None = "holder",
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


def test_contract_suite_and_seeds() -> None:
    ok = {"ok": True, "returncode": 0, "stdout": "4 passed, 4 deselected in 2.0s"}
    assert validate_contract_suite(ok, "sqlite")["ok"] is True
    assert validate_contract_suite(ok, "postgres")["ok"] is True
    assert validate_contract_suite({**ok, "stdout": "3 passed, 1 skipped"}, "sqlite")["ok"] is False
    assert validate_contract_suite(None, "postgres")["ok"] is False
    assert _parse_seeds("20261230,20261231") == [20261230, 20261231]
    with pytest.raises(ValueError):
        _parse_seeds("1,1")


def _ack_kwargs() -> dict:
    succ = _row("s", "pending", body="next", fence=0, attempt=0, revision=1, owner=None, lease_until_ms=None)
    return {
        "claim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "recipient": "r",
                    "owner": "holder",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 2,
                    "lease_until_ms": 1000,
                },
            }
        ),
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "ack_with_messages_committed_before_kill", "pid": 1},
        "status_after_crash": _res({"row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3)}),
        "replay": _res(
            {
                "ok": True,
                "committed": True,
                "rejected": False,
                "server_now_ms": 2000,
                "row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3),
                "successor_rows": [deepcopy(succ)],
            }
        ),
        "conflicting_replay": _res(
            {
                "ok": True,
                "committed": False,
                "rejected": True,
                "error_type": "ContractConflict",
                "row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3),
                "successor_rows": [deepcopy(succ)],
            }
        ),
        "missing_replay": _res(
            {
                "ok": True,
                "committed": False,
                "rejected": True,
                "error_type": "ContractInvalid",
                "row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3),
                "successor_rows": [None],
            }
        ),
        "stale_release": _res({"ok": True, "released": False, "rejected": True, "error_type": "ContractInvalid"}),
        "stale_renew": _res({"ok": True, "renewed": False, "rejected": True, "error_type": "ContractInvalid"}),
        "status_after_replay": _res({"row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3)}),
        "successor_after_replay": _res({"row": succ}),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_ack_replay_flow() -> None:
    kwargs = _ack_kwargs()
    assert validate_ack_replay_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["replay"]["json"]["server_now_ms"] = 900
    assert validate_ack_replay_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["conflicting_replay"]["json"]["error_type"] = "ContractStale"
    assert validate_ack_replay_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["missing_replay"]["json"]["successor_rows"] = [{"id": "x"}]
    assert validate_ack_replay_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["successor_after_replay"]["json"]["row"]["body"] = "other"
    assert validate_ack_replay_flow(**bad)["ok"] is False


def _fenced_kwargs() -> dict:
    rows = [{"key": "k", "value": "v"}]
    return {
        "claim": _res({"ok": True, "receipt": {"revision": 2}}),
        "crash": {"returncode": 255, "timeout": False, "json": None},
        "marker": {"event": "fenced_committed_before_kill", "pid": 1},
        "journal_after_crash": _res({"rows": deepcopy(rows)}),
        "upsert_replay": _res({"committed": True, "rows": deepcopy(rows)}),
        "plain_replay": _res(
            {
                "committed": False,
                "rejected": True,
                "error_type": "UniqueViolation",
                "rows": deepcopy(rows),
            }
        ),
        "journal_after_replay": _res({"rows": deepcopy(rows)}),
        "ack": _res({"committed": True}),
        "final_row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3),
        "successor_row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None),
        "expected_result": "r",
        "successor_id": "s",
        "key": "k",
        "value": "v",
    }


def test_validate_fenced_replay_flow() -> None:
    kwargs = _fenced_kwargs()
    assert validate_fenced_replay_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["plain_replay"]["json"]["error_type"] = "Other"
    assert validate_fenced_replay_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["journal_after_replay"]["json"]["rows"] = [{"key": "k", "value": "v2"}]
    assert validate_fenced_replay_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["marker"] = None
    assert validate_fenced_replay_flow(**bad)["ok"] is False


def _race_renew_kwargs() -> dict:
    return {
        "renew_res": _res(
            {
                "ok": True,
                "renewed": True,
                "rejected": False,
                "receipt": {"lease_until_ms": 9000},
            }
        ),
        "ack_res": _res(
            {"ok": True, "committed": False, "rejected": True, "error_type": "ContractStale"}
        ),
        "status_after_race": _res(
            {"row": _row("m", "claimed", fence=1, attempt=1, revision=3, lease_until_ms=9000)}
        ),
        "successor_before_recovery": _res({"row": None}),
        "recovered_ack": _res({"committed": True}),
        "final_row": _row("m", "acked", result="r", fence=1, attempt=1, revision=4),
        "final_successor": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None),
        "expected_result": "r",
        "successor_id": "s",
    }


def _race_ack_kwargs() -> dict:
    return {
        "renew_res": _res(
            {"ok": True, "renewed": False, "rejected": True, "error_type": "ContractInvalid"}
        ),
        "ack_res": _res({"ok": True, "committed": True, "rejected": False}),
        "status_after_race": _res(
            {"row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3)}
        ),
        "successor_before_recovery": _res(
            {"row": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None)}
        ),
        "recovered_ack": None,
        "final_row": _row("m", "acked", result="r", fence=1, attempt=1, revision=3),
        "final_successor": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None),
        "expected_result": "r",
        "successor_id": "s",
    }


def test_validate_renew_ack_race() -> None:
    renew = _race_renew_kwargs()
    result = validate_renew_ack_race(**renew)
    assert result["ok"] is True and result["winner"] == "renew"
    bad = deepcopy(renew)
    bad["ack_res"]["json"]["error_type"] = "ContractInvalid"
    assert validate_renew_ack_race(**bad)["ok"] is False
    bad = deepcopy(renew)
    bad["recovered_ack"] = None
    assert validate_renew_ack_race(**bad)["ok"] is False

    ack = _race_ack_kwargs()
    result = validate_renew_ack_race(**ack)
    assert result["ok"] is True and result["winner"] == "ack_with_messages"
    bad = deepcopy(ack)
    bad["renew_res"]["json"]["error_type"] = "ContractStale"
    assert validate_renew_ack_race(**bad)["ok"] is False
    bad = deepcopy(ack)
    bad["ack_res"]["json"]["committed"] = False
    bad["renew_res"]["json"]["renewed"] = True
    assert validate_renew_ack_race(**bad)["ok"] is False


def _tcp_kwargs() -> dict:
    stale = {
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
        "row": _row("m", "claimed", fence=1, attempt=1, revision=2),
    }
    return {
        "claim": _res(
            {
                "ok": True,
                "receipt": {
                    "message_id": "m",
                    "recipient": "r",
                    "owner": "tcp-owner",
                    "fence": 1,
                    "attempt": 1,
                    "revision": 2,
                    "lease_until_ms": 4000,
                },
            }
        ),
        "proxy_marker": {"event": "proxy_ready", "pid": 10},
        "fenced_marker": {"event": "fenced_open", "pid": 11, "backend_pid": 12},
        "proxy_kill": {"kill_ok": True},
        "proxy_exit": {"exit_code": -9},
        "holder_exit": {"exit_code": 0, "stdout": '{"event":"connection_lost","error_type":"OperationalError"}'},
        "journal_after_cut": _res({"rows": []}),
        "status_after_cut": _res({"row": _row("m", "claimed", fence=1, attempt=1, revision=2)}),
        "wait_expired": _res({"ok": True, "server_now_ms": 4200, "lease_until_ms": 4000}),
        "stale_ops": _res(stale),
        "reclaim": _res(
            {
                "ok": True,
                "receipt": {
                    "owner": "reclaim-B",
                    "fence": 2,
                    "attempt": 2,
                    "revision": 4,
                    "lease_until_ms": 15000,
                },
                "row": _row("m", "claimed", fence=2, attempt=2, revision=4, owner="reclaim-B"),
            }
        ),
        "ack_recover": _res({"committed": True}),
        "final_row": _row("m", "acked", result="r", fence=2, attempt=2, revision=5),
        "final_successor": _row("s", "pending", fence=0, attempt=0, revision=1, owner=None),
        "expected_result": "r",
        "successor_id": "s",
        "key": "k",
        "value": "v",
    }


def test_validate_tcp_cut_flow() -> None:
    kwargs = _tcp_kwargs()
    assert validate_tcp_cut_flow(**kwargs)["ok"] is True
    bad = deepcopy(kwargs)
    bad["holder_exit"]["stdout"] = '{"event":"fenced_rejected"}'
    assert validate_tcp_cut_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["journal_after_cut"]["json"]["rows"] = [{"key": "k", "value": "v"}]
    assert validate_tcp_cut_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["stale_ops"]["json"]["successor_rows"] = [{"id": "s"}]
    assert validate_tcp_cut_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["proxy_kill"]["kill_ok"] = False
    assert validate_tcp_cut_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["proxy_exit"]["exit_code"] = 0
    assert validate_tcp_cut_flow(**bad)["ok"] is False
    bad = deepcopy(kwargs)
    bad["wait_expired"]["json"]["server_now_ms"] = 3900
    assert validate_tcp_cut_flow(**bad)["ok"] is False
