"""Board bridge reference, event-key and envelope helpers (no hub calls)."""

from __future__ import annotations

import pytest
from mansio_client import board
from mansio_client.board import (
    already_announced,
    board_ref,
    build_envelope,
    entry_event_key,
    notify_board_event,
    parse_board_ref,
    parse_event_key,
    project_event_key,
    resolve_channel,
)

REV = "2026-12-05T13:50:00.123456+00:00"


class FakeMsg:
    def __init__(self, metadata):
        self.metadata = metadata


class FakeClient:
    _user_id = "tester2"

    def __init__(self):
        self.sent = []
        self.store = {}

    @staticmethod
    def _dm_channel(a, b):
        p = sorted([a, b])
        return f"dm:{p[0]}:{p[1]}"

    def channel_read(self, channel, limit=10, include_own=True, **filters):
        assert include_own is True
        return [FakeMsg(m) for m in self.store.get(channel, [])]

    def channel_send(
        self, channel, content, msg_type="chat", metadata=None, parent_id=None, intent=None
    ):
        self.sent.append((channel, content, msg_type, metadata, intent))
        self.store.setdefault(channel, []).append(metadata)
        return f"id-{len(self.sent)}"


@pytest.mark.parametrize("ref", ["board:KAN/KAN-12", "board:kan/kan-12", "board:A1/A1-1"])
def test_entry_ref_parses_and_canonicalises(ref):
    project, entry = parse_board_ref(ref)
    assert board_ref(project, entry) == f"board:{project}/{entry}"


@pytest.mark.parametrize(
    "ref",
    [
        "board:KAN/KAN-0",
        "board:KAN/OPS-1",
        "board:KAN/KAN-01",
        "board:1KAN",
        "board:KAN/",
        "board:KAN#archived",
        "board:KAN/KAN-1@x",
        "board:ABCDEFGHIJK",
        "KAN-12",
        "board:Kanban Board",
        "board:KAN\n",
        "",
    ],
)
def test_bad_refs_rejected(ref):
    with pytest.raises(ValueError):
        parse_board_ref(ref)


def test_project_ref_and_builders():
    assert parse_board_ref("board:kan") == ("KAN", None)
    assert board_ref("kan") == "board:KAN"
    with pytest.raises(ValueError):
        board_ref("KAN", "OPS-1")


def test_event_keys_round_trip():
    ek = entry_event_key("board:KAN/KAN-12", REV)
    assert ek == f"board:KAN/KAN-12@{REV}"
    assert parse_event_key(ek) == ("KAN", "KAN-12", REV)
    assert project_event_key("KAN", "project_archived") == "board:KAN#archived"
    assert project_event_key("KAN", "project_deleted") == "board:KAN#deleted"
    rk = project_event_key("KAN", "project_renamed", new_name="Kanban Board")
    assert rk == "board:KAN#renamed@Kanban Board"
    assert parse_event_key(rk) == ("KAN", None, "renamed@Kanban Board")


@pytest.mark.parametrize(
    "key",
    ["board:KAN#renamed@", "board:KAN#other", "board:KAN/KAN-1", "board:KAN/KAN-1@", "board:KAN@x"],
)
def test_bad_event_keys(key):
    with pytest.raises(ValueError):
        parse_event_key(key)


def test_project_key_arguments_validated():
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_renamed")
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_archived", new_name="x")
    with pytest.raises(ValueError):
        project_event_key("KAN", "status")


def test_entry_envelope_matches_design():
    ek = entry_event_key("board:KAN/KAN-12", REV)
    meta = build_envelope(
        "board:KAN/KAN-12",
        "status",
        event_key=ek,
        rev=REV,
        hint={"from": "in_progress", "to": "done"},
        correlation="c1",
    )
    assert meta == {
        "schema_version": 1,
        "kind": "status",
        "project": "KAN",
        "task": "KAN-12",
        "board_ref": "board:KAN/KAN-12",
        "board_event": ek,
        "board_rev": REV,
        "board_change": "status",
        "board_hint": {"from": "in_progress", "to": "done"},
        "origin": "board",
        "correlation": "c1",
    }
    assert build_envelope("board:KAN/KAN-12", "created", event_key=ek)["kind"] == "task"


