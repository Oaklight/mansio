"""Resolve send channel names against the visible namespaced streams.

The server accepts namespaced and structural addresses on send, but rejects
plain channel names. Resolution reads the visible channel list only; it never
guesses an address or changes server state.
"""

from __future__ import annotations

from typing import Any

from mansio_core.types import split_namespace_stream

__all__ = ["ChannelAddressError", "resolve_send_channel"]


class ChannelAddressError(ValueError):
    """Raised when a plain channel name cannot name one send address."""


def resolve_send_channel(client: Any, channel: str) -> str:
    """Return a usable send address for *channel*.

    Already namespaced (``<namespace>/<stream>``) and structural names
    (``dm:``, ``broadcast:``, ``_system:`` of any colon form) are returned
    unchanged. A plain name is resolved against
    ``client.channel_list(detail=False, include_system=False)``: exactly one
    namespaced stream whose stream part equals the plain name wins. Zero
    matches raise :class:`ChannelAddressError` with an actionable message;
    several matches raise it with the candidate addresses. The function never
    guesses by prefix and never mutates server state.

    Args:
        client: Client exposing a ``channel_list`` method.
        channel: Channel name or address supplied by the caller.

    Returns:
        The address to pass to ``channel_send``.

    Raises:
        ChannelAddressError: No unique namespaced stream matches a plain name.
    """
    if split_namespace_stream(channel) is not None:
        return channel
    # Structural channels carry at least one colon, possibly several
    # (``dm:user:session``, ``_system:cursors:user:session``).
    if ":" in channel:
        return channel

    candidates = []
    for name in client.channel_list(detail=False, include_system=False):
        parts = split_namespace_stream(name)
        if parts is not None and parts[1] == channel:
            candidates.append(name)

    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ChannelAddressError(
            f"cannot send to plain channel {channel!r}: no visible namespaced "
            f"stream has that name; use a '<namespace>/<stream>' address "
            "(run 'mansio namespace list' to discover addresses)"
        )
    listed = ", ".join(repr(name) for name in sorted(candidates))
    raise ChannelAddressError(
        f"ambiguous send channel {channel!r}: {len(candidates)} visible "
        f"namespaced streams match ({listed}); use one of these "
        "'<namespace>/<stream>' addresses"
    )
