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

DEFAULT_CHANNEL = "tasks"
ORIGIN = "board"
NOTIFICATION_INTENT = "FYI_ONLY"
ACTION_INTENT = "REQUIRES_RESPONSE"
DEDUPE_LIMIT = 50

ENTRY_CHANGES = frozenset({"created", "assignee", "status", "edit", "deleted"})
PROJECT_CHANGES = frozenset({"project_archived", "project_deleted", "project_renamed"})

_KEY = r"[A-Z][A-Z0-9]{0,9}"
_ENTRY_RE = re.compile(rf"board:({_KEY})/\1-([1-9][0-9]*)", re.IGNORECASE)
_PROJECT_RE = re.compile(rf"board:({_KEY})", re.IGNORECASE)
_PROJECT_EVENT_RE = re.compile(rf"board:({_KEY})#(archived|deleted|renamed@.+)", re.DOTALL)
_PROJECT_CHANGE_SUFFIX = {
    "project_archived": "archived",
    "project_deleted": "deleted",
    "project_renamed": "renamed@",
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


def project_event_key(project: str, change: str, *, new_name: str | None = None) -> str:
    """Project event key (design 5.2); identical for every publisher."""
    suffix = _PROJECT_CHANGE_SUFFIX.get(change)
    if suffix is None:
        raise ValueError(f"not a project change: {change!r}")
    base = board_ref(project)
    if change == "project_renamed":
        if not new_name:
            raise ValueError("project_renamed needs new_name")
        return f"{base}#{suffix}{new_name}"
    if new_name is not None:
        raise ValueError(f"{change} takes no new_name")
    return f"{base}#{suffix}"


def parse_event_key(key: str) -> tuple[str, str | None, str]:
    """Return ``(project, entry or None, revision-or-change)``.

    Entry keys give the ``updated_at`` revision; project keys give
    ``archived``, ``deleted`` or ``renamed@<name>``.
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
    default: str = DEFAULT_CHANNEL,
) -> str:
    """Project channel from the shared map; unmapped projects use *default*."""
    if channel_map:
        for key, channel in channel_map.items():
            if key.upper() == project.upper():
                return channel
    return default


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
    """Notification metadata (tag block plus ``board_*`` fields)."""
    project, entry = parse_board_ref(ref)
    key_project, key_entry, _ = parse_event_key(event_key)
    if (key_project, key_entry) != (project, entry):
        raise ValueError(f"event key {event_key!r} does not match {ref!r}")
    if entry is None:
        if change not in PROJECT_CHANGES:
            raise ValueError(f"{change!r} is not a project change")
        if rev is not None:
            raise ValueError("project events carry no rev")
    elif change not in ENTRY_CHANGES:
        raise ValueError(f"{change!r} is not an entry change")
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
    return f"{ref} {change}"


def already_announced(
    client: MansioClient, channel: str, ref: str, event_key: str, *, limit: int = DEDUPE_LIMIT
) -> bool:
    """Best-effort dedupe: is *event_key* already in *channel*?

    Reads with ``include_own=True`` so the publisher sees its own earlier
    messages.  It is not a lock: two racing publishers can both publish, and
    consumers must still treat ``board_event`` as the dedupe key.
    """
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
) -> str | None:
    """Publish one board notification; return its id, or ``None`` if skipped.

    The project channel is *channel*, else the map, else ``tasks``.  When *to*
    is a valid user id the same envelope is also sent to the DM channel via
    ``channel_send`` (``dm_send`` cannot carry an intent); the returned id is
    the DM's then.  Every destination is checked for an existing
    ``board_event``, so a rerun does not re-send either message.  Hub calls
    belong to the caller: write the board first, publish second.
    """
    project, _ = parse_board_ref(ref)
    meta = build_envelope(
        ref, change, event_key=event_key, rev=rev, hint=hint, correlation=correlation
    )
    text = _payload(meta["board_ref"], change, hint)
    project_channel = channel or resolve_channel(project, channel_map)
    dm = assignee_dm_channel(client, to)
    sent: str | None = None
    if not already_announced(client, project_channel, ref, event_key):
        sent = client.channel_send(
            project_channel,
            text,
            msg_type="notification",
            metadata=meta,
            intent=intent or NOTIFICATION_INTENT,
        )
    if dm and not already_announced(client, dm, ref, event_key):
        sent = client.channel_send(
            dm,
            text,
            msg_type="notification",
            metadata=meta,
            intent=intent
            or (ACTION_INTENT if change in ("created", "assignee") else NOTIFICATION_INTENT),
        )
    return sent
