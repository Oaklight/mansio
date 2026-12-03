"""The mansio server: runtime, network adapters and admin panel.

This package owns the server runtime (Bus, backends, authorization, use
cases, Principal), the HTTP/IRC adapters and the admin panel.  The shared
wire types and contracts live in :mod:`mansio_core`; the client transport
lives in :mod:`mansio_client`, not here.
"""

from __future__ import annotations

from typing import Any

__version__ = "0.3.0.dev1"

from mansio.adapters.http import HttpAdapter
from mansio.server import MansioServer
from mansio.server_adapter import ServerAdapter

__all__ = [
    "ServerAdapter",
    "HttpAdapter",
    "MansioServer",
]

_MOVED_TO_CLIENT = {
    "HttpTransport": "from mansio_client.transport import HttpTransport",
    "MansioAPIError": "from mansio_client.transport import MansioAPIError",
}


def __getattr__(name: str) -> Any:
    """Point removed transport names at their new package."""
    moved = _MOVED_TO_CLIENT.get(name)
    if moved is not None:
        raise ImportError(
            f"mansio.{name} moved to the mansio-client package; install "
            f"mansio-client and use `{moved}`"
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
