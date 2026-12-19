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
        items = list(self.store.get(channel, []))
        for field in ("task", "project"):
            wanted = filters.get(field)
            if wanted is not None:
                items = [m for m in items if m.get(field) == wanted]
        return [FakeMsg(m) for m in reversed(items[-limit:])]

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
    ak = project_event_key("KAN", "project_archived")
    assert ak == "board:KAN#archived"
    assert parse_event_key(ak) == ("KAN", None, "archived")
    ck = project_event_key("KAN", "project_created", created_at=REV)
    assert ck == f"board:KAN#created@{REV}"
    assert parse_event_key(ck) == ("KAN", None, f"created@{REV}")
    dk = project_event_key("KAN", "project_deleted", retired_at=REV)
    assert dk == f"board:KAN#deleted@{REV}"
    assert parse_event_key(dk) == ("KAN", None, f"deleted@{REV}")
    rk = project_event_key("KAN", "project_renamed", new_name="Kanban Board")
    assert rk == "board:KAN#renamed@Kanban Board"
    assert parse_event_key(rk) == ("KAN", None, "renamed@Kanban Board")


@pytest.mark.parametrize(
    "key",
    [
        "board:KAN#renamed@",
        "board:KAN#other",
        "board:KAN#deleted",
        "board:KAN#created",
        "board:KAN#deleted@",
        "board:KAN#created@",
        "board:KAN#archived@x",
        "board:KAN/KAN-1",
        "board:KAN/KAN-1@",
        "board:KAN@x",
    ],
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
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_created")
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_deleted")
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_created", created_at="")
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_deleted", retired_at="   ")
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_created", created_at=REV, retired_at=REV)
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_deleted", retired_at=REV, created_at=REV)
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_archived", retired_at=REV)
    with pytest.raises(ValueError):
        project_event_key("KAN", "project_renamed", new_name="B", created_at=REV)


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


def test_project_created_and_deleted_envelopes_are_status_changes():
    for change, key in [
        ("project_created", project_event_key("KAN", "project_created", created_at=REV)),
        (
            "project_deleted",
            project_event_key("KAN", "project_deleted", retired_at=REV),
        ),
    ]:
        meta = build_envelope("board:KAN", change, event_key=key)
        assert meta["kind"] == "status"
        assert meta["board_change"] == change
        assert meta["board_event"] == key
        assert "task" not in meta and "board_rev" not in meta
        with pytest.raises(ValueError):
            build_envelope("board:KAN", change, event_key=key, rev=REV)


def test_project_envelope_rejects_key_for_a_different_change():
    created = project_event_key("KAN", "project_created", created_at=REV)
    deleted = project_event_key("KAN", "project_deleted", retired_at=REV)
    with pytest.raises(ValueError):
        build_envelope("board:KAN", "project_created", event_key=deleted)
    with pytest.raises(ValueError):
        build_envelope("board:KAN", "project_deleted", event_key=created)
    with pytest.raises(ValueError):
        build_envelope(
            "board:KAN",
            "project_archived",
            event_key=project_event_key("KAN", "project_archived") + "@x",
        )


def test_entry_rev_must_match_event_key_revision():
    ek = entry_event_key("board:KAN/KAN-12", REV)
    with pytest.raises(ValueError):
        build_envelope("board:KAN/KAN-12", "edit", event_key=ek, rev="other")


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
    assert resolve_channel("KAN", {"KAN": "project:kan/tasks"}) == "project:kan/tasks"
    assert resolve_channel("kan", {"KAN": "project:kan/tasks"}) == "project:kan/tasks"
    assert resolve_channel("OPS", {"KAN": "project:kan/tasks"}) == "project:ops/tasks"
    assert resolve_channel("OPS") == "project:ops/tasks"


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
        channel_map={"KAN": "project:kan/tasks"},
    )
    assert mid == "id-1"
    channel, text, msg_type, meta, intent = c.sent[0]
    assert (channel, msg_type, intent) == ("project:kan/tasks", "notification", "FYI_ONLY")
    assert text == "board:KAN/KAN-12 status: a -> b"
    assert meta["origin"] == "board"


