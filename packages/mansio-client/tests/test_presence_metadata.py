"""Auto-collected presence metadata and heartbeat throttling on the client."""

from __future__ import annotations

import os
from typing import Any

import pytest
from mansio_client import MansioClient
from mansio_client import client as client_module
from mansio_client import mcp as mcp_module
from mansio_client.presence import (
    MAX_VALUE_LENGTH,
    auto_enabled,
    collect_presence_metadata,
    merge_presence_metadata,
)
from mansio_core.types import UserPresence

ALLOWED_KEYS = {"display_name", "name", "runtime", "cwd", "pid", "host", "tmux"}


class TestCollect:
    def test_fields_and_types(self):
        metadata = collect_presence_metadata({}, display_name="Alice")
        assert metadata["display_name"] == "Alice" and metadata["name"] == "Alice"
        assert metadata["pid"] == os.getpid()
        assert metadata["cwd"] == os.getcwd()
        assert isinstance(metadata["host"], str) and metadata["host"]
        assert set(metadata) <= ALLOWED_KEYS

    def test_no_display_name_means_no_key(self):
        assert "display_name" not in collect_presence_metadata({})

    @pytest.mark.parametrize(
        ("env", "runtime"),
        [
            ({"MANSIO_RUNTIME": "Claude"}, "claude"),
            ({"MANSIO_RUNTIME": "opencode"}, "opencode"),
            ({"CLAUDE_CODE_SESSION_ID": "abc"}, "claude"),
            ({"CODEX_THREAD_ID": "t1"}, "codex"),
            ({"MANSIO_RUNTIME": "codex", "CLAUDE_CODE_SESSION_ID": "abc"}, "codex"),
        ],
    )
    def test_runtime(self, env, runtime):
        assert collect_presence_metadata(env)["runtime"] == runtime

    @pytest.mark.parametrize(
        "env", [{}, {"MANSIO_RUNTIME": "bad runtime!"}, {"MANSIO_RUNTIME": "x" * 40}]
    )
    def test_runtime_is_omitted_when_unknown_or_invalid(self, env):
        assert "runtime" not in collect_presence_metadata(env)

    def test_explicit_auto_overrides_the_environment(self):
        off = {"MANSIO_PRESENCE_AUTO": "0"}
        assert "pid" not in collect_presence_metadata(off, display_name="A")
        assert collect_presence_metadata(off, display_name="A", auto=True)["pid"] == os.getpid()
        assert collect_presence_metadata({}, display_name="A", auto=False) == {"display_name": "A"}

    def test_tmux(self):
        env = {"TMUX": "/tmp/tmux-1000/default,12345,0", "TMUX_PANE": "%7"}
        assert collect_presence_metadata(env)["tmux"] == {"pane": "%7", "socket": "default"}

    @pytest.mark.parametrize(
        "env",
        [
            {"TMUX_PANE": "%7"},  # not inside tmux
            {"TMUX": "/tmp/tmux-1000/default,1,0"},  # no pane
            {"TMUX": "/tmp/x,1,0", "TMUX_PANE": "main:0.1"},  # not a pane id
            {"TMUX": "/tmp/x,1,0", "TMUX_PANE": "%7; rm -rf /"},
        ],
    )
    def test_tmux_is_omitted_unless_a_valid_pane(self, env):
        assert "tmux" not in collect_presence_metadata(env)

    def test_only_named_variables_are_read_and_values_are_bounded(self):
        env = {
            "MANSIO_TOKEN": "mst-secret",
            "AWS_SECRET_ACCESS_KEY": "hunter2",
            "MANSIO_RUNTIME": "claude",
        }
        metadata = collect_presence_metadata(env, display_name="x")
        assert "mst-secret" not in str(metadata) and "hunter2" not in str(metadata)
        assert set(metadata) <= ALLOWED_KEYS

    def test_long_cwd_is_truncated(self, monkeypatch):
        monkeypatch.setattr(os, "getcwd", lambda: "/" + "a" * 2000)
        assert len(collect_presence_metadata({})["cwd"]) == MAX_VALUE_LENGTH

    def test_unreadable_cwd_is_omitted(self, monkeypatch):
        def boom():
            raise FileNotFoundError

        monkeypatch.setattr(os, "getcwd", boom)
        assert "cwd" not in collect_presence_metadata({})

    @pytest.mark.parametrize("value", ["0", "false", "OFF", "no"])
    def test_opt_out(self, value):
        env = {"MANSIO_PRESENCE_AUTO": value, "MANSIO_RUNTIME": "claude"}
        assert not auto_enabled(env)
        assert collect_presence_metadata(env, display_name="x") == {"display_name": "x"}

    def test_merge_explicit_wins_per_key(self):
        assert merge_presence_metadata({"a": 1, "b": 2}, {"b": 3, "c": 4}) == {
            "a": 1,
            "b": 3,
            "c": 4,
        }
        assert merge_presence_metadata({"a": 1}, None) == {"a": 1}
        assert merge_presence_metadata({"a": 1}, {}) == {"a": 1}


