"""``[mansio:v1 ...]`` tags generated locally for injected messages.

A tag is metadata, not an acknowledgment.  The sender of the text marks a
message read only after its own delivery succeeds; a tag in a message body
never drives that decision.  Body text goes through the shared sanitizer, so
a forged ``[mansio:`` sequence is escaped and cannot be mistaken for a tag.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .tier import MAX_STEER_CHARS, Tier

MAX_MESSAGE_CHARS = MAX_STEER_CHARS


def _safe_text(value: object, *, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Escape control characters, forged tags, and cap one message field."""
    text = str(value)
    truncated = len(text) > limit
    if truncated:
        text = text[:limit]
    escaped = "".join(
        char
        if char in "\n\t" or char.isprintable()
        else f"\\x{ord(char):04x}"
        if ord(char) <= 0xFFFF
        else f"\\U{ord(char):08x}"
        for char in text
    )
    escaped = escaped.replace("[mansio:", "\\[mansio:")
    if truncated:
        escaped += "…[truncated]"
    return escaped


def _tag_value(value: object) -> str:
    """Render one tag field without whitespace or a nested tag opener."""
    return _safe_text(value, limit=128).replace(" ", "%20")


@dataclass(frozen=True)
class MansioTag:
    """The locally generated tag for one message."""

    tier: Tier
    message_id: str
    channel: str
    sender: str
    session: str | None = None

    def render(self) -> str:
        """Return the canonical ``[mansio:v1 ...]`` string."""
        tier = _tag_value(self.tier.value)
        parts = [
            f"tier={tier}",
            f"id={_tag_value(self.message_id)}",
            f"ch={_tag_value(self.channel)}",
            f"from={_tag_value(self.sender)}",
            f"session={_tag_value(self.session or '')}",
        ]
        return f"[mansio:v1 {' '.join(parts)}]"


def tag_for_message(
    message: Any,
    channel: str,
    tier: Tier | str,
    session_id: str | None = None,
) -> MansioTag:
    """Build a tag from a message's wire fields."""
    return MansioTag(
        tier=Tier.from_value(tier),
        message_id=str(getattr(message, "id", "")),
        channel=channel,
        sender=str(getattr(message, "sender", "unknown")),
        session=session_id,
    )


def unique_messages(
    messages: Iterable[tuple[str, Any]],
    seen: set[str] | None = None,
) -> list[tuple[str, Any]]:
    """Return messages in order, skipping ids already in *seen*.

    When *seen* is supplied it is updated with each returned message id, so
    repeated calls can use one dedupe set.  Ids are the dedupe key; an empty
    or missing id is kept, since it cannot collide with a real id.
    """
    known = set() if seen is None else seen
    result: list[tuple[str, Any]] = []
    for channel, message in messages:
        message_id = str(getattr(message, "id", ""))
        if message_id and message_id in known:
            continue
        if message_id:
            known.add(message_id)
        result.append((channel, message))
    return result


def format_tagged_wakeup(
    messages: Iterable[tuple[str, Any]],
    tier: Tier | str,
    session_id: str | None = None,
    *,
    seen: set[str] | None = None,
) -> str:
    """Render wake text with per-tier injection size and local tags.

    ``steer`` injects the full sanitized body, ``aside`` a short preview, and
    ``nextTurn`` only an id pointer.  Every line carries a generated tag; a
    ``[mansio:`` sequence in the body is escaped by :func:`_safe_text`.
    """
    resolved = Tier.from_value(tier)
    selected = unique_messages(messages, seen)
    header = f"[mansio] Wakeup: {len(selected)} new message(s) were consumed."
    lines = [
        header,
        "Handle them before stopping. Use mansio_read for older history.",
        f"[mansio] tier: {resolved.value}",
        "",
    ]
    policy = resolved.injection
    for channel, message in selected:
        tag = tag_for_message(message, channel, resolved, session_id)
        lines.append(tag.render())
        lines.append(f"--- #{_safe_text(channel)} id={_safe_text(tag.message_id)} ---")
        if policy.mode == "pointer":
            lines.append(
                f"{_safe_text(tag.sender)}: id pointer only; call mansio_read for the body."
            )
            continue
        payload = _safe_text(getattr(message, "payload", ""), limit=policy.max_chars)
        if (
            policy.mode == "preview"
            and len(str(getattr(message, "payload", ""))) > policy.max_chars
        ):
            payload += "…[truncated]"
        lines.append(f"{_safe_text(tag.sender)}: {payload}")
    if session_id is not None:
        lines.append(f"[mansio] session: {_safe_text(session_id)}")
    return "\n".join(lines)
