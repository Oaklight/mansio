"""Tests for IRC adapter — IrcAdapter.

Verifies:
- Adapter protocol compliance (attach, serve_forever, shutdown)
- Channel mapping (auto and explicit)
- Message bridging: IRC→mansio and mansio→IRC
- Echo prevention (IRC-originated messages not echoed back)
- Edge cases (double attach, serve without attach, nickname collision)
"""

from __future__ import annotations

import json
import logging
import threading
from unittest.mock import MagicMock

import pytest
from conftest import namespace_stream
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationError
from mansio.principal import PrincipalKind
from mansio.token_store import TokenStore
from mansio_core.contracts import PublishRequest

# Guard: skip all tests if irc package is not installed
irc_bot = pytest.importorskip("irc.bot", reason="irc package not installed")

import mansio.adapters.irc as irc_module  # noqa: E402
from mansio.adapters.irc import IrcAdapter, _IrcBridgeBot  # noqa: E402

_LOGGER = "mansio.adapters.irc"

_NS = "project:bridge"
_TASKS = namespace_stream(_NS, "tasks")
_SYNC = namespace_stream(_NS, "sync")
_LOCKED = namespace_stream(_NS, "locked")
_LATER = namespace_stream(_NS, "later")
_ALPHA = namespace_stream(_NS, "alpha")
_BRAVO = namespace_stream(_NS, "bravo")
_EXTRA = namespace_stream(_NS, "extra")
_TEST = namespace_stream(_NS, "test")


def _ch(stream: str) -> str:
    """Return the canonical channel name in the bridge test namespace."""
    return namespace_stream(_NS, stream)


def _irc(channel: str) -> str:
    """Return the auto-mapped IRC target for *channel*."""
    return f"#{channel}"


def _bridge_bus(*streams: str, visibility: str = "public", owner: str = "agent-1") -> Bus:
    """A Bus whose namespaced policy streams exist as *visibility* log streams."""
    bus = Bus(backend=MemoryBackend())
    for stream in streams:
        bus.create_channel(
            _ch(stream),
            owner,
            visibility=visibility,
            stream_type="log",
            namespace=_NS,
        )
    return bus


def _bot(adapter: IrcAdapter) -> _IrcBridgeBot:
    return _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")


def _pubmsg(channel: str, nick: str, text: str, bot_nick: str = "mansio-bot"):
    event = MagicMock()
    event.target = channel
    event.source.nick = nick
    event.arguments = [text]
    connection = MagicMock()
    connection.get_nickname.return_value = bot_nick
    return connection, event


@pytest.fixture(autouse=True)
def _stop_revalidation_threads(monkeypatch: pytest.MonkeyPatch):
    """Wake every revalidation thread a test started, so none outlives it."""
    stops: list[threading.Event] = []
    original = IrcAdapter._start_revalidation

    def tracking(self):
        original(self)
        if self._revalidate_stop is not None:
            stops.append(self._revalidate_stop)

    monkeypatch.setattr(IrcAdapter, "_start_revalidation", tracking)
    yield
    for stop in stops:
        stop.set()


# ── Channel Mapping Tests ────────────────────────────────────────


class TestChannelMapping:
    """Test IRC ↔ mansio channel name mapping."""

    def test_auto_mapping_adds_hash(self) -> None:
        """Channels auto-map to #<name> on IRC."""
        adapter = IrcAdapter(channels=[_TASKS, _SYNC])
        assert adapter._mansio_to_irc == {_TASKS: _irc(_TASKS), _SYNC: _irc(_SYNC)}
        assert adapter._irc_to_mansio == {_irc(_TASKS): _TASKS, _irc(_SYNC): _SYNC}

    def test_explicit_mapping_overrides_auto(self) -> None:
        """channel_map overrides auto-mapping for specified channels."""
        adapter = IrcAdapter(
            channels=[_TASKS, _SYNC],
            channel_map={_TASKS: "#project-tasks"},
        )
        assert adapter._mansio_to_irc[_TASKS] == "#project-tasks"
        assert adapter._mansio_to_irc[_SYNC] == _irc(_SYNC)
        assert adapter._irc_to_mansio["#project-tasks"] == _TASKS

    def test_channel_map_only(self) -> None:
        """channel_map entries not in channels list are still mapped."""
        adapter = IrcAdapter(channel_map={_EXTRA: "#extra-channel"})
        assert adapter._mansio_to_irc[_EXTRA] == "#extra-channel"
        assert adapter._irc_to_mansio["#extra-channel"] == _EXTRA

    def test_empty_channels(self) -> None:
        """No channels configured — empty mappings."""
        adapter = IrcAdapter()
        assert adapter._mansio_to_irc == {}
        assert adapter._irc_to_mansio == {}

    def test_combined_channels_and_map(self) -> None:
        """Channels + channel_map with disjoint entries."""
        adapter = IrcAdapter(
            channels=[_ALPHA],
            channel_map={_BRAVO: _irc(_BRAVO)},
        )
        assert adapter._mansio_to_irc == {_ALPHA: _irc(_ALPHA), _BRAVO: _irc(_BRAVO)}
        assert adapter._irc_to_mansio == {_irc(_ALPHA): _ALPHA, _irc(_BRAVO): _BRAVO}


