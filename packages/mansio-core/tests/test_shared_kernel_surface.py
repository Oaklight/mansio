"""mansio-core is the shared kernel, not the server engine.

A core-only install must expose the shared wire layer and must not carry
the Bus, backends, authorization, or the server-side adapter port.
"""

from __future__ import annotations

import importlib

import mansio_core
import pytest

_SHARED_NAMES = (
    "ACLEntry",
    "ChannelMeta",
    "ClaimResult",
    "Message",
    "UserPresence",
    "permission_allows",
)

_ENGINE_NAMES = (
    "Backend",
    "Bus",
    "ChannelAuthorizer",
    "MaildirBackend",
    "MemoryBackend",
    "NATSBackend",
    "Principal",
    "ServerAdapter",
    "SQLiteBackend",
    "TokenStore",
)

_ENGINE_MODULES = (
    "authz",
    "backend_ports",
    "backends",
    "bus",
    "metrics",
    "operations",
    "principal",
    "server_adapter",
    "system_policy",
    "token_store",
)


def test_shared_names_are_exported() -> None:
    for name in _SHARED_NAMES:
        assert hasattr(mansio_core, name), name


def test_engine_names_are_not_exported() -> None:
    for name in _ENGINE_NAMES:
        assert not hasattr(mansio_core, name), f"{name} must live in mansio"


@pytest.mark.parametrize("module", _ENGINE_MODULES)
def test_engine_modules_are_not_importable_from_core(module: str) -> None:
    with pytest.raises(ModuleNotFoundError, match=rf"mansio_core\.{module}"):
        importlib.import_module(f"mansio_core.{module}")
