"""Runtime-neutral idle-wake conformance for the client-side watcher.

The same observable contract follows from every host: install is idempotent,
one message produces one wake with a normalized payload, the cursor advances
once, a first-arm backlog is skipped, and uninstall reverses the managed
entries.  The fake host here proves the core without a real terminal.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from mansio_client.agent import config, wake, watch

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
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MANSIO_WATCH_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "claude-code-agent")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _TtyStream:
    def isatty(self) -> bool:
        return True

    def read(self) -> str:
        raise AssertionError("a terminal must not be read")


class _State:
    def __init__(self) -> None:
        self.messages: dict[str, list[SimpleNamespace]] = {}
        self.cursors: dict[tuple[str | None, str], str] = {}
        self.saves = 0

    def add(
        self,
        channel: str,
        message_id: str,
        *,
        payload: str = "hello",
        session: str | None = None,
    ) -> None:
        self.messages.setdefault(channel, []).append(
            SimpleNamespace(
                id=message_id,
                sender="claude",
                payload=payload,
                intent="REQUIRES_RESPONSE",
                session=session,
            )
        )


class _FakeClient:
    def __init__(
        self,
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
        *,
        state: _State,
    ) -> None:
        self.url = url
        self.user_id = user_id
        self.token = token
        self.session_id = session_id
        self.state = state

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return sorted(self.state.messages)

    def channel_poll(self, channel: str, *, include_own: bool = False) -> list[SimpleNamespace]:
        key = (self.session_id, channel)
        cursor = self.state.cursors.get(key)
        messages = [
            message
            for message in self.state.messages.get(channel, [])
            if message.session in (None, self.session_id)
            and (cursor is None or message.id > cursor)
        ]
        if messages:
            self.state.cursors[key] = messages[-1].id
            self.state.saves += 1
        if include_own:
            return messages
        return [message for message in messages if message.sender != self.user_id]


def _install(monkeypatch: pytest.MonkeyPatch, state: _State) -> None:
    def factory(
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
    ) -> _FakeClient:
        return _FakeClient(url, user_id, token, session_id, state=state)

    monkeypatch.setattr(watch, "MansioClient", factory)


def _run(
    *,
    channels: list[str] | None,
    clock: _Clock,
    session_id: str,
    timeout: float = 5,
    arm_at_head: bool = False,
) -> int:
    return watch.run(
        poll_format="claude",
        channels=channels,
        token=None,
        timeout=timeout,
        interval=1,
        session_id=session_id,
        arm_at_head=arm_at_head,
        stdin=_TtyStream(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


def test_install_publish_wake_cursor_advance_uninstall(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _State()
    state.add("dm:claude:peer", "m1", payload="take this")
    _install(monkeypatch, state)
    settings: dict = {}
    wake_config = config.WakeHookConfig(
        channels="dm:claude:peer", watch_timeout=10, host_timeout=20
    )
    config.merge_claude_settings(
        settings,
        url="http://localhost:8742",
        user_id="claude-code-agent",
        token=None,
        wake=wake_config,
    )

    stop_groups = settings["hooks"]["Stop"]
    managed = [
        hook for group in stop_groups for hook in group["hooks"] if config.is_mansio_wake_hook(hook)
    ]
    assert len(managed) == 1
    assert managed[0]["asyncRewake"] is True

    clock = _Clock()
    code = _run(channels=["dm:claude:peer"], clock=clock, session_id="session-1")

    assert code == watch.WAKE_EXIT_CODE
    text = capsys.readouterr().err
    assert "#dm:claude:peer id=m1" in text
    assert "intent=REQUIRES_RESPONSE" in text
    assert "take this" in text
    assert "[mansio] session: session-1" in text
    assert state.cursors == {("session-1", "dm:claude:peer"): "m1"}
    assert state.saves == 1

    config.remove_claude_settings(settings)
    assert "mcpServers" not in settings
    assert "hooks" not in settings


def test_one_message_produces_one_wake_and_one_cursor_advance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _State()
    state.add("general", "m1")
    _install(monkeypatch, state)
    clock = _Clock()

    first = _run(channels=["general"], clock=clock, session_id="session-2")
    first_text = capsys.readouterr().err
    assert first == watch.WAKE_EXIT_CODE
    assert first_text.count("id=m1") == 1
    assert state.saves == 1

    clock.now = 0
    second = _run(channels=["general"], clock=clock, session_id="session-2")
    assert second == 0
    assert capsys.readouterr().err == ""
    assert state.saves == 1


def test_first_arm_skips_backlog_and_later_messages_still_wake(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _State()
    state.add("general", "m1", payload="old-1")
    state.add("general", "m2", payload="old-2")
    _install(monkeypatch, state)
    clock = _Clock()

    first = _run(
        channels=["general"],
        clock=clock,
        session_id="session-3",
        timeout=1,
        arm_at_head=True,
    )
    assert first == 0
    assert capsys.readouterr().err == ""
    assert state.cursors == {("session-3", "general"): "m2"}
    assert watch._arm_marker_path("claude-code-agent", "session-3").exists()

    state.add("general", "m3", payload="new")
    clock.now = 0
    second = _run(
        channels=["general"],
        clock=clock,
        session_id="session-3",
        arm_at_head=True,
    )
    text = capsys.readouterr().err
    assert second == watch.WAKE_EXIT_CODE
    assert "id=m3" in text
    assert "old-1" not in text
    assert "old-2" not in text


def test_directed_dm_wakes_only_the_matching_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _State()
    channel = "dm:claude:peer:session-1"
    state.add(channel, "m1", payload="for session one", session="session-1")
    _install(monkeypatch, state)

    other = _run(channels=[channel], clock=_Clock(), session_id="session-2", timeout=1)
    assert other == 0
    assert capsys.readouterr().err == ""
    assert state.cursors == {}

    matching = _run(channels=[channel], clock=_Clock(), session_id="session-1")
    text = capsys.readouterr().err
    assert matching == watch.WAKE_EXIT_CODE
    assert "id=m1" in text
    assert "for session one" in text
    assert "[mansio] session: session-1" in text
    assert state.cursors == {("session-1", channel): "m1"}


def test_runtime_matrix_declares_verified_and_experimental_hosts() -> None:
    assert wake.CAPABILITIES["claude-code"].status == "verified"
    assert wake.CAPABILITIES["codex"].status == "experimental"
    assert wake.CAPABILITIES["opencode"].status == "experimental"
    assert wake.CAPABILITIES["agy"].status == "experimental"
    assert wake.CAPABILITIES["generic"].status == "experimental"
    assert "codex queue" in wake.CAPABILITIES["codex"].summary()
    assert "no per-turn Stop" not in wake.CAPABILITIES["codex"].summary()


def test_managed_stop_hook_survives_json_round_trip() -> None:
    root: dict = {}
    wake_config = config.WakeHookConfig(
        channels="dm:claude:peer", watch_timeout=30, host_timeout=45
    )
    config.merge_claude_settings(root, url="u", user_id="i", token=None, wake=wake_config)
    text = config.dump_json(root)
    reloaded = json.loads(text)

    assert config.is_mansio_wake_hook(reloaded["hooks"]["Stop"][0]["hooks"][0])
    assert reloaded["hooks"]["Stop"][0]["hooks"][0]["timeout"] == 45


def test_host_adapter_only_resolves_identity_and_injects_the_payload() -> None:
    class _Stream:
        def __init__(self) -> None:
            self.text = ""

        def write(self, value: str) -> None:
            self.text += value

    host = wake.host_for("claude")
    stream = _Stream()
    code = host.inject(
        [
            (
                "general",
                SimpleNamespace(
                    id="m1",
                    sender="alice",
                    payload="hello",
                    intent=None,
                ),
            )
        ],
        "session-1",
        stream=stream,
    )

    assert host.name == "claude"
    assert code == wake.WAKE_EXIT_CODE
    assert "#general id=m1" in stream.text
    assert "[mansio] session: session-1" in stream.text
