"""Shared wire types and contracts for mansio.

This package is the shared kernel: domain value objects, wire DTOs and the
client-side Transport protocol.  The server runtime (Bus, backends,
authorization, use cases, Principal) and the network adapters live in
:mod:`mansio`.
"""

from __future__ import annotations

__version__ = "0.3.0.dev1"

from mansio_core.types import (
    ALLOWED_PERMISSIONS,
    PERMISSION_LEVELS,
    ROLE_PRESETS,
    VERBS,
    ACLEntry,
    ACLGroup,
    ChannelMeta,
    ClaimResult,
    Message,
    UserPresence,
    permission_allows,
)

__all__ = [
    "ALLOWED_PERMISSIONS",
    "ACLEntry",
    "ACLGroup",
    "PERMISSION_LEVELS",
    "ROLE_PRESETS",
    "UserPresence",
    "VERBS",
    "ChannelMeta",
    "ClaimResult",
    "Message",
    "permission_allows",
]
