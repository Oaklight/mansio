"""Mansio-side helpers for the board bridge (``design/BOARD_BRIDGE.md``).

Pure reference, event-key and envelope logic plus one publisher.  Nothing here
calls the board hub, reads the board, or registers an MCP tool: a notification
is a pointer ("KAN-12 changed; look"), never the source of truth.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from mansio_client.agent.config import is_valid_user_id
from mansio_client.client import MansioClient

DEFAULT_STREAM = "tasks"
ORIGIN = "board"
NOTIFICATION_INTENT = "FYI_ONLY"
ACTION_INTENT = "REQUIRES_RESPONSE"
DEDUPE_LIMIT = 50

ENTRY_CHANGES = frozenset({"created", "assignee", "status", "edit", "deleted"})
PROJECT_CHANGES = frozenset(
    {"project_created", "project_archived", "project_deleted", "project_renamed"}
)

_KEY = r"[A-Z][A-Z0-9]{0,9}"
_ENTRY_RE = re.compile(rf"board:({_KEY})/\1-([1-9][0-9]*)", re.IGNORECASE)
_PROJECT_RE = re.compile(rf"board:({_KEY})", re.IGNORECASE)
_PROJECT_EVENT_RE = re.compile(
    rf"board:({_KEY})#(archived|created@.+|deleted@.+|renamed@.+)", re.DOTALL
)
_PROJECT_KEY_PREFIX = {
    "project_created": "created@",
    "project_archived": "archived",
    "project_deleted": "deleted@",
    "project_renamed": "renamed@",
}
_PROJECT_PAYLOAD = {
    "project_created": "created",
    "project_archived": "archived",
    "project_deleted": "deleted",
}


def board_ref(project: str, entry: str | None = None) -> str:
    """Canonical reference: ``board:KAN`` or ``board:KAN/KAN-12``."""
    key = project.upper()
    if not _PROJECT_RE.fullmatch(f"board:{key}"):
        raise ValueError(f"invalid board project key: {project!r}")
    if entry is None:
        return f"board:{key}"
    ref = f"board:{key}/{entry.upper()}"
    if not _ENTRY_RE.fullmatch(ref):
        raise ValueError(f"invalid board entry {entry!r} for project {key}")
    return ref


def parse_board_ref(ref: str) -> tuple[str, str | None]:
    """Return ``(project, entry or None)``; any case in, upper-case out.

    Names are never accepted, and ``#``/``@`` (event keys) are rejected.
    """
    match = _ENTRY_RE.fullmatch(ref)
    if match:
        return match.group(1).upper(), f"{match.group(1)}-{match.group(2)}".upper()
    match = _PROJECT_RE.fullmatch(ref)
    if match:
        return match.group(1).upper(), None
    raise ValueError(f"invalid board reference: {ref!r}")


def entry_event_key(ref: str, updated_at: str) -> str:
    """``<board_ref>@<updated_at>`` for an entry revision."""
    project, entry = parse_board_ref(ref)
    if entry is None:
        raise ValueError("entry event key needs an entry reference")
    if not updated_at:
        raise ValueError("updated_at must be non-empty")
    return f"{board_ref(project, entry)}@{updated_at}"


def _non_empty_revision(value: str | None, name: str) -> str:
    """Return *value* or raise; revisions are opaque non-empty strings."""
    if not value or not value.strip():
        raise ValueError(f"{name} must be non-empty")
    return value


def project_event_key(
    project: str,
    change: str,
    *,
    new_name: str | None = None,
    retired_at: str | None = None,
    created_at: str | None = None,
) -> str:
    """Project event key (design 5.2); identical for every publisher.

    ``project_created`` requires the hub's *created_at* and ``project_deleted``
    requires *retired_at*: the revision makes delete/recreate/delete sequences
    distinct instead of collapsing onto one fixed key.  ``project_archived``
    stays fixed because archive is terminal, and ``project_renamed`` keeps
    ``#renamed@<new_name>``.

    Raises:
        ValueError: If *change* is not a project change, a required revision is
            missing, or a revision/name is supplied for a change that does not
            take it.
    """
    if change not in PROJECT_CHANGES:
        raise ValueError(f"not a project change: {change!r}")
    base = board_ref(project)
    if change == "project_created":
        if new_name is not None or retired_at is not None:
            raise ValueError("project_created takes only created_at")
        return f"{base}#created@{_non_empty_revision(created_at, 'created_at')}"
    if change == "project_deleted":
        if new_name is not None or created_at is not None:
            raise ValueError("project_deleted takes only retired_at")
        return f"{base}#deleted@{_non_empty_revision(retired_at, 'retired_at')}"
    if change == "project_archived":
        if new_name is not None or retired_at is not None or created_at is not None:
            raise ValueError("project_archived takes no revision or name")
        return f"{base}#archived"
    if not new_name:
        raise ValueError("project_renamed needs new_name")
    if retired_at is not None or created_at is not None:
        raise ValueError("project_renamed takes only new_name")
    return f"{base}#renamed@{new_name}"


def parse_event_key(key: str) -> tuple[str, str | None, str]:
    """Return ``(project, entry or None, revision-or-change)``.

    Entry keys give the ``updated_at`` revision.  Project keys give
    ``archived``, ``created@<created_at>``, ``deleted@<retired_at>`` or
    ``renamed@<name>``; the revision-bearing forms are required.
    """
    match = _PROJECT_EVENT_RE.fullmatch(key)
    if match:
        return match.group(1), None, match.group(2)
    ref, sep, rev = key.partition("@")
    if not sep or not rev:
        raise ValueError(f"invalid board event key: {key!r}")
    project, entry = parse_board_ref(ref)
    if entry is None:
        raise ValueError(f"invalid board event key: {key!r}")
    return project, entry, rev


def resolve_channel(
    project: str,
    channel_map: Mapping[str, str] | None = None,
    *,
    default: str = DEFAULT_STREAM,
) -> str:
    """Return the project's canonical ``project:<name>/<stream>`` address.

    A mapped project returns its mapping value, which must already be a full
    stream address.  An unmapped project gets ``project:<name>/tasks``.
    """
    if channel_map:
        for key, channel in channel_map.items():
            if key.upper() == project.upper():
                return channel
    return f"project:{project.lower()}/{default}"


def assignee_dm_channel(client: MansioClient, assignee: str | None) -> str | None:
    """DM channel for *assignee*, or ``None`` if it is not a valid user id.

    The hub assignee is free text, and whether the user exists is not checked.
    """
    if not assignee or not is_valid_user_id(assignee):
        return None
    return client._dm_channel(client._user_id, assignee)


def build_envelope(
    ref: str,
    change: str,
    *,
    event_key: str,
    rev: str | None = None,
    hint: Mapping[str, str] | None = None,
    correlation: str | None = None,
) -> dict:
    """Notification metadata (tag block plus ``board_*`` fields).

    Project events (including ``project_created``) are state changes and use
    ``kind="status"``; they carry no ``task`` and no ``board_rev`` because the
    revision lives in ``board_event``.  Entry events may carry *rev*, and it
    must equal the revision in *event_key*.
    """
    project, entry = parse_board_ref(ref)
    key_project, key_entry, key_revision = parse_event_key(event_key)
    if (key_project, key_entry) != (project, entry):
        raise ValueError(f"event key {event_key!r} does not match {ref!r}")
    if entry is None:
        if change not in PROJECT_CHANGES:
            raise ValueError(f"{change!r} is not a project change")
        if rev is not None:
            raise ValueError("project events carry no rev")
        prefix = _PROJECT_KEY_PREFIX[change]
        if change == "project_archived":
            matches = key_revision == prefix
        else:
            matches = key_revision.startswith(prefix) and len(key_revision) > len(prefix)
        if not matches:
            raise ValueError(f"event key {event_key!r} does not match change {change!r}")
    elif change not in ENTRY_CHANGES:
        raise ValueError(f"{change!r} is not an entry change")
    elif rev is not None and rev != key_revision:
        raise ValueError(f"rev {rev!r} does not match event key revision {key_revision!r}")
    meta: dict = {
        "schema_version": 1,
        "kind": "task" if change in ("created", "assignee") else "status",
        "project": project,
        "board_ref": board_ref(project, entry),
        "board_event": event_key,
        "board_change": change,
        "origin": ORIGIN,
    }
    if entry is not None:
        meta["task"] = entry
        if rev is not None:
            meta["board_rev"] = rev
    if hint:
        meta["board_hint"] = dict(hint)
    if correlation:
        meta["correlation"] = correlation
    return meta


def _payload(ref: str, change: str, hint: Mapping[str, str] | None) -> str:
    """One-line pointer; entry titles and content are never copied."""
    if hint and "from" in hint and "to" in hint:
        if change == "project_renamed":
            return f'{ref} renamed: "{hint["from"]}" -> "{hint["to"]}"'
        return f"{ref} {change}: {hint['from']} -> {hint['to']}"
    verb = _PROJECT_PAYLOAD.get(change)
    if verb is not None:
        return f"{ref} {verb}"
    return f"{ref} {change}"


def already_announced(
    client: MansioClient, channel: str, ref: str, event_key: str, *, limit: int = DEDUPE_LIMIT
) -> bool:
    """Best-effort dedupe: is *event_key* in the newest *limit* messages?

    Reads with ``include_own=True`` so the publisher sees its own earlier
    messages, filtered to the entry's ``task`` or the project's ``project``
    tag.  Only the newest *limit* matching messages are inspected: once a
    channel is busy enough that the event is older than that window, the
    check misses it and a rerun can publish a duplicate.  Raise *limit* for
    busy channels; the default is :data:`DEDUPE_LIMIT`.

    This is not a lock: two racing publishers can both publish, and consumers
    must still treat ``board_event`` as the dedupe key.

    Raises:
        ValueError: If *limit* is less than one.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    project, entry = parse_board_ref(ref)
    messages = client.channel_read(
        channel,
        limit=limit,
        include_own=True,
        task=entry,
        project=None if entry else project,
    )
    return any((m.metadata or {}).get("board_event") == event_key for m in messages)


