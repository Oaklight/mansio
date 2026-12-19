"""Shared fixtures for the client test suite."""

from __future__ import annotations

import pytest

_SESSION_ENV = (
    "MANSIO_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "PI_SESSION_ID",
)


@pytest.fixture(autouse=True)
def _no_ambient_session(monkeypatch):
    """Keep the host agent's session out of the test suite.

    ``MansioClient`` derives a session from these variables when none is
    passed, which would make the suite depend on whether it runs inside
    Claude Code or Codex.  Tests that exercise resolution set the
    variables themselves.
    """
    for name in _SESSION_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_codex_state(monkeypatch, tmp_path):
    """Keep Codex session handoff records out of the real user state dir."""
    monkeypatch.setenv("MANSIO_CODEX_STATE_DIR", str(tmp_path / "codex-state"))