def test_project_envelope_has_no_task_or_rev():
    ek = project_event_key("KAN", "project_renamed", new_name="B")
    meta = build_envelope(
        "board:KAN", "project_renamed", event_key=ek, hint={"from": "A", "to": "B"}
    )
    assert "task" not in meta and "board_rev" not in meta
    assert meta["kind"] == "status" and meta["board_hint"] == {"from": "A", "to": "B"}
    with pytest.raises(ValueError):
        build_envelope("board:KAN", "status", event_key=ek)
    with pytest.raises(ValueError):
        build_envelope("board:KAN", "project_renamed", event_key=ek, rev=REV)


def test_envelope_rejects_mismatched_key_and_change():
    with pytest.raises(ValueError):
        build_envelope(
            "board:KAN/KAN-12", "status", event_key=entry_event_key("board:KAN/KAN-13", REV)
        )
    with pytest.raises(ValueError):
        build_envelope(
            "board:KAN/KAN-12",
            "project_archived",
            event_key=entry_event_key("board:KAN/KAN-12", REV),
        )


def test_resolve_channel():
    assert resolve_channel("KAN", {"KAN": "kan-tasks"}) == "kan-tasks"
    assert resolve_channel("kan", {"KAN": "kan-tasks"}) == "kan-tasks"
    assert resolve_channel("OPS", {"KAN": "kan-tasks"}) == "tasks"
    assert resolve_channel("OPS") == "tasks"


def test_notify_publishes_to_project_channel_without_title():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    mid = notify_board_event(
        c,
        "board:KAN/KAN-12",
        "status",
        event_key=ek,
        rev=REV,
        hint={"from": "a", "to": "b"},
        channel_map={"KAN": "kan-tasks"},
    )
    assert mid == "id-1"
    channel, text, msg_type, meta, intent = c.sent[0]
    assert (channel, msg_type, intent) == ("kan-tasks", "notification", "FYI_ONLY")
    assert text == "board:KAN/KAN-12 status: a -> b"
    assert meta["origin"] == "board"


def test_dedupe_skips_repeat():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    assert notify_board_event(c, "board:KAN/KAN-12", "edit", event_key=ek, rev=REV)
    assert notify_board_event(c, "board:KAN/KAN-12", "edit", event_key=ek, rev=REV) is None
    assert len(c.sent) == 1
    assert already_announced(c, "tasks", "board:KAN/KAN-12", ek)
    assert not already_announced(
        c, "tasks", "board:KAN/KAN-12", entry_event_key("board:KAN/KAN-12", "z")
    )


def test_assignment_dm_uses_channel_send_with_requires_response():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "assignee", event_key=ek, rev=REV, to="claude")
    assert [s[0] for s in c.sent] == ["tasks", "dm:claude:tester2"]
    assert [s[4] for s in c.sent] == ["FYI_ONLY", "REQUIRES_RESPONSE"]
    assert c.sent[1][2] == "notification"
    # rerun re-sends neither
    assert (
        notify_board_event(c, "board:KAN/KAN-12", "assignee", event_key=ek, rev=REV, to="claude")
        is None
    )
    assert len(c.sent) == 2


def test_dm_only_missing_when_project_message_already_sent():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "created", event_key=ek, rev=REV)
    assert notify_board_event(c, "board:KAN/KAN-12", "created", event_key=ek, rev=REV, to="claude")
    assert [s[0] for s in c.sent] == ["tasks", "dm:claude:tester2"]


def test_invalid_assignee_goes_to_project_channel_only():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "assignee", event_key=ek, rev=REV, to="Some One!")
    assert [s[0] for s in c.sent] == ["tasks"]


def test_non_assignment_dm_is_fyi():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "status", event_key=ek, rev=REV, to="claude")
    assert c.sent[1][4] == "FYI_ONLY"


def test_project_event_dedupe_reads_by_project():
    c = FakeClient()
    ek = project_event_key("KAN", "project_archived")
    assert notify_board_event(c, "board:KAN", "project_archived", event_key=ek)
    assert notify_board_event(c, "board:KAN", "project_archived", event_key=ek) is None


def test_module_has_no_hub_dependency():
    assert not hasattr(board, "toolregistry_hub")