class _Recorder:
    """A transport that records heartbeats; everything else is a no-op."""

    def __init__(self) -> None:
        self.heartbeats: list[tuple[str, dict | None]] = []

    def heartbeat(self, user_id: str, metadata: dict | None = None) -> None:
        self.heartbeats.append((user_id, metadata))

    def __getattr__(self, name: str) -> Any:
        return lambda *a, **k: None


@pytest.fixture()
def make(monkeypatch):
    monkeypatch.delenv("MANSIO_PRESENCE_AUTO", raising=False)
    monkeypatch.setenv("MANSIO_RUNTIME", "claude")
    recorder = _Recorder()
    monkeypatch.setattr(client_module, "create_transport", lambda *a, **k: recorder)
    monkeypatch.setattr(MansioClient, "_restore_subscriptions", lambda self: None)

    def factory(**kwargs):
        kwargs.setdefault("derive_session_id", False)
        return MansioClient("http://x", "alice", **kwargs), recorder

    return factory


class TestClientHeartbeat:
    def test_announce_sends_display_name_and_auto_fields(self, make):
        _, recorder = make(display_name="Alice")
        ((user, metadata),) = recorder.heartbeats
        assert user == "alice"
        assert metadata["display_name"] == "Alice" and metadata["runtime"] == "claude"
        assert metadata["pid"] == os.getpid() and "cwd" in metadata

    def test_presence_auto_false_sends_only_the_display_name(self, make):
        _, recorder = make(presence_auto=False)
        assert recorder.heartbeats == [("alice", {"display_name": "alice"})]

    def test_env_opt_out_applies_to_the_client(self, make, monkeypatch):
        monkeypatch.setenv("MANSIO_PRESENCE_AUTO", "0")
        _, recorder = make()
        assert recorder.heartbeats == [("alice", {"display_name": "alice"})]

    def test_constructor_metadata_overrides_auto_fields(self, make):
        _, recorder = make(presence_metadata={"runtime": "custom", "role": "worker"})
        metadata = recorder.heartbeats[0][1]
        assert metadata["runtime"] == "custom" and metadata["role"] == "worker"
        assert metadata["pid"] == os.getpid()

    def test_heartbeat_without_metadata_sends_the_auto_fields(self, make):
        client, recorder = make()
        client.heartbeat()
        assert recorder.heartbeats[-1][1]["pid"] == os.getpid()

    def test_explicit_metadata_is_merged_and_wins(self, make):
        client, recorder = make()
        client.heartbeat({"cwd": "/work", "role": "x"})
        sent = recorder.heartbeats[-1][1]
        assert sent["cwd"] == "/work" and sent["role"] == "x" and sent["pid"] == os.getpid()

    def test_none_clears(self, make):
        client, recorder = make()
        client.heartbeat(None)
        assert recorder.heartbeats[-1] == ("alice", None)

    def test_auto_false_sends_exactly_the_given_dict_including_empty(self, make):
        client, recorder = make()
        client.heartbeat({}, auto=False)
        assert recorder.heartbeats[-1] == ("alice", {})
        client.heartbeat({"only": 1}, auto=False)
        assert recorder.heartbeats[-1] == ("alice", {"only": 1})

    def test_empty_dict_with_auto_still_carries_the_auto_fields(self, make):
        client, recorder = make()
        client.heartbeat({})
        assert recorder.heartbeats[-1][1]["pid"] == os.getpid()


