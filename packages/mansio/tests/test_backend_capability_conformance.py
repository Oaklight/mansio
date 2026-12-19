"""Capability-matrix conformance for optional backend protocols.

The base protocol methods are unsupported by default, while every concrete
backend used for account deprovisioning must implement presence deletion and
claim release. NATS is checked from its source because its dependency is
optional and the tests must stay hermetic.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import mansio.backends
import pytest
from mansio.backend_ports import Backend, Presenceable
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.backends.maildir import MaildirBackend
from mansio_core.types import Message

_LOCAL_BACKENDS = ("memory", "sqlite", "maildir")
_BACKEND_CLASSES = (
    ("memory.py", "MemoryBackend"),
    ("sqlite.py", "SQLiteBackend"),
    ("maildir.py", "MaildirBackend"),
    ("nats.py", "NATSBackend"),
)


@pytest.fixture(autouse=True)
def _clear_mansio_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ambient Mansio settings out of these backend tests."""
    for name in tuple(os.environ):
        if name.startswith("MANSIO_"):
            monkeypatch.delenv(name, raising=False)


def _make_backend(kind: str, tmp_path: Path) -> MemoryBackend | SQLiteBackend | MaildirBackend:
    if kind == "memory":
        return MemoryBackend()
    if kind == "sqlite":
        return SQLiteBackend(str(tmp_path / "capabilities.db"))
    if kind == "maildir":
        return MaildirBackend(str(tmp_path / "maildir"))
    raise AssertionError(f"unknown backend: {kind}")


def _queue_message(message_id: str) -> Message:
    return Message(
        id=message_id,
        channel="tasks",
        sender="alice",
        msg_type="task",
        payload="work",
        timestamp="2026-01-01T00:00:00+00:00",
    )


def _declared_methods(filename: str, class_name: str) -> set[str]:
    path = Path(mansio.backends.__file__).parent / filename
    tree = ast.parse(path.read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                child.name
                for child in node.body
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
            }
    raise AssertionError(f"{class_name} not found in {filename}")


def test_presenceable_base_delete_presence_raises() -> None:
    with pytest.raises(NotImplementedError, match="bulk presence deletion"):
        Presenceable.delete_presence(object(), "alice")


def test_backend_base_release_claims_raises() -> None:
    with pytest.raises(NotImplementedError, match="bulk claim release"):
        Backend.release_claims(object(), "worker")


@pytest.mark.parametrize(("filename", "class_name"), _BACKEND_CLASSES)
def test_each_backend_declares_presence_delete_and_claim_release(
    filename: str, class_name: str
) -> None:
    methods = _declared_methods(filename, class_name)
    assert {"delete_presence", "release_claims"} <= methods


@pytest.mark.parametrize("kind", _LOCAL_BACKENDS)
def test_presence_delete_removes_every_session(kind: str, tmp_path: Path) -> None:
    backend = _make_backend(kind, tmp_path)
    try:
        assert isinstance(backend, Presenceable)
        backend.heartbeat("alice", session_id="")
        backend.heartbeat("alice", session_id="s1")
        backend.heartbeat("bob", session_id="s1")

        assert backend.delete_presence("alice") == 2
        assert backend.user_status("alice") is None
        assert backend.user_status("alice", session_id="s1") is None
        assert backend.user_status("bob", session_id="s1") is not None
        assert backend.delete_presence("alice") == 0
    finally:
        backend.close()


@pytest.mark.parametrize("kind", _LOCAL_BACKENDS)
def test_release_claims_resets_only_the_matching_claimant(kind: str, tmp_path: Path) -> None:
    backend = _make_backend(kind, tmp_path)
    first = _queue_message("01a2-0001")
    second = _queue_message("01a2-0002")
    try:
        backend.store_queue(first)
        backend.store_queue(second)
        assert backend.queue_claim("tasks", "worker-1") is not None
        assert backend.queue_claim("tasks", "worker-2") is not None

        assert backend.release_claims("worker-1") == 1
        first_status = backend.queue_status(first.id)
        second_status = backend.queue_status(second.id)
        assert first_status is not None
        assert first_status["status"] == "unclaimed"
        assert second_status is not None
        assert second_status["status"] == "claimed"
        assert second_status["claimed_by"] == "worker-2"
        assert backend.release_claims("worker-1") == 0
    finally:
        backend.close()