def notify_board_event(
    client: MansioClient,
    ref: str,
    change: str,
    *,
    event_key: str,
    rev: str | None = None,
    channel: str | None = None,
    channel_map: Mapping[str, str] | None = None,
    to: str | None = None,
    intent: str | None = None,
    hint: Mapping[str, str] | None = None,
    correlation: str | None = None,
    dedupe_limit: int = DEDUPE_LIMIT,
) -> str | None:
    """Publish one board notification; return its id, or ``None`` if skipped.

    The project channel is *channel*, else the map, else the project's
    ``project:<name>/tasks`` stream.  When *to*
    is a valid user id the same envelope is also sent to the DM channel via
    ``channel_send`` (``dm_send`` cannot carry an intent); the returned id is
    the DM's then.  Every destination is checked for an existing
    ``board_event`` within *dedupe_limit* newest messages, so a rerun does not
    re-send either message.  That check is best-effort, not a lock: a busy
    channel can push the key out of the inspected window, and two racing
    publishers can both send.  Raise *dedupe_limit* for busy channels.
    Project events take no *to*: they are state changes, not assignments.

    Hub calls belong to the caller: write the board first, publish second.

    Raises:
        ValueError: If *dedupe_limit* is less than one, a project event is
            given *to*, or the envelope arguments are inconsistent.
    """
    if dedupe_limit < 1:
        raise ValueError("dedupe_limit must be at least 1")
    project, entry = parse_board_ref(ref)
    if entry is None and to is not None:
        raise ValueError("project events do not take an assignee DM")
    meta = build_envelope(
        ref, change, event_key=event_key, rev=rev, hint=hint, correlation=correlation
    )
    text = _payload(meta["board_ref"], change, hint)
    project_channel = channel or resolve_channel(project, channel_map)
    dm = assignee_dm_channel(client, to)
    sent: str | None = None
    if not already_announced(client, project_channel, ref, event_key, limit=dedupe_limit):
        sent = client.channel_send(
            project_channel,
            text,
            msg_type="notification",
            metadata=meta,
            intent=intent or NOTIFICATION_INTENT,
        )
    if dm and not already_announced(client, dm, ref, event_key, limit=dedupe_limit):
        sent = client.channel_send(
            dm,
            text,
            msg_type="notification",
            metadata=meta,
            intent=intent
            or (ACTION_INTENT if change in ("created", "assignee") else NOTIFICATION_INTENT),
        )
    return sent