# ── Construction Validation Tests ────────────────────────────────


class TestConstructionValidation:
    """Configuration the bridge can never use is refused at construction."""

    @pytest.mark.parametrize("channel", ["a", "Tasks", "foo:bar", "with space"])
    def test_invalid_channel_name_is_rejected(self, channel: str) -> None:
        with pytest.raises(ValueError, match="channel"):
            IrcAdapter(channels=[channel])

    def test_invalid_channel_map_key_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="channel"):
            IrcAdapter(channel_map={"a": "#alpha"})

    @pytest.mark.parametrize("channel", ["dm:agent-1:agent-2"])
    def test_private_channels_cannot_be_configured(self, channel: str) -> None:
        with pytest.raises(ValueError, match="never bridges"):
            IrcAdapter(channels=[channel])

    @pytest.mark.parametrize("channel", ["notebook:agent-1", "memory:agent-1"])
    def test_legacy_private_prefixes_are_invalid_names(self, channel: str) -> None:
        with pytest.raises(ValueError, match="invalid mansio channel name"):
            IrcAdapter(channels=[channel])

    def test_system_channels_cannot_be_configured(self) -> None:
        with pytest.raises(ValueError, match="never bridges"):
            IrcAdapter(channels=["_system:presence:agent-1"])

    def test_broadcast_channel_is_allowed(self) -> None:
        adapter = IrcAdapter(channels=["broadcast:all"])
        assert adapter._mansio_to_irc == {"broadcast:all": "#broadcast:all"}

    def test_empty_nick_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="empty nick"):
            IrcAdapter(channels=[_TASKS], users={"": "alice-agent-1"})

    def test_the_bots_own_nick_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="own nick"):
            IrcAdapter(
                channels=[_TASKS],
                nickname="mansio-bot",
                users={"Mansio-Bot": "alice-agent-1"},
            )

    def test_nicks_that_casemap_to_the_same_name_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate IRC nick"):
            IrcAdapter(
                channels=[_TASKS],
                users={"Alice": "alice-agent-1", "alice": "alice-agent-2"},
            )

    def test_one_user_id_may_not_be_mapped_twice(self) -> None:
        with pytest.raises(ValueError, match="mapped to both"):
            IrcAdapter(
                channels=[_TASKS],
                users={"alice": "alice-agent-1", "bob": "alice-agent-1"},
            )


# ── Adapter Protocol Tests ──────────────────────────────────────


