"""Tests for the Codex cross-process session handoff."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from mansio_client import codex_session


def _entry(pid: int, comm: str = "proc", start: int | None = 11) -> dict[str, object]:
    """Build one process-chain entry for resolver tests."""
    return {"pid": pid, "ppid": None, "comm": comm, "start": start}


def _chain(*pids: int, start: int | None = 11) -> list[dict[str, object]]:
    """Build a nearest-first process chain for resolver tests."""
    return [_entry(pid, f"proc-{pid}", start) for pid in pids]


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return workspace


def test_write_then_resolve_round_trip(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = codex_session.write_handoff("session-a", workspace, chain=_chain(100))

    assert path is not None
    assert path.name == "100.json"
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) == "session-a"


def test_concurrent_sessions_in_one_workspace_do_not_cross_over(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    codex_session.write_handoff("session-a", workspace, chain=_chain(100))
    codex_session.write_handoff("session-b", workspace, chain=_chain(200))

    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) == "session-a"
    assert codex_session.resolve_codex_session(workspace, chain=_chain(200)) == "session-b"
    assert codex_session.resolve_codex_session(workspace, chain=_chain(300)) is None


def test_hook_ancestor_matches_a_deeper_mcp_process(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    # The hook was spawned through a shell (90), whose parent is Codex (100).
    codex_session.write_handoff("session-a", workspace, chain=_chain(90, 100))

    # The MCP child's parent is Codex itself.
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100, 50)) == "session-a"


def test_nearest_ancestor_wins_and_outer_session_is_not_shadowed(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    inner = [_entry(90, "sh"), _entry(100, "codex")]
    outer = [_entry(7, "codex")]
    codex_session.write_handoff("inner", workspace, chain=inner)
    codex_session.write_handoff("outer", workspace, chain=outer)

    inner_mcp = [_entry(100, "codex"), _entry(7, "codex")]
    assert codex_session.resolve_codex_session(workspace, chain=inner_mcp) == "inner"
    assert codex_session.resolve_codex_session(workspace, chain=[_entry(7, "codex")]) == "outer"


def test_process_start_time_guards_against_pid_reuse(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    codex_session.write_handoff("session-a", workspace, chain=_chain(100, start=11))

    assert codex_session.resolve_codex_session(workspace, chain=_chain(100, start=22)) is None


def test_unknown_start_time_degrades_to_pid_matching(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    codex_session.write_handoff("session-a", workspace, chain=_chain(100, start=None))

    assert (
        codex_session.resolve_codex_session(workspace, chain=_chain(100, start=None)) == "session-a"
    )
    assert (
        codex_session.resolve_codex_session(workspace, chain=_chain(100, start=22)) == "session-a"
    )


def test_ambiguous_nearest_match_returns_none(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    codex_session.write_handoff("session-a", workspace, chain=_chain(100))
    other = tmp_path / "other-ws"
    codex_session.write_handoff("session-b", other, chain=_chain(100))

    # Same live pid/start maps to two sessions through the fallback scan.
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


def test_invalid_session_id_is_not_recorded(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)

    assert codex_session.write_handoff("not valid", workspace, chain=_chain(100)) is None
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


def test_old_records_are_pruned(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    old = codex_session.write_handoff("session-old", workspace, chain=_chain(100))
    assert old is not None
    stale = time.time() - 1000
    os.utime(old, (stale, stale))

    codex_session.write_handoff("session-new", workspace, chain=_chain(200), ttl=100)

    assert not old.exists()
    assert codex_session.resolve_codex_session(workspace, chain=_chain(200)) == "session-new"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_record_is_owner_only(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = codex_session.write_handoff("session-a", workspace, chain=_chain(100))

    assert path is not None
    assert path.stat().st_mode & 0o777 == 0o600


def test_malformed_records_are_ignored(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    directory = codex_session.state_root() / codex_session._workspace_key(workspace)
    directory.mkdir(parents=True)
    (directory / "100.json").write_text("{not json", encoding="utf-8")
    (directory / "200.json").write_text(
        json.dumps({"version": 1, "session_id": "session-a", "pids": [{"pid": 200}]}),
        encoding="utf-8",
    )

    assert codex_session.resolve_codex_session(workspace, chain=_chain(200)) == "session-a"
    assert codex_session.resolve_codex_session(workspace, chain=_chain(300)) is None
