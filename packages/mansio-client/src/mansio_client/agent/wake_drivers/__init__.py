"""Registry of runtime-specific idle-wake drivers.

Only built-in drivers are registered here.  Other runtime drivers can be
added to :data:`DRIVERS` by the router after integration.  A driver never
imports ``config``, ``wake``, or ``cli``, so this package has no import cycle
with the runtime-neutral wake module.
"""

from __future__ import annotations

from .agy import AgyDriver
from .base import WakeDriver, WakeResult, WakeStatus
from .claude import ClaudeDriver
from .codex import CodexDriver
from .opencode import OpenCodeDriver
from .pi import PiDriver
from .tmux import TmuxDriver

DRIVERS: dict[str, WakeDriver] = {
    "claude": ClaudeDriver(),
    "codex": CodexDriver(),
    "opencode": OpenCodeDriver(),
    "agy": AgyDriver(),
    "pi": PiDriver(),
    "tmux": TmuxDriver(),
}

# ``wake.CAPABILITIES`` names Claude Code as ``claude-code``; the runtime
# config and MCP formats call it ``claude``.
_ALIASES = {"claude-code": "claude"}


def get_driver(runtime: str) -> WakeDriver | None:
    """Return the driver for *runtime*, or ``None`` when none is registered.

    Matching is case-insensitive and accepts the ``claude-code`` alias.  No
    driver is created on demand, so callers can compare registry identities.
    """
    name = runtime.strip().lower()
    return DRIVERS.get(_ALIASES.get(name, name))


__all__ = [
    "DRIVERS",
    "AgyDriver",
    "ClaudeDriver",
    "CodexDriver",
    "OpenCodeDriver",
    "PiDriver",
    "TmuxDriver",
    "WakeDriver",
    "WakeResult",
    "WakeStatus",
    "get_driver",
]