class TestAdapterProtocol:
    """Test Adapter protocol compliance."""

    def test_attach_stores_bus(self) -> None:
        """attach() stores the bus reference."""
        adapter = IrcAdapter(channels=[_TEST])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)
        assert adapter._bus is bus

    def test_double_attach_raises(self) -> None:
        """attach() raises RuntimeError if already attached."""
        adapter = IrcAdapter(channels=[_TEST])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)
        with pytest.raises(RuntimeError, match="already attached"):
            adapter.attach(bus)

    def test_serve_without_attach_raises(self) -> None:
        """serve_forever() raises RuntimeError if not attached."""
        adapter = IrcAdapter(channels=[_TEST])
        with pytest.raises(RuntimeError, match="Must call attach"):
            adapter.serve_forever()

    def test_address_returns_host_port(self) -> None:
        """address property returns configured (host, port)."""
        adapter = IrcAdapter(irc_host="irc.example.com", irc_port=6697)
        assert adapter.address == ("irc.example.com", 6697)

    def test_repr_detached(self) -> None:
        """repr shows detached state."""
        adapter = IrcAdapter(
            irc_host="irc.example.com",
            irc_port=6667,
            nickname="testbot",
            channels=[_ALPHA, _BRAVO],
        )
        r = repr(adapter)
        assert "irc.example.com:6667" in r
        assert "testbot" in r
        assert "2 ch" in r
        assert "detached" in r

    def test_repr_attached(self) -> None:
        """repr shows attached state."""
        adapter = IrcAdapter(channels=[_TEST])
        adapter.attach(Bus(backend=MemoryBackend()))
        assert "attached" in repr(adapter)

    def test_shutdown_without_bot_is_safe(self) -> None:
        """shutdown() is safe to call before serve_forever() or multiple times."""
        adapter = IrcAdapter(channels=[_TEST])
        adapter.shutdown()  # should not raise
        adapter.shutdown()  # safe to call twice

    def test_stop_revalidation_warns_when_the_thread_does_not_exit(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A stuck check must be visible in the log, not silently abandoned."""

        class _StuckThread:
            def join(self, timeout=None):
                return None

            def is_alive(self):
                return True

        adapter = IrcAdapter(channels=[_TASKS])
        adapter._revalidate_stop = threading.Event()
        adapter._revalidate_thread = _StuckThread()

        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            adapter._stop_revalidation()

        assert "still alive" in caplog.text


# ── IRC → mansio Bridging Tests ──────────────────────────────────


class TestIrcToMansio:
    """Test message bridging from IRC to mansio."""

    def test_pubmsg_publishes_to_bus(self) -> None:
        """Public IRC message is published to the mapped mansio channel."""
        adapter = IrcAdapter(channels=[_TASKS], allow_unauthenticated=True)
        bus = _bridge_bus("tasks")
        adapter.attach(bus)

        # Create bot with mocked connection
        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        # Simulate a PUBMSG event
        event = MagicMock()
        event.target = _irc(_TASKS)
        event.source.nick = "alice"
        event.arguments = ["hello world"]

        connection = MagicMock()
        connection.get_nickname.return_value = "mansio-bot"

        bot.on_pubmsg(connection, event)

        # Verify message was published to bus
        msgs = bus.query(_TASKS)
        assert len(msgs) == 1
        assert msgs[0].sender == "alice"
        assert msgs[0].payload == "hello world"
        assert msgs[0].msg_type == "text"
        assert msgs[0].metadata is not None
        assert msgs[0].metadata["source"] == "irc"
        assert msgs[0].metadata["irc_nick"] == "alice"

    def test_pubmsg_ignores_own_messages(self) -> None:
        """Bot's own messages are not bridged to mansio."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        event = MagicMock()
        event.target = _irc(_TASKS)
        event.source.nick = "mansio-bot"  # bot's own nick
        event.arguments = ["echo message"]

        connection = MagicMock()
        connection.get_nickname.return_value = "mansio-bot"

        bot.on_pubmsg(connection, event)

        msgs = bus.query(_TASKS)
        assert len(msgs) == 0

    def test_pubmsg_ignores_unmapped_channel(self) -> None:
        """Messages from unmapped IRC channels are ignored."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        event = MagicMock()
        event.target = "#random"  # not mapped
        event.source.nick = "alice"
        event.arguments = ["hello"]

        connection = MagicMock()
        connection.get_nickname.return_value = "mansio-bot"

        bot.on_pubmsg(connection, event)

        # Should not publish to any channel
        assert bus.query("random") == []
        assert bus.query(_TASKS) == []

    @pytest.mark.parametrize("text", ["", "   "])
    def test_pubmsg_ignores_empty_payload(self, text: str) -> None:
        """An empty PRIVMSG is not published: the wire contract rejects it."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        event = MagicMock()
        event.target = _irc(_TASKS)
        event.source.nick = "alice"
        event.arguments = [text]

        connection = MagicMock()
        connection.get_nickname.return_value = "mansio-bot"

        bot.on_pubmsg(connection, event)

        assert bus.query(_TASKS) == []


# ── Inbound Identity Tests ───────────────────────────────────────


class TestInboundIdentity:
    """Who an IRC PRIVMSG publishes as (M6d-2)."""

    def test_mapped_nick_publishes_through_the_publish_operation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A mapped nick publishes as its user id, with the normal checks."""
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        bus = _bridge_bus("tasks")
        adapter.attach(bus)

        captured: dict = {}
        real_publish = irc_module.message_operations.publish

        def spy(ctx, principal, dto):
            captured["kind"] = principal.kind
            captured["user_id"] = principal.user_id
            captured["dto"] = dto
            return real_publish(ctx, principal, dto)

        monkeypatch.setattr(irc_module.message_operations, "publish", spy)

        connection, event = _pubmsg(_irc(_TASKS), "alice", "hello world")
        _bot(adapter).on_pubmsg(connection, event)

        assert captured["kind"] is PrincipalKind.USER
        assert captured["user_id"] == "alice-agent-1"
        assert isinstance(captured["dto"], PublishRequest)
        assert captured["dto"].sender == "alice-agent-1"
        assert captured["dto"].metadata == {"source": "irc", "irc_nick": "alice"}

        messages = bus.query(_TASKS)
        assert len(messages) == 1
        assert messages[0].sender == "alice-agent-1"
        assert messages[0].payload == "hello world"

    def test_unmapped_nick_without_token_store_publishes_as_itself(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The no-auth fallback is opt-in even without a token store."""
        adapter = IrcAdapter(channels=[_TASKS], allow_unauthenticated=True)
        bus = _bridge_bus("tasks")
        adapter.attach(bus)

        captured: dict = {}
        real_publish = irc_module.message_operations.publish

        def spy(ctx, principal, dto):
            captured["kind"] = principal.kind
            captured["dto"] = dto
            return real_publish(ctx, principal, dto)

        monkeypatch.setattr(irc_module.message_operations, "publish", spy)

        connection, event = _pubmsg(_irc(_TASKS), "bob", "hi")
        _bot(adapter).on_pubmsg(connection, event)

        assert captured["kind"] is PrincipalKind.NO_AUTH
        assert captured["dto"].sender == "bob"
        assert [m.sender for m in bus.query(_TASKS)] == ["bob"]

    def test_unmapped_nick_with_token_store_is_dropped(
        self, tmp_path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """With auth enabled an unknown nick cannot publish."""
        store = TokenStore(str(tmp_path / "tokens.db"))
        adapter = IrcAdapter(channels=[_TASKS], token_store=store)
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_TASKS), "bob", "hi")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            _bot(adapter).on_pubmsg(connection, event)

        assert bus.query(_TASKS) == []
        assert "unmapped nick bob" in caplog.text

    def test_mapped_nick_is_subject_to_channel_access(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A mapped user who cannot publish on the channel is dropped."""
        adapter = IrcAdapter(channels=[_LOCKED], users={"alice": "alice-agent-9"})
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(_LOCKED, owner="alice-agent-1", visibility="private")
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_LOCKED), "alice", "hello")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            _bot(adapter).on_pubmsg(connection, event)

        assert bus.query(_LOCKED) == []
        assert "publish rejected (forbidden)" in caplog.text

    def test_operation_error_is_logged_and_never_escapes(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A rejected publish is logged with kind and message, then dropped."""
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        def reject(ctx, principal, dto):
            raise OperationError("forbidden", "Token for 'alice-agent-1' cannot publish")

        monkeypatch.setattr(irc_module.message_operations, "publish", reject)

        connection, event = _pubmsg(_irc(_TASKS), "alice", "hello")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            _bot(adapter).on_pubmsg(connection, event)

        assert bus.query(_TASKS) == []
        assert "publish rejected (forbidden)" in caplog.text
        assert "cannot publish" in caplog.text

    @pytest.mark.parametrize("user_id", ["", "Bad ID", "ALICE", "alice_agent", "ab"])
    def test_invalid_mapped_user_id_fails_at_construction(self, user_id: str) -> None:
        """A mapping that could never be a mansio identity is refused."""
        with pytest.raises(ValueError, match="alice"):
            IrcAdapter(channels=[_TASKS], users={"alice": user_id})

    def test_allow_unauthenticated_is_opt_in_and_needs_no_token_store(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        assert IrcAdapter(channels=[_TASKS])._allow_unauthenticated is False
        assert (
            IrcAdapter(channels=[_TASKS], allow_unauthenticated=True)._allow_unauthenticated is True
        )
        with pytest.raises(ValueError, match="cannot be combined"):
            IrcAdapter(channels=[_TASKS], token_store=store, allow_unauthenticated=True)

    def test_nick_lookup_uses_irc_casemapping(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS], users={"Alice": "alice-agent-1"})
        bus = _bridge_bus("tasks")
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_TASKS), "aLiCe", "hello")
        _bot(adapter).on_pubmsg(connection, event)

        assert [m.sender for m in bus.query(_TASKS)] == ["alice-agent-1"]

    def test_the_bots_own_nick_comparison_uses_casemapping(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_TASKS), "mansio-bot", "hi", bot_nick="Mansio-Bot")
        _bot(adapter).on_pubmsg(connection, event)

        assert bus.query(_TASKS) == []

    def test_no_auth_fallback_can_be_disabled(self, caplog: pytest.LogCaptureFixture) -> None:
        adapter = IrcAdapter(channels=[_TASKS], allow_unauthenticated=False)
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_TASKS), "bob", "hi")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            _bot(adapter).on_pubmsg(connection, event)

        assert bus.query(_TASKS) == []
        assert "dropping message from unmapped nick bob" in caplog.text

    def test_no_auth_fallback_is_logged_per_message(self, caplog: pytest.LogCaptureFixture) -> None:
        adapter = IrcAdapter(channels=[_TASKS], allow_unauthenticated=True)
        bus = _bridge_bus("tasks")
        adapter.attach(bus)

        connection, event = _pubmsg(_irc(_TASKS), "bob", "hi")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            _bot(adapter).on_pubmsg(connection, event)

        assert f"unmapped nick bob publishing unauthenticated to {_TASKS}" in caplog.text

    def test_nick_change_to_a_mapped_nick_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        event = MagicMock()
        event.source.nick = "newcomer"
        event.target = "Alice"

        with caplog.at_level(logging.INFO, logger=_LOGGER):
            _bot(adapter).on_nick(MagicMock(), event)

        assert "alice-agent-1" in caplog.text
        assert "Alice" in caplog.text

    def test_nick_change_from_a_mapped_nick_is_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        event = MagicMock()
        event.source.nick = "alice"
        event.target = "alice_"

        with caplog.at_level(logging.INFO, logger=_LOGGER):
            _bot(adapter).on_nick(MagicMock(), event)

        assert "alice-agent-1" in caplog.text
        assert "alice_" in caplog.text

    def test_nick_change_between_unmapped_nicks_is_not_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        event = MagicMock()
        event.source.nick = "someone"
        event.target = "someone_else"

        with caplog.at_level(logging.INFO, logger=_LOGGER):
            _bot(adapter).on_nick(MagicMock(), event)

        assert "nick change" not in caplog.text

    def test_attach_builds_one_operation_context(self) -> None:
        """The adapter keeps a single OperationContext for every operation."""
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        context = adapter._operations
        assert context is not None
        assert context.bus is bus
        assert adapter._operations is context


