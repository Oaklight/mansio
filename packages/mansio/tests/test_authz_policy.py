"""Tests for the shared channel authorization policy (#247 slice 2)."""

from __future__ import annotations

import pytest
from conftest import create_self_namespace
from mansio.authz import ChannelAuthorizer, is_channel_member, is_private_channel, user_involved
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio_core import ACLEntry

NOTEBOOK = "self:alice/notebook"


@pytest.fixture()
def bus():
    b = Bus(MemoryBackend())
    yield b
    b.close()


@pytest.fixture()
def authz(bus):
    return ChannelAuthorizer(bus)


class TestStructuralHelpers:
    def test_private_channels(self) -> None:
        assert is_private_channel("dm:a:b")
        assert not is_private_channel("self:alice/notebook")
        assert not is_private_channel("notebook:alice")
        assert not is_private_channel("memory:alice")
        assert not is_private_channel("general")
        assert not is_private_channel("broadcast:news")
        assert not is_private_channel("_system:agents")

    def test_membership(self) -> None:
        assert not is_channel_member("alice", NOTEBOOK)
        assert is_channel_member("bob", "dm:alice:bob")
        assert is_channel_member("alice", "dm:alice:bob")
        assert not is_channel_member("eve", "dm:alice:bob")
        assert not is_channel_member("notebook", "notebook:alice")
        assert not is_channel_member("alice", "general")

    def test_user_involved(self) -> None:
        assert user_involved("anyone", "general", "other")
        assert user_involved("alice", "dm:alice:bob", "bob")
        assert not user_involved("eve", "dm:alice:bob", "alice")


class TestRead:
    def test_public_channel_is_readable(self, authz) -> None:
        assert authz.can_read("stranger", "general")
        assert authz.can_list_channel("stranger", "general")

    def test_private_channel_requires_membership(self, bus, authz) -> None:
        create_self_namespace(bus, "alice")
        assert authz.can_read("alice", NOTEBOOK)
        assert not authz.can_read("bob", NOTEBOOK)
        assert authz.can_read("bob", "dm:alice:bob")
        assert not authz.can_read("eve", "dm:alice:bob")
        assert not authz.can_list_channel("eve", "dm:alice:bob")

    def test_legacy_cursor_channels_are_closed_to_everyone(self, authz) -> None:
        assert not authz.can_read("alice", "_system:cursors:alice")
        assert not authz.can_read("alice", "_system:cursors:alice:s1")
        assert not authz.can_read("bob", "_system:cursors:alice")
        assert not authz.can_read("bob", "_system:cursors:alice:s1")
        assert not authz.can_read("alice", "_system:agents")
        assert not authz.can_read("alice", "_system:anything-else")

    def test_system_notifications_are_owner_scoped(self, authz) -> None:
        assert authz.can_read("alice", "_system:notifications:alice")
        assert not authz.can_read("bob", "_system:notifications:alice")
        assert not authz.can_read("alice", "_system:notifications:bob")

    def test_system_channels_are_filtered_from_listings(self, authz) -> None:
        names = [
            "general",
            "_system:cursors:alice",
            "_system:cursors:bob",
            "_system:notifications:alice",
            "_system:agents",
        ]
        assert authz.can_list_channels("alice", names) == {
            "general": True,
            "_system:cursors:alice": False,
            "_system:cursors:bob": False,
            "_system:notifications:alice": True,
            "_system:agents": False,
        }
        assert authz.can_list_channels("bob", names) == {
            "general": True,
            "_system:cursors:alice": False,
            "_system:cursors:bob": False,
            "_system:notifications:alice": False,
            "_system:agents": False,
        }


