"""Server-side adapters for mansio.

Adapters expose a Bus over different protocols (HTTP, WebSocket, IRC, etc.).
Multiple adapters can attach to the same Bus simultaneously.
"""

from typing import Any

from mansio.adapters.http import HttpAdapter
from mansio.server_adapter import ServerAdapter


def __getattr__(name: str) -> Any:
    """Lazy import for optional adapters (avoids hard dependency on extras)."""
    if name == "IrcAdapter":
        from mansio.adapters.irc import IrcAdapter

        return IrcAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["ServerAdapter", "HttpAdapter", "IrcAdapter"]