def test_dedupe_skips_repeat():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    assert notify_board_event(c, "board:KAN/KAN-12", "edit", event_key=ek, rev=REV)
    assert notify_board_event(c, "board:KAN/KAN-12", "edit", event_key=ek, rev=REV) is None
    assert len(c.sent) == 1
    assert already_announced(c, "project:kan/tasks", "board:KAN/KAN-12", ek)
    assert not already_announced(
        c, "project:kan/tasks", "board:KAN/KAN-12", entry_event_key("board:KAN/KAN-12", "z")
    )


def test_assignment_dm_uses_channel_send_with_requires_response():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "assignee", event_key=ek, rev=REV, to="claude")
    assert [s[0] for s in c.sent] == ["project:kan/tasks", "dm:claude:tester2"]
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
    assert [s[0] for s in c.sent] == ["project:kan/tasks", "dm:claude:tester2"]


def test_invalid_assignee_goes_to_project_channel_only():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "assignee", event_key=ek, rev=REV, to="Some One!")
    assert [s[0] for s in c.sent] == ["project:kan/tasks"]


def test_non_assignment_dm_is_fyi():
    c = FakeClient()
    ek = entry_event_key("board:KAN/KAN-12", REV)
    notify_board_event(c, "board:KAN/KAN-12", "status", event_key=ek, rev=REV, to="claude")
    assert c.sent[1][4] == "FYI_ONLY"


def test_project_event_dedupe_reads_by_project():
    c = FakeClient()
    keys = [
        project_event_key("KAN", "project_created", created_at=REV),
        project_event_key("KAN", "project_archived"),
        project_event_key("KAN", "project_deleted", retired_at=REV),
    ]
    changes = ["project_created", "project_archived", "project_deleted"]
    for change, key in zip(changes, keys, strict=True):
        assert notify_board_event(c, "board:KAN", change, event_key=key)
        assert notify_board_event(c, "board:KAN", change, event_key=key) is None
    assert len(c.sent) == 3


def test_project_event_rejects_dm_target():
    c = FakeClient()
    ek = project_event_key("KAN", "project_created", created_at=REV)
    with pytest.raises(ValueError):
        notify_board_event(c, "board:KAN", "project_created", event_key=ek, to="claude")
    assert c.sent == []


def test_project_payloads_are_human_readable():
    c = FakeClient()
    for change, key, expected in [
        (
            "project_created",
            project_event_key("KAN", "project_created", created_at=REV),
            "board:KAN created",
        ),
        (
            "project_archived",
            project_event_key("KAN", "project_archived"),
            "board:KAN archived",
        ),
        (
            "project_deleted",
            project_event_key("KAN", "project_deleted", retired_at=REV),
            "board:KAN deleted",
        ),
    ]:
        notify_board_event(c, "board:KAN", change, event_key=key)
        assert c.sent[-1][1] == expected


def test_dedupe_window_saturates_and_explicit_limit_keeps_event():
    c = FakeClient()
    ref = "board:KAN/KAN-12"
    keys = [entry_event_key(ref, f"rev-{i:02d}") for i in range(51)]
    for key in keys:
        assert notify_board_event(c, ref, "edit", event_key=key, rev=key.rsplit("@", 1)[1])
    assert len(c.sent) == 51

    # The default window sees only the newest 50, so the first key is evicted
    # and a rerun re-publishes it.
    assert not already_announced(c, "project:kan/tasks", ref, keys[0])
    assert already_announced(c, "project:kan/tasks", ref, keys[0], limit=51)
    assert (
        notify_board_event(c, ref, "edit", event_key=keys[0], rev="rev-00", dedupe_limit=100)
        is None
    )
    assert len(c.sent) == 51
    assert notify_board_event(c, ref, "edit", event_key=keys[0], rev="rev-00") is not None
    assert len(c.sent) == 52


def test_dedupe_limit_must_be_positive():
    c = FakeClient()
    ref = "board:KAN/KAN-12"
    ek = entry_event_key(ref, REV)
    with pytest.raises(ValueError):
        already_announced(c, "project:kan/tasks", ref, ek, limit=0)
    with pytest.raises(ValueError):
        notify_board_event(c, ref, "edit", event_key=ek, rev=REV, dedupe_limit=0)


def test_module_has_no_hub_dependency():
    assert not hasattr(board, "toolregistry_hub")