class TestPublish:
    def test_plain_channel_open(self, authz) -> None:
        assert authz.can_publish("anyone", "general")

    def test_private_channels_require_membership(self, bus, authz) -> None:
        create_self_namespace(bus, "alice")
        assert authz.can_publish("alice", NOTEBOOK)
        assert not authz.can_publish("bob", NOTEBOOK)
        assert authz.publish_denial("bob", NOTEBOOK) is not None
        assert authz.can_publish("bob", "dm:alice:bob")
        assert not authz.can_publish("eve", "dm:alice:bob")

    def test_system_channels(self, authz) -> None:
        assert not authz.can_publish("milo", "_system:agents", "presence")
        assert not authz.can_publish("milo", "_system:agents", "chat")
        assert not authz.can_publish("milo", "_system:cursors:milo")
        assert authz.publish_denial("milo", "_system:cursors:milo", "cursor_snapshot") == (
            "Channel '_system:cursors:milo' is reserved for system use"
        )
        assert not authz.can_publish("milo", "_system:cursors:other")
        retired = (
            "Channel '_system:agents' is retired and read-only; "
            "write presence through /v1/presence/heartbeat"
        )
        assert authz.publish_denial("milo", "_system:agents", "presence") == retired
        assert authz.publish_denial("milo", "_system:agents", "chat") == retired

    def test_tableless_backend_still_closes_legacy_cursor_channels(self, tmp_path) -> None:
        from mansio.backends import MaildirBackend

        maildir = Bus(MaildirBackend(str(tmp_path / "maildir")))
        try:
            assert not maildir.subscriptions_supported
            policy = ChannelAuthorizer(maildir)
            assert not policy.can_publish("milo", "_system:cursors:milo")
            assert not policy.can_publish("milo", "_system:cursors:milo:s1", session_id="s1")
            assert not policy.can_publish("milo", "_system:cursors:other")
        finally:
            maildir.close()

    def test_broadcast_owner_and_acl(self, bus, authz) -> None:
        bus.ensure_channel("broadcast:news", owner="alice")
        assert authz.can_publish("alice", "broadcast:news")
        assert not authz.can_publish("bob", "broadcast:news")

        bus.add_acl_entry(ACLEntry(channel="broadcast:news", user_id="bob", permission="member"))
        assert authz.can_publish("bob", "broadcast:news")

        bus.add_acl_entry(ACLEntry(channel="broadcast:news", user_id="carol", permission="read"))
        assert not authz.can_publish("carol", "broadcast:news")


class TestDelete:
    def test_private_channel_members_may_delete(self, bus, authz) -> None:
        create_self_namespace(bus, "alice")
        assert authz.can_delete_channel("alice", NOTEBOOK)
        assert not authz.can_delete_channel("bob", NOTEBOOK)
        assert authz.can_delete_channel("bob", "dm:alice:bob")
        assert not authz.can_delete_channel("eve", "dm:alice:bob")
        assert authz.delete_channel_denial("eve", "dm:alice:bob") == (
            "Token for 'eve' cannot delete channel 'dm:alice:bob'"
        )

    def test_public_and_system_channels_are_closed(self, authz) -> None:
        assert not authz.can_delete_channel("alice", "general")
        assert authz.delete_channel_denial("alice", "general") == (
            "Scoped tokens cannot delete shared channels"
        )
        assert not authz.can_delete_channel("alice", "_system:agents")
        assert "system channel" in authz.delete_channel_denial("alice", "_system:agents")

    def test_message_delete_is_sender_only(self, authz) -> None:
        from mansio_core.types import Message

        msg = Message(
            id="m1",
            channel="general",
            sender="alice",
            msg_type="chat",
            payload="hi",
            timestamp="2026-01-01T00:00:00Z",
        )
        assert authz.can_delete_message("alice", msg)
        assert not authz.can_delete_message("bob", msg)
        assert not authz.can_delete_message("alice", None)


class TestManageAcl:
    def test_owner_may_manage(self, bus, authz) -> None:
        bus.create_channel("ch", "alice", visibility="private")
        assert authz.can_manage_acl("alice", "ch")
        assert not authz.can_manage_acl("bob", "ch")

    def test_manage_grant_is_honored(self, bus, authz) -> None:
        bus.create_channel("ch", "alice", visibility="private")
        bus.add_acl_entry(ACLEntry(channel="ch", user_id="bob", permission="manage"))
        assert authz.can_manage_acl("bob", "ch")
