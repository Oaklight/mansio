"""Default compaction policy for system channels."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mansio.backend_ports import Backend

CompactionPolicy = Callable[["Backend", str], None]


def system_channel_policy(backend: Backend, channel: str) -> None:
    """Auto-compact system channels to prevent unbounded growth.

    Called on every publish as an intentional hook point. No built-in system
    channel currently needs compaction; the hook remains for deployments
    that install their own policy.

    Args:
        backend: The message backend (checked for Compactable support).
        channel: The channel that was just written to.
    """
    return
