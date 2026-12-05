"""Tests for the ``mansio-agent watch`` asyncRewake command."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mansio_client.agent import cli, watch
from mansio_client.delivery import AgentDelivery

_ENV_NAMES = (
    "MANSIO_URL",
    "MANSIO_USER_ID",
    "MANSIO_TOKEN",
    "MANSIO_SESSION_ID",
    "MANSIO_CHANNELS",
    "MANSIO_WATCH_LOCK_DIR",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MANSIO_WATCH_LOCK_DIR", str(tmp_path / "locks"))


def test_lock_dir_falls_back_to_private_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("MANSIO_WATCH_LOCK_DIR", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert watch._lock_dir() == tmp_path / "state" / "mansio" / "watch"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _FakeClient:
    def __init__(
        self,
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
    ) -> None:
        self.url = url
        self.user_id = user_id
        self.token = token
        self.session_id = session_id
        self.polled: list[str] = []
        self.cycles: dict[str, list[list[SimpleNamespace]]] = {}

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return ["general", "_system:agents"]

    def channel_poll(self, channel: str, *, include_own: bool = False) -> list[SimpleNamespace]:
        self.polled.append(channel)
        script = self.cycles.get(channel, [])
        return script.pop(0) if script else []


class _TtyStream:
    def isatty(self) -> bool:
        return True

    def read(self) -> str:
        raise AssertionError("a terminal must not be read")


def _connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "watch-agent")


def _fake_client(
    monkeypatch: pytest.MonkeyPatch,
    cycles: dict[str, list[list[SimpleNamespace]]],
) -> list[_FakeClient]:
    made: list[_FakeClient] = []

    class _RecordingClient(_FakeClient):
        def __init__(
            self,
            url: str,
            user_id: str,
            token: str | None = None,
            session_id: str | None = None,
        ) -> None:
            super().__init__(url, user_id, token, session_id)
            self.cycles = cycles
            made.append(self)

    monkeypatch.setattr(watch, "MansioClient", _RecordingClient)
    return made


def _message(
    message_id: str,
    *,
    sender: str = "alice",
    payload: str = "hello",
    intent: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(id=message_id, sender=sender, payload=payload, intent=intent)


def test_run_wakes_with_sanitized_context(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    monkeypatch.setenv("MANSIO_TOKEN", "super-secret-token")
    clock = _Clock()
    message = _message("m1", payload="hello\x1b[31m")
    made = _fake_client(monkeypatch, {"general": [[], [message]]})

    code = watch.run(
        poll_format="claude",
        channels=None,
        token=None,
        timeout=5,
        interval=1,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    captured = capsys.readouterr()
    assert code == watch.WAKE_EXIT_CODE
    assert "Wakeup: 1 new message" in captured.err
    assert "id=m1" in captured.err
    assert "alice: hello\\x001b[31m" in captured.err
    assert "\x1b" not in captured.err
    assert "watch-agent" not in captured.err
    assert "super-secret-token" not in captured.err
    assert made[0].polled == ["general", "general"]
    assert captured.out == ""


def test_run_returns_zero_on_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    clock = _Clock()
    made = _fake_client(monkeypatch, {"general": []})

    code = watch.run(
        poll_format="plain",
        channels=["general"],
        token=None,
        timeout=2,
        interval=1,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert code == 0
    assert capsys.readouterr().err == ""
    assert made[0].polled == ["general", "general", "general"]


def test_multiple_channels_are_consumed_in_one_cycle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    clock = _Clock()
    made = _fake_client(
        monkeypatch,
        {"alpha": [[], [_message("a1")]], "beta": [[], [_message("b1")]]},
    )

    code = watch.run(
        poll_format="plain",
        channels=["alpha", "beta"],
        token=None,
        timeout=5,
        interval=1,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert code == 2
    assert made[0].polled[-2:] == ["alpha", "beta"]
    text = capsys.readouterr().err
    assert "#alpha id=a1" in text
    assert "#beta id=b1" in text


def test_discovered_channels_skip_system(monkeypatch: pytest.MonkeyPatch) -> None:
    _connection(monkeypatch)
    clock = _Clock()
    made = _fake_client(monkeypatch, {"general": [[_message("m1")]]})

    code = watch.run(
        poll_format="plain",
        channels=None,
        token=None,
        timeout=5,
        interval=1,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert code == 2
    assert "_system:agents" not in made[0].polled
    assert "general" in made[0].polled


def test_one_live_watcher_per_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    monkeypatch.setenv("MANSIO_SESSION_ID", "session-1")
    made = _fake_client(monkeypatch, {"general": []})

    with watch.watcher_lock("watch-agent", "session-1") as acquired:
        assert acquired
        code = watch.run(
            poll_format="plain",
            channels=["general"],
            token=None,
            timeout=5,
            stdin=_TtyStream(),
        )

    assert code == watch.WATCHER_BUSY_EXIT_CODE
    assert made == []
    assert "another watcher already owns" in capsys.readouterr().err


def test_explicit_session_wins_without_reading_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _TtyStream()
    assert (
        watch.resolve_watch_session("claude", explicit="explicit-session", stdin=stream)
        == "explicit-session"
    )


def test_hook_session_is_used_when_no_explicit_session(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _PayloadStream(json.dumps({"session_id": "hook-session"}))
    assert watch.resolve_watch_session("claude", stdin=stream) == "hook-session"
    assert stream.reads == 1


class _PayloadStream:
    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.reads = 0

    def isatty(self) -> bool:
        return False

    def read(self) -> str:
        self.reads += 1
        return self.payload


def test_wakeup_output_includes_intent_and_session() -> None:
    text = watch.format_wakeup(
        [("coordination", _message("m1", intent="REQUIRES_RESPONSE"))],
        "session-1",
    )
    assert "intent=REQUIRES_RESPONSE" in text
    assert "[mansio] session: session-1" in text


def test_format_wakeup_caps_large_payloads() -> None:
    message = _message("m1", payload="x" * (watch.MAX_MESSAGE_CHARS + 5))
    text = watch.format_wakeup([("general", message)])
    assert "…[truncated]" in text
    assert len(text) < watch.MAX_MESSAGE_CHARS + 500


def test_invalid_timeout_and_interval_fail_without_a_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    made = _fake_client(monkeypatch, {})

    assert watch.run(poll_format="plain", channels=None, token=None, timeout=-1) == 1
    assert watch.run(poll_format="plain", channels=None, token=None, interval=0) == 1
    assert made == []
    errors = capsys.readouterr().err
    assert "timeout must be non-negative" in errors
    assert "interval must be positive" in errors


def test_missing_connection_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert watch.run(poll_format="plain", channels=None, token=None, cwd=tmp_path) == 1
    assert "MANSIO_URL and MANSIO_USER_ID" in capsys.readouterr().err


def test_cli_exits_with_wake_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "run", lambda **kwargs: watch.WAKE_EXIT_CODE)

    with pytest.raises(SystemExit) as exc:
        cli.main(["watch", "--channels", "general", "--timeout", "1", "--format", "claude"])

    assert exc.value.code == watch.WAKE_EXIT_CODE


def test_wait_for_messages_uses_agent_delivery_cursor() -> None:
    client = _FakeClient("http://x", "agent-1")
    client.cycles = {"general": [[], [_message("m1")]]}
    clock = _Clock()

    found = watch.wait_for_messages(
        AgentDelivery(client),
        ["general"],
        timeout=5,
        interval=1,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert [message.id for _, message in found] == ["m1"]
    assert client.polled == ["general", "general"]


class _CursorState:
    def __init__(self, messages: dict[str, list[SimpleNamespace]]) -> None:
        self.messages = messages
        self.cursors: dict[str, str] = {}
        self.saves = 0


class _CursorClient:
    """A fake client that persists cursors across watcher invocations."""

    def __init__(
        self,
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
        *,
        state: _CursorState,
    ) -> None:
        self.url = url
        self.user_id = user_id
        self.token = token
        self.session_id = session_id
        self.state = state

    def __enter__(self) -> _CursorClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return sorted(self.state.messages)

    def channel_poll(self, channel: str, *, include_own: bool = False) -> list[SimpleNamespace]:
        cursor = self.state.cursors.get(channel)
        messages = [
            message
            for message in self.state.messages.get(channel, [])
            if cursor is None or message.id > cursor
        ]
        if messages:
            self.state.cursors[channel] = messages[-1].id
            self.state.saves += 1
        if include_own:
            return messages
        return [message for message in messages if message.sender != self.user_id]


def _cursor_client(monkeypatch: pytest.MonkeyPatch, state: _CursorState) -> None:
    def factory(
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
    ) -> _CursorClient:
        return _CursorClient(url, user_id, token, session_id, state=state)

    monkeypatch.setattr(watch, "MansioClient", factory)


def test_arm_at_head_skips_backlog_and_wakes_on_a_new_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    state = _CursorState({"general": [_message("m1"), _message("m2")]})
    _cursor_client(monkeypatch, state)
    clock = _Clock()

    first = watch.run(
        poll_format="plain",
        channels=["general"],
        token=None,
        timeout=1,
        interval=1,
        session_id="session-arm",
        arm_at_head=True,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert first == 0
    assert capsys.readouterr().err == ""
    assert state.cursors == {"general": "m2"}
    assert watch._arm_marker_path("watch-agent", "session-arm").exists()

    state.messages["general"].append(_message("m3", payload="new"))
    clock.now = 0

    second = watch.run(
        poll_format="plain",
        channels=["general"],
        token=None,
        timeout=5,
        interval=1,
        session_id="session-arm",
        arm_at_head=True,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert second == watch.WAKE_EXIT_CODE
    text = capsys.readouterr().err
    assert "id=m3" in text
    assert "m1" not in text
    assert "m2" not in text
    assert state.cursors == {"general": "m3"}


def test_arm_at_head_drain_counts_against_the_watch_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _connection(monkeypatch)
    clock = _Clock()
    made = _fake_client(monkeypatch, {"general": []})

    def slow_skip(delivery, channels, *, stderr=None) -> bool:
        clock.now += 5
        return True

    monkeypatch.setattr(watch, "skip_backlog", slow_skip)

    code = watch.run(
        poll_format="plain",
        channels=["general"],
        token=None,
        timeout=5,
        interval=1,
        session_id="session-budget",
        arm_at_head=True,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert code == 0
    assert capsys.readouterr().err == ""
    assert made[0].polled == []


def test_arm_at_head_marker_is_written_only_after_a_clean_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connection(monkeypatch)
    state = _CursorState({"general": [_message("m1")]})
    _cursor_client(monkeypatch, state)
    marker = watch._arm_marker_path("watch-agent", "session-fail")
    marker.parent.mkdir(parents=True, exist_ok=True)

    def failing_poll(channel: str, *, include_own: bool = False) -> list[SimpleNamespace]:
        raise RuntimeError("backend down")

    client = _CursorClient("http://x", "watch-agent", state=state)
    client.channel_poll = failing_poll  # type: ignore[method-assign]

    assert not watch.skip_backlog(AgentDelivery(client), ["general"], stderr=io.StringIO())
    assert not marker.exists()


def test_skip_backlog_reports_a_channel_error_once(capsys: pytest.CaptureFixture[str]) -> None:
    class _Broken:
        def channel_poll(self, channel: str, *, include_own: bool = False) -> list[SimpleNamespace]:
            raise RuntimeError("backend down")

    assert not watch.skip_backlog(AgentDelivery(_Broken()), ["general", "general"])
    err = capsys.readouterr().err
    assert err.count("cannot arm general") == 1
    assert "backend down" in err
