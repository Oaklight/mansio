"""The server package exposes its ``ServerAdapter`` port."""

from __future__ import annotations

import importlib

import pytest
from mansio.server_adapter import ServerAdapter


def test_server_exports_the_adapter_protocol() -> None:
    from mansio import ServerAdapter as ServerPackageAdapter

    assert ServerPackageAdapter is ServerAdapter

    from mansio.adapters import ServerAdapter as AdaptersServerAdapter

    assert AdaptersServerAdapter is ServerAdapter


def test_legacy_base_module_is_not_importable() -> None:
    with pytest.raises(ModuleNotFoundError, match="mansio.adapters.base"):
        importlib.import_module("mansio.adapters.base")
