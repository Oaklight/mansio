"""The server package is ``mansio``; the pre-split roots are gone."""

from __future__ import annotations

import importlib

import mansio
import pytest


def test_server_package_is_mansio() -> None:
    assert mansio.MansioServer is not None


def test_legacy_mansio_web_package_is_not_importable() -> None:
    with pytest.raises(ModuleNotFoundError, match="mansio_web"):
        importlib.import_module("mansio_web")


def test_legacy_frontends_module_is_not_importable() -> None:
    with pytest.raises(ModuleNotFoundError, match="mansio.frontends"):
        importlib.import_module("mansio.frontends")


def test_web_package_points_removed_transport_names_at_client() -> None:
    for name in ("HttpTransport", "MansioAPIError"):
        with pytest.raises(ImportError, match="mansio-client"):
            getattr(mansio, name)