class TestHeartbeatThrottle:
    def _clock(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(client_module.time, "monotonic", lambda: now[0])
        return now

    def test_repeats_within_the_interval_are_dropped(self, make, monkeypatch):
        now = self._clock(monkeypatch)
        client, recorder = make(heartbeat_min_interval=30.0)
        sent = len(recorder.heartbeats)
        for _ in range(500):
            client.heartbeat()
        assert len(recorder.heartbeats) == sent + 1  # the first heartbeat() goes out
        now[0] += 31
        client.heartbeat()
        assert len(recorder.heartbeats) == sent + 2

    def test_a_changed_payload_is_sent_at_once(self, make, monkeypatch):
        self._clock(monkeypatch)
        client, recorder = make(heartbeat_min_interval=30.0)
        client.heartbeat({"state": "busy"})
        client.heartbeat({"state": "busy"})
        client.heartbeat({"state": "idle"})
        states = [m.get("state") for _, m in recorder.heartbeats[1:]]
        assert states == ["busy", "idle"]

    def test_a_failed_send_is_not_throttled_so_the_retry_goes_out(self, make, monkeypatch):
        self._clock(monkeypatch)
        client, recorder = make(heartbeat_min_interval=30.0)
        real = client._transport.heartbeat
        calls = []

        def flaky(user_id, metadata=None):
            calls.append(metadata)
            if len(calls) == 1:
                raise ConnectionError("down")
            return real(user_id, metadata)

        monkeypatch.setattr(client._transport, "heartbeat", flaky)
        with pytest.raises(ConnectionError):
            client.heartbeat({"state": "busy"})
        client.heartbeat({"state": "busy"})  # immediate retry of the same payload
        assert len(calls) == 2

    def test_presence_auto_true_overrides_the_environment_off(self, make, monkeypatch):
        monkeypatch.setenv("MANSIO_PRESENCE_AUTO", "0")
        client, recorder = make(presence_auto=True)
        client.heartbeat()
        assert recorder.heartbeats[-1][1]["pid"] == os.getpid()
        off_client, off_recorder = make(presence_auto=False)
        monkeypatch.setenv("MANSIO_PRESENCE_AUTO", "1")
        off_client.heartbeat()
        assert "pid" not in off_recorder.heartbeats[-1][1]

    def test_default_is_unthrottled(self, make):
        client, recorder = make()
        for _ in range(5):
            client.heartbeat()
        assert len(recorder.heartbeats) == 6  # announce + 5


class _FakeClient:
    def __init__(self, users: list[UserPresence] | None = None) -> None:
        self.calls: list[Any] = []
        self._users = users or []

    def heartbeat(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        return self._users


class TestMcp:
    def test_omitted_metadata_uses_the_auto_fields(self):
        fake = _FakeClient()
        assert mcp_module._tool_heartbeat(fake, {}) == {"status": "ok"}
        assert fake.calls == [((), {})]

    def test_given_metadata_is_passed_through(self):
        fake = _FakeClient()
        mcp_module._tool_heartbeat(fake, {"metadata": {"role": "w"}})
        assert fake.calls == [((), {"metadata": {"role": "w"}})]

    def test_explicit_null_clears(self):
        fake = _FakeClient()
        mcp_module._tool_heartbeat(fake, {"metadata": None})
        assert fake.calls == [((), {"metadata": None})]

    def test_agents_lists_each_sessions_metadata(self):
        rows = [
            UserPresence("alice", "online", "2026-01-01T00:00:00+00:00", {"pid": 1}, session_id=""),
            UserPresence(
                "alice",
                "online",
                "2026-01-01T00:00:01+00:00",
                {"pid": 2, "tmux": {"pane": "%1"}},
                session_id="s1",
            ),
            UserPresence("alice", "online", "2026-01-01T00:00:02+00:00", None, session_id="s2"),
        ]
        entry = mcp_module._tool_agents(_FakeClient(rows), {})[0]
        assert [(s["session_id"], s["metadata"]) for s in entry["sessions"]] == [
            ("s1", {"pid": 2, "tmux": {"pane": "%1"}}),
            ("s2", None),
        ]