# ── mansio → IRC Bridging Tests ──────────────────────────────────


class TestAccountEnforcement:
    """Disabled accounts and quotas apply to a mapped nick (T55).

    A nick has no token, so the adapter resolves the mapped user's account
    from the token store. These tests need the ``irc`` extra; they are not
    skipped when it is installed.
    """

    @pytest.fixture(autouse=True)
    def _fresh_state(self):
        import mansio.operations.accounts as account_ops
        import mansio.operations.messages as message_ops

        account_ops._DENIAL_AUDITS.clear()
        message_ops._PUBLISH_WINDOWS.clear()
        yield
        account_ops._DENIAL_AUDITS.clear()
        message_ops._PUBLISH_WINDOWS.clear()

    def _world(self, tmp_path, users=None):
        store = TokenStore(str(tmp_path / "tokens.db"))
        store.create_token("alice-agent-1", account_id="acme")
        store.create_token("bob-agent-2", account_id="acme")
        store.create_token("solo-agent-3")  # account defaults to the user id
        adapter = IrcAdapter(
            channels=[_TASKS],
            users=users or {"alice": "alice-agent-1", "bob": "bob-agent-2", "solo": "solo-agent-3"},
            token_store=store,
        )
        bus = _bridge_bus("tasks")
        adapter.attach(bus)
        return adapter, store, bus

    def _say(self, adapter, nick: str, text: str = "hi") -> None:
        connection, event = _pubmsg(_irc(_TASKS), nick, text)
        _bot(adapter).on_pubmsg(connection, event)

    def test_disabled_account_message_is_dropped_and_audited(self, tmp_path) -> None:
        import mansio.operations.accounts as account_ops

        adapter, store, bus = self._world(tmp_path)
        self._say(adapter, "alice", "before")
        store.set_account_state("acme", "disabled", reason="hold", actor="admin")
        self._say(adapter, "alice", "blocked")
        self._say(adapter, "bob", "also blocked")  # same account, other nick
        account_ops.flush_login_denials()
        assert [m.payload for m in bus.query(_TASKS)] == ["before"]
        events = bus.query("_system:audit", msg_type="account_login_denied", limit=10)
        assert sorted(e.metadata["nick"] for e in events) == ["alice", "bob"]
        assert all(
            e.metadata["via"] == "irc" and e.metadata["account_id"] == "acme" for e in events
        )
        assert all(json.loads(e.payload)["detail"]["via"] == "irc" for e in events)

    def test_reenable_restores_publishing(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("acme", "disabled", actor="admin")
        self._say(adapter, "alice", "blocked")
        store.set_account_state("acme", "active", actor="admin")
        self._say(adapter, "alice", "back")
        assert [m.payload for m in bus.query(_TASKS)] == ["back"]

    def test_disabled_account_does_not_affect_other_accounts(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("acme", "disabled", actor="admin")
        self._say(adapter, "solo", "still fine")
        assert [m.payload for m in bus.query(_TASKS)] == ["still fine"]

    def test_repeated_denials_are_one_audit_event(self, tmp_path) -> None:
        import mansio.operations.accounts as account_ops

        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("acme", "disabled", actor="admin")
        for _ in range(5):
            self._say(adapter, "alice", "blocked")
        account_ops.flush_login_denials()
        events = bus.query("_system:audit", msg_type="account_login_denied", limit=10)
        assert len(events) == 1

    def test_publish_quota_counts_under_the_real_account(self, tmp_path) -> None:
        import mansio.operations.accounts as account_ops

        adapter, store, bus = self._world(tmp_path)
        assert store.set_account_quotas("acme", {"max_publish_per_minute": 2}) is not None
        self._say(adapter, "alice", "one")
        self._say(adapter, "bob", "two")  # a different user of the same account
        self._say(adapter, "alice", "three")  # over the account limit
        account_ops.flush_quota_audits()
        assert [m.payload for m in bus.query(_TASKS)] == ["one", "two"]
        denied = bus.query("_system:audit", msg_type="account_quota_denied", limit=10)
        assert len(denied) == 1 and denied[0].metadata["account_id"] == "acme"

    def test_quota_of_one_account_does_not_limit_another(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        assert store.set_account_quotas("acme", {"max_publish_per_minute": 1}) is not None
        self._say(adapter, "alice", "one")
        self._say(adapter, "solo", "free")
        self._say(adapter, "solo", "free too")
        assert [m.payload for m in bus.query(_TASKS)] == ["one", "free", "free too"]

    def test_user_whose_account_is_its_own_id_keeps_quota_behavior(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        assert store.set_account_quotas("solo-agent-3", {"max_publish_per_minute": 1}) is not None
        self._say(adapter, "solo", "one")
        self._say(adapter, "solo", "two")
        assert [m.payload for m in bus.query(_TASKS)] == ["one"]

    def test_user_with_tokens_in_several_accounts_is_refused(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        store.create_token("alice-agent-1", account_id="beta")
        self._say(adapter, "alice", "ambiguous")
        assert bus.query(_TASKS) == []

    def test_any_disabled_account_of_a_multi_account_user_blocks(self, tmp_path, caplog) -> None:
        adapter, store, bus = self._world(tmp_path)
        store.create_token("alice-agent-1", account_id="beta")
        store.set_account_state("beta", "disabled", actor="admin")
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            self._say(adapter, "alice", "blocked")
        assert bus.query(_TASKS) == []
        assert any(
            "beta" in r.getMessage() and "disabled" in r.getMessage() for r in caplog.records
        )

    def test_disabled_account_stays_blocked_after_its_tokens_are_revoked(self, tmp_path) -> None:
        import mansio.operations.accounts as account_ops

        adapter, store, bus = self._world(tmp_path)
        self._say(adapter, "solo", "before")
        store.set_account_state("solo-agent-3", "disabled", actor="admin")
        assert store.delete_user("solo-agent-3") == 1  # tokens revoked; the account row stays
        self._say(adapter, "solo", "after revoke")
        account_ops.flush_login_denials()
        assert [m.payload for m in bus.query(_TASKS)] == ["before"]
        events = bus.query("_system:audit", msg_type="account_login_denied", limit=10)
        assert [e.metadata["nick"] for e in events] == ["solo"]

    def test_reenabled_account_publishes_again_after_revoke(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("solo-agent-3", "disabled", actor="admin")
        store.delete_user("solo-agent-3")
        self._say(adapter, "solo", "blocked")
        store.set_account_state("solo-agent-3", "active", actor="admin")
        self._say(adapter, "solo", "back")
        assert [m.payload for m in bus.query(_TASKS)] == ["back"]

    def test_quota_of_the_users_own_account_survives_revoke(self, tmp_path) -> None:
        adapter, store, bus = self._world(tmp_path)
        assert store.set_account_quotas("solo-agent-3", {"max_publish_per_minute": 1}) is not None
        store.delete_user("solo-agent-3")
        self._say(adapter, "solo", "one")
        self._say(adapter, "solo", "two")
        assert [m.payload for m in bus.query(_TASKS)] == ["one"]

    def test_revoked_user_of_a_shared_account_publishes_under_its_own_id(self, tmp_path) -> None:
        """Accepted policy (case A): once the tokens are gone, nothing links the
        user to its former shared account, so that account's disabled state no
        longer reaches it. Pinned so the policy cannot change silently."""
        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("acme", "disabled", actor="admin")
        assert store.delete_user("alice-agent-1") == 1
        self._say(adapter, "alice", "after revoke")
        assert [m.payload for m in bus.query(_TASKS)] == ["after revoke"]
        self._say(adapter, "bob", "bob still blocked")  # bob's tokens remain in acme
        assert [m.payload for m in bus.query(_TASKS)] == ["after revoke"]

    def test_user_without_tokens_is_unchanged(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        store.create_token("other-agent-9")
        adapter = IrcAdapter(channels=[_TASKS], users={"ghost": "ghost-agent-7"}, token_store=store)
        bus = _bridge_bus("tasks")
        adapter.attach(bus)
        self._say(adapter, "ghost", "hello")
        assert [m.payload for m in bus.query(_TASKS)] == ["hello"]

    def test_without_a_token_store_nothing_changes(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        bus = _bridge_bus("tasks")
        adapter.attach(bus)
        self._say(adapter, "alice", "hello")
        assert [m.payload for m in bus.query(_TASKS)] == ["hello"]

    def test_audit_failure_never_lets_the_message_through(self, tmp_path, monkeypatch) -> None:
        import mansio.operations.accounts as account_ops

        adapter, store, bus = self._world(tmp_path)
        store.set_account_state("acme", "disabled", actor="admin")

        def boom(*_a, **_k):
            raise RuntimeError("audit down")

        monkeypatch.setattr(account_ops, "audit_irc_login_denial", boom)
        self._say(adapter, "alice", "blocked")
        assert bus.query(_TASKS) == []


class TestMansioToIrc:
    """Test message bridging from mansio to IRC."""

    def test_bus_message_forwarded_to_irc(self) -> None:
        """Messages published to bus are forwarded to IRC channel."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        # Publish a message to the bus (not from IRC)
        bus.publish(
            channel=_TASKS,
            sender="agent-a",
            msg_type="text",
            payload="task completed",
        )

        # Verify IRC message was sent
        connection.privmsg.assert_called_once_with(_irc(_TASKS), "agent-a: task completed")

    def test_irc_originated_message_not_echoed(self) -> None:
        """Messages with source=irc metadata are not forwarded back to IRC."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        # Publish a message that originated from IRC
        bus.publish(
            channel=_TASKS,
            sender="alice",
            msg_type="text",
            payload="hello from irc",
            metadata={"source": "irc", "irc_nick": "alice"},
        )

        # Should NOT be forwarded to IRC
        connection.privmsg.assert_not_called()

    def test_multiple_channels_subscribed(self) -> None:
        """All mapped channels get bus subscriptions."""
        adapter = IrcAdapter(channels=[_TASKS, _SYNC])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        assert len(adapter._sub_ids) == 2

        bus.publish(channel=_TASKS, sender="agent-a", msg_type="text", payload="task msg")
        bus.publish(channel=_SYNC, sender="agent-b", msg_type="text", payload="sync msg")

        assert connection.privmsg.call_count == 2
        calls = connection.privmsg.call_args_list
        call_args = {c[0] for c in calls}
        assert (_irc(_TASKS), "agent-a: task msg") in call_args
        assert (_irc(_SYNC), "agent-b: sync msg") in call_args

    def test_reconnect_clears_old_subscriptions(self) -> None:
        """Calling _setup_bus_subscriptions again clears old subs first."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        conn1 = MagicMock()
        adapter._setup_bus_subscriptions(conn1)
        assert len(adapter._sub_ids) == 1

        # Simulate reconnect: setup called again with new connection
        conn2 = MagicMock()
        adapter._setup_bus_subscriptions(conn2)
        # Should still be 1, not 2 (old sub cleared)
        assert len(adapter._sub_ids) == 1

        # Publish should only forward once (to conn2, not conn1)
        bus.publish(channel=_TASKS, sender="agent-a", msg_type="text", payload="msg")
        conn1.privmsg.assert_not_called()
        conn2.privmsg.assert_called_once_with(_irc(_TASKS), "agent-a: msg")

    def test_shutdown_unsubscribes_from_bus(self) -> None:
        """shutdown() removes all bus subscriptions."""
        adapter = IrcAdapter(channels=[_TASKS, _SYNC])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)
        assert len(adapter._sub_ids) == 2

        adapter.shutdown()
        assert len(adapter._sub_ids) == 0


# ── Outbound Visibility Tests ────────────────────────────────────


class TestOutboundVisibility:
    """Which channels reach IRC, and for how long (M6d-2)."""

    def test_unregistered_channel_is_bridged(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        assert list(adapter._sub_ids) == [_TASKS]
        bus.publish(channel=_TASKS, sender="agent-a", msg_type="text", payload="hi")
        connection.privmsg.assert_called_once_with(_irc(_TASKS), "agent-a: hi")

    def test_public_channel_is_bridged(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(_TASKS, owner="agent-a", visibility="public", namespace=_NS)
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        assert list(adapter._sub_ids) == [_TASKS]

    def test_private_channel_is_never_bridged(self, caplog: pytest.LogCaptureFixture) -> None:
        """Not even when every mapped user may read it: IRC has other members."""
        adapter = IrcAdapter(channels=[_LOCKED], users={"alice": "agent-1"})
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(_LOCKED, owner="agent-1", visibility="private", namespace=_NS)
        adapter.attach(bus)

        connection = MagicMock()
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            adapter._setup_bus_subscriptions(connection)
        adapter._stop_revalidation()

        assert adapter._sub_ids == {}
        assert f"Not bridging mansio channel '{_LOCKED}'" in caplog.text

        bus.publish(channel=_LOCKED, sender="agent-1", msg_type="text", payload="secret")
        connection.privmsg.assert_not_called()

    def test_broadcast_channel_is_bridged(self) -> None:
        adapter = IrcAdapter(channels=["broadcast:all"])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        assert list(adapter._sub_ids) == ["broadcast:all"]

    def test_visibility_is_recomputed_on_reconnect(self) -> None:
        """A channel that turned private is dropped at the next setup."""
        adapter = IrcAdapter(channels=[_LATER])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        conn1 = MagicMock()
        adapter._setup_bus_subscriptions(conn1)
        assert list(adapter._sub_ids) == [_LATER]  # unregistered → public

        bus.create_channel(_LATER, owner="agent-1", visibility="private", namespace=_NS)
        conn2 = MagicMock()
        adapter._setup_bus_subscriptions(conn2)
        adapter._stop_revalidation()

        assert adapter._sub_ids == {}
        bus.publish(channel=_LATER, sender="agent-1", msg_type="text", payload="now private")
        conn1.privmsg.assert_not_called()
        conn2.privmsg.assert_not_called()

    def test_revalidation_unsubscribes_a_channel_that_turns_private(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)
        adapter._stop_revalidation()
        assert list(adapter._sub_ids) == [_TASKS]

        bus.create_channel(_TASKS, owner="agent-a", visibility="private", namespace=_NS)
        with caplog.at_level(logging.WARNING, logger=_LOGGER):
            adapter._revalidate_channels()

        assert adapter._sub_ids == {}
        assert "no longer public" in caplog.text

        bus.publish(channel=_TASKS, sender="agent-a", msg_type="text", payload="after")
        connection.privmsg.assert_not_called()

    def test_revalidation_keeps_a_channel_when_the_check_raises(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A transient read error is not a revocation signal."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)
        adapter._stop_revalidation()

        def boom(ctx, channel):
            raise RuntimeError("backend down")

        monkeypatch.setattr(irc_module.streams, "bridgeable", boom)
        with caplog.at_level(logging.ERROR, logger=_LOGGER):
            adapter._revalidate_channels()

        assert list(adapter._sub_ids) == [_TASKS]
        assert "keeping it" in caplog.text

    def test_revalidation_survives_an_unsubscribe_error(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A failed unsubscribe keeps the handle and does not stop the tick."""
        adapter = IrcAdapter(channels=[_TASKS, _SYNC])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)
        adapter._stop_revalidation()
        assert list(adapter._sub_ids) == [_TASKS, _SYNC]

        bus.create_channel(_TASKS, owner="agent-a", visibility="private", namespace=_NS)
        bus.create_channel(_SYNC, owner="agent-a", visibility="private", namespace=_NS)

        real_unsubscribe = irc_module.streams.unsubscribe
        calls = {"n": 0}

        def flaky(ctx, sub_ids):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("backend unwatch failed")
            real_unsubscribe(ctx, sub_ids)

        monkeypatch.setattr(irc_module.streams, "unsubscribe", flaky)
        with caplog.at_level(logging.ERROR, logger=_LOGGER):
            adapter._revalidate_channels()

        # The first channel kept its handle; the loop still processed the next.
        assert list(adapter._sub_ids) == [_TASKS]
        assert f"could not unsubscribe '{_TASKS}'" in caplog.text

    def test_long_payload_is_truncated_within_the_irc_limit(self) -> None:
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        bus.publish(channel=_TASKS, sender="agent-a", msg_type="text", payload="é" * 400)

        text = connection.privmsg.call_args[0][1]
        encoded = text.encode("utf-8")
        assert len(encoded) <= 400
        assert text.endswith("...")
        assert text.startswith("agent-a: é")

    def test_echo_prevention_survives_the_bridged_subscription(self) -> None:
        """Still skipped: the metadata marker, not the identity mapping."""
        adapter = IrcAdapter(channels=[_TASKS], users={"alice": "alice-agent-1"})
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)

        bus.publish(
            channel=_TASKS,
            sender="alice-agent-1",
            msg_type="text",
            payload="from irc",
            metadata={"source": "irc", "irc_nick": "alice"},
        )

        connection.privmsg.assert_not_called()

    def test_privmsg_is_serialized_by_the_connection_lock(self) -> None:
        """Publisher threads and the reactor share one connection under a lock."""
        adapter = IrcAdapter(channels=[_TASKS])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        connection = MagicMock()
        adapter._setup_bus_subscriptions(connection)
        adapter._stop_revalidation()

        entered = threading.Event()
        release = threading.Event()

        def slow_privmsg(*_args):
            entered.set()
            release.wait(2)

        connection.privmsg.side_effect = slow_privmsg

        adapter._connection_lock.acquire()
        try:
            worker = threading.Thread(
                target=lambda: bus.publish(
                    channel=_TASKS, sender="agent-a", msg_type="text", payload="hi"
                )
            )
            worker.start()
            assert not entered.wait(0.2)  # blocked behind the lock
        finally:
            adapter._connection_lock.release()

        assert entered.wait(2)
        release.set()
        worker.join(2)


# ── Bot Event Tests ──────────────────────────────────────────────


class TestBotEvents:
    """Test internal bot event handlers."""

    def test_on_welcome_joins_channels(self) -> None:
        """Bot joins all mapped IRC channels on connect."""
        adapter = IrcAdapter(channels=[_TASKS, _SYNC])
        bus = Bus(backend=MemoryBackend())
        adapter.attach(bus)

        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        connection = MagicMock()
        connection.server = "localhost"
        connection.get_nickname.return_value = "mansio-bot"
        event = MagicMock()

        bot.on_welcome(connection, event)

        # Verify channels were joined
        join_calls = [c[0][0] for c in connection.join.call_args_list]
        assert _irc(_TASKS) in join_calls
        assert _irc(_SYNC) in join_calls

    def test_on_nicknameinuse_appends_underscore(self) -> None:
        """Nickname collision appends underscore."""
        adapter = IrcAdapter(channels=[_TASKS])

        bot = _IrcBridgeBot(adapter, [("localhost", 6667)], "mansio-bot")

        connection = MagicMock()
        connection.get_nickname.return_value = "mansio-bot"
        event = MagicMock()

        bot.on_nicknameinuse(connection, event)
        connection.nick.assert_called_once_with("mansio-bot_")


# ── Import Guard Tests ───────────────────────────────────────────


class TestImportGuard:
    """Test lazy import behavior in adapters package."""

    def test_lazy_import_irc_adapter(self) -> None:
        """IrcAdapter is importable from mansio.adapters."""
        from mansio.adapters import IrcAdapter

        assert IrcAdapter is not None

    def test_lazy_import_unknown_raises(self) -> None:
        """Unknown attributes raise AttributeError."""
        with pytest.raises(AttributeError, match="has no attribute"):
            from mansio import adapters

            adapters.__getattr__("NonExistentAdapter")
