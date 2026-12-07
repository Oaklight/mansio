"""Executable conformance tests for the runtime-neutral idle-wake contract.

The contract under test is the process boundary a host adapter sees:

* ``mansio-agent install`` writes one managed ``Stop`` hook with
  ``asyncRewake`` and is idempotent; uninstall removes only that marker.
* A wake is one normalized, escaped payload on stderr plus exit code 2.
* A directed DM wakes only the session that can read it.
* One pull advances one cursor and produces one wake per message.
* The first ``--arm-at-head`` consumes the backlog without emitting it.
* A busy or unmanaged host is a visible failure, not a silent success.
* Wake latency is bounded by the configured interval and timeout.
* A thin fake-host adapter can inject the wake without a real terminal.

The fake host only translates exit code plus stderr into a wake.  It does not
reimplement the watcher's cursor, lock, or payload logic.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from mansio_client.agent import config, runtimes, wake, watch
from mansio_client.agent.cli import main
from mansio_client.subscriptions import PollBatch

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
    monkeypatch.chdir(tmp_path)


@dataclass
class _Message:
    id: str
    sender: str = "alice"
    payload: str = "hello"
    intent: str | None = None


@dataclass
class _FakeServer:
    """Minimal session-aware server used by the conformance suite."""

    channels: dict[str, list[_Message]]
    cursors: dict[tuple[str, str], int] = field(default_factory=dict)
    polls: list[tuple[str, str]] = field(default_factory=list)
    cursor_history: list[tuple[str, str, str]] = field(default_factory=list)
    arrivals: dict[str, list[list[_Message]]] = field(default_factory=dict)

    def readable(self, channel: str, session_id: str | None) -> bool:
        if channel.startswith("dm:"):
            parts = channel.split(":")
            return len(parts) == 3 or (len(parts) == 4 and parts[3] == (session_id or ""))
        return not channel.startswith("_system:")

    def client(
        self,
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: str | None = None,
    ) -> _FakeClient:
        return _FakeClient(self, session_id)

    def poll(self, session_id: str | None, channel: str) -> list[_Message]:
        self.polls.append((session_id or "", channel))
        if not self.readable(channel, session_id):
            return []

        scheduled = self.arrivals.get(channel)
        if scheduled:
            incoming = scheduled.pop(0)
            if incoming:
                self.channels.setdefault(channel, []).extend(incoming)

        messages = self.channels.get(channel, [])
        key = (session_id or "", channel)
        start = self.cursors.get(key, -1) + 1
        batch = messages[start:]
        if batch:
            self.cursors[key] = len(messages) - 1
            self.cursor_history.append((session_id or "", channel, batch[-1].id))
        return batch


class _FakeClient:
    def __init__(self, server: _FakeServer, session_id: str | None) -> None:
        self.server = server
        self.session_id = session_id
        self.polled: list[str] = []

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return list(self.server.channels)

    def channel_poll(self, channel: str, *, include_own: bool = False) -> list[_Message]:
        self.polled.append(channel)
        return self.server.poll(self.session_id, channel)

    def channel_poll_batch(
        self, channel: str, *, include_own: bool = False, **_: object
    ) -> PollBatch:
        messages = self.channel_poll(channel, include_own=include_own)
        next_position = messages[-1].id if messages else ""
        return PollBatch(messages=messages, truncated=False, next_position=next_position)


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


class _WriteStream:
    def __init__(self) -> None:
        self.text = ""

    def write(self, value: str) -> None:
        self.text += value


class HostFailure(RuntimeError):
    """The host refused or could not accept a watcher result."""


class FakeHost:
    """Thin host adapter: exit 2 injects one wake, other failures surface."""

    def __init__(self) -> None:
        self.wakes: list[str] = []

    def deliver(self, returncode: int, stderr: str) -> bool:
        if returncode == watch.WAKE_EXIT_CODE:
            self.wakes.append(stderr)
            return True
        if returncode == 0:
            return False
        raise HostFailure(f"watcher exited {returncode}: {stderr.strip()}")


def _run_watcher(
    monkeypatch: pytest.MonkeyPatch,
    server: _FakeServer,
    *,
    session_id: str,
    channels: list[str],
    timeout: float = 1,
    interval: float = 1,
    arm_at_head: bool = False,
) -> tuple[int, str, _Clock]:
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "conformance-agent")
    monkeypatch.setattr(watch, "MansioClient", server.client)
    clock = _Clock()
    stderr = io.StringIO()
    code = watch.run(
        poll_format="plain",
        channels=channels,
        token=None,
        timeout=timeout,
        interval=interval,
        session_id=session_id,
        arm_at_head=arm_at_head,
        stdin=_TtyStream(),
        stderr=stderr,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return code, stderr.getvalue(), clock


def _install_wake(channels: str = "dm:claude:peer", timeout: str = "86390") -> None:
    main(
        [
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "wake-demo-1",
            "--wake-channels",
            channels,
            "--wake-timeout",
            timeout,
        ]
    )


def test_managed_marker_recognizes_exec_and_string_forms() -> None:
    exec_form = {"command": "mansio-agent", "args": ["watch", "--format", "claude"]}
    string_form = {"command": "mansio-agent watch --format claude"}
    poll_form = {"command": "mansio-agent", "args": ["poll", "--format", "claude"]}
    other_form = {"command": "other-agent", "args": ["watch"]}

    assert config.is_mansio_wake_hook(exec_form)
    assert config.is_mansio_wake_hook(string_form)
    assert not config.is_mansio_wake_hook(poll_form)
    assert not config.is_mansio_wake_hook(other_form)


def test_wake_install_is_idempotent_and_managed(tmp_path: Path) -> None:
    _install_wake()
    path = tmp_path / ".claude" / "settings.json"
    before = path.read_text(encoding="utf-8")

    _install_wake()

    assert path.read_text(encoding="utf-8") == before
    assert not path.with_name("settings.json.bak").exists()
    data = json.loads(before)
    hooks = [hook for group in data["hooks"]["Stop"] for hook in group["hooks"]]
    managed = [hook for hook in hooks if config.is_mansio_wake_hook(hook)]
    assert len(managed) == 1
    hook = managed[0]
    assert hook["command"] == "mansio-agent"
    assert hook["args"] == [
        "watch",
        "--format",
        "claude",
        "--channels",
        "dm:claude:peer",
        "--timeout",
        "86390",
        "--arm-at-head",
    ]
    assert hook["asyncRewake"] is True
    assert hook["timeout"] == 86400
    assert "MANSIO_TOKEN" not in " ".join(hook["args"])
    assert runtimes.has_wake_hook(runtimes.RUNTIMES["claude-code"], "project")


def test_wake_uninstall_removes_only_the_managed_hook(tmp_path: Path) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {"hooks": [{"type": "command", "command": "other-agent"}]},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    _install_wake()

    main(["uninstall", "claude-code"])

    data = json.loads(path.read_text(encoding="utf-8"))
    remaining = [hook for group in data["hooks"]["Stop"] for hook in group["hooks"]]
    assert remaining == [{"type": "command", "command": "other-agent"}]
    assert not runtimes.has_wake_hook(runtimes.RUNTIMES["claude-code"], "project")

    before = path.read_text(encoding="utf-8")
    main(["uninstall", "claude-code"])
    assert path.read_text(encoding="utf-8") == before


def test_codex_install_writes_the_stop_hook_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(
        [
            "install",
            "codex",
            "--url",
            "http://x",
            "--id",
            "codex-demo-1",
        ]
    )

    assert "opt-in" not in capsys.readouterr().err
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert "Stop" in hooks.get("hooks", {})
    assert runtimes.has_wake_hook(runtimes.RUNTIMES["codex"], "project")


def test_install_publish_wake_cursor_advance_uninstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeServer(
        {"dm:claude:peer": [_Message("m1", payload="take this", intent="REQUIRES_RESPONSE")]}
    )
    settings: dict = {}
    wake_config = config.WakeHookConfig(
        channels="dm:claude:peer", watch_timeout=10, host_timeout=20
    )
    config.merge_claude_settings(
        settings,
        url="http://localhost:8742",
        user_id="conformance-agent",
        token=None,
        wake=wake_config,
    )

    stop_groups = settings["hooks"]["Stop"]
    managed = [
        hook for group in stop_groups for hook in group["hooks"] if config.is_mansio_wake_hook(hook)
    ]
    assert len(managed) == 1
    assert managed[0]["asyncRewake"] is True

    code, stderr, clock = _run_watcher(
        monkeypatch,
        server,
        session_id="session-1",
        channels=["dm:claude:peer"],
    )

    assert code == watch.WAKE_EXIT_CODE
    assert "#dm:claude:peer id=m1" in stderr
    assert "intent=REQUIRES_RESPONSE" in stderr
    assert "take this" in stderr
    assert "[mansio] session: session-1" in stderr
    assert server.cursors == {("session-1", "dm:claude:peer"): 0}
    assert server.cursor_history == [("session-1", "dm:claude:peer", "m1")]
    assert clock.now == 0

    config.remove_claude_settings(settings)
    assert "mcpServers" not in settings
    assert "hooks" not in settings


def test_normalized_wake_payload(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MANSIO_TOKEN", "super-secret-token")
    message = _Message("m1", payload="hello\x1b[31m", intent="REQUIRES_RESPONSE")
    server = _FakeServer({"project:example/general": [message]})

    code, stderr, clock = _run_watcher(
        monkeypatch, server, session_id="sess-a", channels=["project:example/general"]
    )
    host = FakeHost()

    assert host.deliver(code, stderr) is True
    text = host.wakes[0]
    assert text.startswith("[mansio] Wakeup: 1 new message(s) were consumed.")
    assert "--- #project:example/general id=m1 intent=REQUIRES_RESPONSE ---" in text
    assert "alice: hello\\x001b[31m" in text
    assert "[mansio] session: sess-a" in text
    assert "super-secret-token" not in text
    assert str(tmp_path) not in text
    assert clock.now == 0


def test_wake_latency_is_bounded_by_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeServer({"project:example/general": []})
    server.arrivals["project:example/general"] = [
        [],
        [_Message("m1", payload="after one interval")],
    ]

    code, stderr, clock = _run_watcher(
        monkeypatch,
        server,
        session_id="sess-a",
        channels=["project:example/general"],
        timeout=5,
        interval=1,
    )
    host = FakeHost()

    assert host.deliver(code, stderr) is True
    assert "after one interval" in host.wakes[0]
    assert 0 < clock.now <= 1


def test_quiet_run_exits_at_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeServer({"project:example/general": []})

    code, stderr, clock = _run_watcher(
        monkeypatch,
        server,
        session_id="sess-a",
        channels=["project:example/general"],
        timeout=3,
        interval=1,
    )

    assert code == 0
    assert stderr == ""
    assert clock.now == 3


def test_session_scoped_dm_wakes_only_the_matching_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = "dm:alice:bob:sess-a"
    server = _FakeServer({channel: [_Message("dm1", payload="direct")]})

    code_b, stderr_b, _ = _run_watcher(monkeypatch, server, session_id="sess-b", channels=[channel])
    assert code_b == 0
    assert stderr_b == ""
    assert ("sess-b", channel) not in server.cursors
    assert ("sess-b", channel) not in [(session, ch) for session, ch, _ in server.cursor_history]

    code_a, stderr_a, _ = _run_watcher(monkeypatch, server, session_id="sess-a", channels=[channel])
    host = FakeHost()

    assert host.deliver(code_a, stderr_a) is True
    assert "dm1" in host.wakes[0]
    assert server.cursors[("sess-a", channel)] == 0
    assert server.cursor_history == [("sess-a", channel, "dm1")]


def test_one_cursor_advance_and_one_wake_per_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeServer({"project:example/general": [_Message("m1"), _Message("m2")]})
    host = FakeHost()

    code, stderr, _ = _run_watcher(
        monkeypatch, server, session_id="sess-a", channels=["project:example/general"], timeout=3
    )
    assert host.deliver(code, stderr) is True
    text = host.wakes[0]
    assert text.count("id=m1") == 1
    assert text.count("id=m2") == 1
    assert server.cursors[("sess-a", "project:example/general")] == 1
    assert server.cursor_history == [("sess-a", "project:example/general", "m2")]

    code_again, stderr_again, _ = _run_watcher(
        monkeypatch, server, session_id="sess-a", channels=["project:example/general"], timeout=1
    )

    assert code_again == 0
    assert stderr_again == ""
    assert host.wakes == [text]
    assert server.cursor_history == [("sess-a", "project:example/general", "m2")]


def test_one_message_produces_one_wake_and_one_cursor_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeServer({"project:example/general": [_Message("m1")]})

    first_code, first_stderr, _ = _run_watcher(
        monkeypatch, server, session_id="session-2", channels=["project:example/general"]
    )
    assert first_code == watch.WAKE_EXIT_CODE
    assert first_stderr.count("id=m1") == 1
    assert server.cursor_history == [("session-2", "project:example/general", "m1")]

    second_code, second_stderr, _ = _run_watcher(
        monkeypatch, server, session_id="session-2", channels=["project:example/general"], timeout=1
    )
    assert second_code == 0
    assert second_stderr == ""
    assert server.cursor_history == [("session-2", "project:example/general", "m1")]


def test_arm_at_head_does_not_emit_the_backlog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeServer({"project:example/general": [_Message("old", payload="old payload")]})
    original_skip = watch.skip_backlog

    def skip_then_arrive(delivery, channels, *, stderr=None):
        ok = original_skip(delivery, channels, stderr=stderr)
        server.channels["project:example/general"].append(_Message("new", payload="new payload"))
        return ok

    monkeypatch.setattr(watch, "skip_backlog", skip_then_arrive)

    code, stderr, clock = _run_watcher(
        monkeypatch,
        server,
        session_id="sess-a",
        channels=["project:example/general"],
        timeout=5,
        arm_at_head=True,
    )
    host = FakeHost()

    assert host.deliver(code, stderr) is True
    text = host.wakes[0]
    assert "new payload" in text
    assert "old payload" not in text
    assert server.cursors[("sess-a", "project:example/general")] == 1
    assert clock.now == 0
    assert watch._arm_marker_path("conformance-agent", "sess-a").exists()


def test_busy_watcher_fails_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "conformance-agent")
    server = _FakeServer({"project:example/general": [_Message("m1")]})
    monkeypatch.setattr(watch, "MansioClient", server.client)
    clock = _Clock()
    stderr = io.StringIO()

    with watch.watcher_lock("conformance-agent", "sess-a") as acquired:
        assert acquired
        code = watch.run(
            poll_format="plain",
            channels=["project:example/general"],
            token=None,
            timeout=1,
            interval=1,
            session_id="sess-a",
            stdin=_TtyStream(),
            stderr=stderr,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )

    assert code == watch.WATCHER_BUSY_EXIT_CODE
    assert server.polls == []
    host = FakeHost()
    with pytest.raises(HostFailure) as exc:
        host.deliver(code, stderr.getvalue())
    assert "another watcher already owns" in str(exc.value)


def test_fake_host_adapter_injects_a_wake_without_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeServer({"project:example/general": [_Message("m1", payload="wake me")]})

    code, stderr, _ = _run_watcher(
        monkeypatch, server, session_id="sess-a", channels=["project:example/general"]
    )
    host = FakeHost()

    assert host.deliver(code, stderr) is True
    assert len(host.wakes) == 1
    assert "wake me" in host.wakes[0]


def test_runtime_matrix_declares_verified_and_experimental_hosts() -> None:
    assert wake.CAPABILITIES["claude-code"].status == "verified"
    assert wake.CAPABILITIES["codex"].status == "verified"
    assert wake.CAPABILITIES["opencode"].status == "verified"
    assert wake.CAPABILITIES["agy"].status == "verified"
    assert wake.CAPABILITIES["generic"].status == "experimental"
    assert "codex queue" in wake.CAPABILITIES["codex"].summary()
    assert "no per-turn Stop" not in wake.CAPABILITIES["codex"].summary()
    assert "client.session.prompt" in wake.CAPABILITIES["opencode"].summary()
    assert "executionNum == 0" in wake.CAPABILITIES["agy"].summary()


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
    host = wake.host_for("claude")
    stream = _WriteStream()
    code = host.inject(
        [("project:example/general", _Message("m1", payload="hello", intent=None))],
        "session-1",
        stream=stream,
    )

    assert host.name == "claude"
    assert code == wake.WAKE_EXIT_CODE
    assert "#project:example/general id=m1" in stream.text
    assert "[mansio] session: session-1" in stream.text


def test_cli_wires_arm_at_head(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def _fake_run(**kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(watch, "run", _fake_run)
    main(["watch", "--timeout", "1", "--arm-at-head"])

    assert seen["arm_at_head"] is True
