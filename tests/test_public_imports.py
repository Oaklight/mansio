"""Public top-level import contract shared with PR #594 (mailbox)."""

from __future__ import annotations

import importlib
import sys
import types

import pytest

import mansio_v1


def _real_mailbox_module():
    try:
        return importlib.import_module("mansio_v1.mailbox")
    except ModuleNotFoundError as exc:
        if exc.name == "mansio_v1.mailbox":
            return None
        raise


def test_top_level_artifact_exports() -> None:
    for name in (
        "ArtifactRef",
        "LocalCas",
        "ArtifactContractError",
        "ARTIFACT_SCHEMA_VERSION",
    ):
        assert name in mansio_v1.__all__
        assert hasattr(mansio_v1, name)


def test_mailbox_top_level_export_when_submodule_present() -> None:
    mailbox = _real_mailbox_module()
    if mailbox is None:
        pytest.skip("mansio_v1.mailbox ships in PR #594; combined tree must pass")
    assert mansio_v1.Mailbox is mailbox.Mailbox
    assert "Mailbox" in mansio_v1.__all__
    from mansio_v1 import Mailbox

    assert Mailbox is mailbox.Mailbox


def test_mailbox_top_level_export_contract_with_simulated_submodule() -> None:
    sentinel = object()
    fake = types.ModuleType("mansio_v1.mailbox")
    fake.Mailbox = sentinel  # type: ignore[attr-defined]
    had_previous = "mansio_v1.mailbox" in sys.modules
    previous = sys.modules.get("mansio_v1.mailbox")
    try:
        sys.modules["mansio_v1.mailbox"] = fake
        importlib.reload(mansio_v1)
        assert mansio_v1.Mailbox is sentinel
        assert "Mailbox" in mansio_v1.__all__
    finally:
        if had_previous and previous is not None:
            sys.modules["mansio_v1.mailbox"] = previous
        else:
            sys.modules.pop("mansio_v1.mailbox", None)
        # reload() reuses the module dict; drop the simulated attribute so the
        # reload reflects a tree without mansio_v1.mailbox.
        mansio_v1.__dict__.pop("Mailbox", None)
        importlib.reload(mansio_v1)

    real_mailbox = _real_mailbox_module()
    if real_mailbox is None:
        assert not hasattr(mansio_v1, "Mailbox")
        assert "Mailbox" not in mansio_v1.__all__
    else:
        assert mansio_v1.Mailbox is real_mailbox.Mailbox
        assert "Mailbox" in mansio_v1.__all__
