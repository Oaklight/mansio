"""``ServerAdapter`` is the server-side port."""

from __future__ import annotations

from mansio.server_adapter import ServerAdapter


def test_protocol_is_declared_in_server_package() -> None:
    assert ServerAdapter.__module__ == "mansio.server_adapter"
    for member in ("attach", "serve_forever", "shutdown", "address"):
        assert hasattr(ServerAdapter, member), member
