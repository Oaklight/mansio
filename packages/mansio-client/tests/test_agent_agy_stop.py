"""Tests for the agy ``Stop`` hook handler."""

from __future__ import annotations

import io
import json

import pytest
from mansio_client.agent import agy_stop, cli, config, watch


def _hook_json(**payload: object) -> io.StringIO:
    return io.StringIO(json.dumps(payload))


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "hookEventName": "Stop",
        "conversationId": "conversation-1",
        "executionNum": 0,
        "fullyIdle": True,
        "terminationReason": "NO_TOOL_CALL",
    }
    payload.update(overrides)
    return payload


def test_first_clean_stop_runs_the_watcher_and_continues() -> None:
    seen: dict[str, object] = {}
    out = io.StringIO()
    err = io.StringIO()

    def watcher(**kwargs: object) -> int:
        seen.update(kwargs)
        stderr = kwargs["stderr"]
        assert isinstance(stderr, io.StringIO)
        stderr.write("[mansio] wake block\n")
        return watch.WAKE_EXIT_CODE

    code = agy_stop.run(
        stdin=_hook_json(**_payload()),
        stdout=out,
        stderr=err,
        watcher=watcher,
        channels=["project:example/coordination"],
        arm_at_head=True,
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {
        "decision": "continue",
        "reason": "[mansio] wake block\n",
    }
    assert err.getvalue() == ""
    assert seen["poll_format"] == "plain"
    assert seen["runtime"] == "agy"
    assert seen["channels"] == ["project:example/coordination"]
    assert seen["token"] is None
    assert seen["timeout"] == config.AGY_STOP_WAKE_TIMEOUT_SECONDS
    assert seen["interval"] == watch.DEFAULT_INTERVAL_SECONDS
    assert seen["session_id"] == "conversation-1"
    assert seen["arm_at_head"] is True


@pytest.mark.parametrize(
    "payload",
    [
        _payload(executionNum=1),
        _payload(fullyIdle=False),
        _payload(terminationReason="MAX_TOKENS"),
        _payload(hookEventName="SessionStart"),
        _payload(conversationId=None),
        _payload(conversationId=""),
    ],
)
def test_guard_skips_non_first_or_non_clean_stops(payload: dict[str, object]) -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WAKE_EXIT_CODE

    out = io.StringIO()
    code = agy_stop.run(
        stdin=_hook_json(**payload), stdout=out, stderr=io.StringIO(), watcher=watcher
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {}
    assert called is False


def test_invalid_conversation_id_is_a_visible_no_op() -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WAKE_EXIT_CODE

    out = io.StringIO()
    err = io.StringIO()
    code = agy_stop.run(
        stdin=_hook_json(**_payload(conversationId="bad id")),
        stdout=out,
        stderr=err,
        watcher=watcher,
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {}
    assert called is False
    assert "invalid conversationId" in err.getvalue()


def test_malformed_payload_is_a_no_op() -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WAKE_EXIT_CODE

    out = io.StringIO()
    assert (
        agy_stop.run(
            stdin=io.StringIO("not json"), stdout=out, stderr=io.StringIO(), watcher=watcher
        )
        == 0
    )
    assert json.loads(out.getvalue()) == {}
    assert called is False


def test_timeout_env_overrides_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def watcher(**kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setenv("MANSIO_WAKE_TIMEOUT", "7.5")
    agy_stop.run(
        stdin=_hook_json(**_payload()), stdout=io.StringIO(), stderr=io.StringIO(), watcher=watcher
    )

    assert seen["timeout"] == 7.5


@pytest.mark.parametrize("value", ["not-a-number", "0", "-1"])
def test_invalid_timeout_is_a_visible_no_op(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return 0

    monkeypatch.setenv("MANSIO_WAKE_TIMEOUT", value)
    out = io.StringIO()
    err = io.StringIO()
    code = agy_stop.run(stdin=_hook_json(**_payload()), stdout=out, stderr=err, watcher=watcher)

    assert code == 0
    assert json.loads(out.getvalue()) == {}
    assert called is False
    assert "MANSIO_WAKE_TIMEOUT" in err.getvalue()


def test_timeout_exit_does_not_continue() -> None:
    out = io.StringIO()
    code = agy_stop.run(
        stdin=_hook_json(**_payload()),
        stdout=out,
        stderr=io.StringIO(),
        watcher=lambda **kwargs: 0,
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {}


def test_exit_2_without_a_wake_block_does_not_continue() -> None:
    out = io.StringIO()
    code = agy_stop.run(
        stdin=_hook_json(**_payload()),
        stdout=out,
        stderr=io.StringIO(),
        watcher=lambda **kwargs: watch.WAKE_EXIT_CODE,
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {}


def test_watcher_failure_is_visible_but_fail_open() -> None:
    out = io.StringIO()
    err = io.StringIO()
    code = agy_stop.run(
        stdin=_hook_json(**_payload()),
        stdout=out,
        stderr=err,
        watcher=lambda **kwargs: 1,
    )

    assert code == 0
    assert json.loads(out.getvalue()) == {}
    assert "watcher exited 1" in err.getvalue()


def test_watcher_exception_is_visible_but_fail_open() -> None:
    def watcher(**kwargs: object) -> int:
        raise RuntimeError("boom")

    out = io.StringIO()
    err = io.StringIO()
    code = agy_stop.run(stdin=_hook_json(**_payload()), stdout=out, stderr=err, watcher=watcher)

    assert code == 0
    assert json.loads(out.getvalue()) == {}
    assert "watcher failed: boom" in err.getvalue()


def test_cli_wires_the_hidden_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(**kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(agy_stop, "run", fake_run)
    cli.main(
        [
            "agy-stop-hook",
            "--timeout",
            "12",
            "--channels",
            "project:example/coordination,project:example/tasks",
            "--arm-at-head",
        ]
    )

    assert seen == {
        "timeout": 12.0,
        "channels": ["project:example/coordination", "project:example/tasks"],
        "arm_at_head": True,
    }
