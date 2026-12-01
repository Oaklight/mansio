"""The web package imports ``ServerAdapter`` from core (M6e)."""

from __future__ import annotations

import importlib

import pytest
from mansio_core.server_adapter import ServerAdapter


def test_web_exports_the_core_protocol() -> None:
    from mansio import ServerAdapter as WebServerAdapter

    assert WebServerAdapter is ServerAdapter

    from mansio.adapters import ServerAdapter as AdaptersServerAdapter

    assert AdaptersServerAdapter is ServerAdapter


def test_legacy_base_module_is_not_importable() -> None:
    with pytest.raises(ModuleNotFoundError, match="mansio.adapters.base"):
        importlib.import_module("mansio.adapters.base")
