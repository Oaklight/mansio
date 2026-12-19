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


def _workspace(tmp_path: Path, name: str = "ws") -> Path:
    workspace = tmp_path / name
    workspace.mkdir()
    return workspace


def _write_raw_record(
    directory: Path,
    *,
    pid: int,
    session_id: str,
    cwd: Path,
    written_at: float,
    start: int | None = 11,
) -> Path:
    """Write a handoff record directly so tests can control every field."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pid}.json"
    path.write_text(
        json.dumps(
            {
                "version": codex_session.HANDOFF_VERSION,
                "session_id": session_id,
                "cwd": str(cwd),
                "written_at": written_at,
                "pids": [{"pid": pid, "start": start, "comm": "proc"}],
            }
        ),
        encoding="utf-8",
    )
    os.chmod(path, 0o600)
    return path


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "123", True, None])
def test_a_non_finite_or_wrongly_typed_written_at_is_ignored(tmp_path: Path, bad) -> None:
    workspace = _workspace(tmp_path)
    root = tmp_path / "state"
    os.environ["MANSIO_CODEX_STATE_DIR"] = str(root)
    try:
        directory = root / codex_session._workspace_key(workspace)
        _write_raw_record(directory, pid=100, session_id="session-a", cwd=workspace, written_at=bad)
        # Never raises, and the bad record does not resolve.
        assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None
    finally:
        del os.environ["MANSIO_CODEX_STATE_DIR"]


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


def test_written_at_breaks_an_equal_depth_tie(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    other_a = _workspace(tmp_path, "other-a")
    other_b = _workspace(tmp_path, "other-b")
    base = time.time()
    codex_session.write_handoff("session-old", other_a, chain=_chain(100), now=base)
    codex_session.write_handoff("session-new", other_b, chain=_chain(100), now=base + 1)

    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) == "session-new"


def test_equal_written_at_at_the_nearest_depth_is_ambiguous(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    other_a = _workspace(tmp_path, "other-a")
    other_b = _workspace(tmp_path, "other-b")
    now = time.time()
    codex_session.write_handoff("session-a", other_a, chain=_chain(100), now=now)
    codex_session.write_handoff("session-b", other_b, chain=_chain(100), now=now)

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


def test_old_written_at_is_rejected_on_read(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    stale = time.time() - codex_session.DEFAULT_TTL_SECONDS - 60
    codex_session.write_handoff("session-old", workspace, chain=_chain(100), now=stale)

    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_record_is_owner_only(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = codex_session.write_handoff("session-a", workspace, chain=_chain(100))

    assert path is not None
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_group_or_other_accessible_record_is_ignored(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = codex_session.write_handoff("session-a", workspace, chain=_chain(100))

    assert path is not None
    os.chmod(path, 0o644)
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


def test_non_proc_matching_does_not_scan_other_workspaces(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    other = _workspace(tmp_path, "other")
    codex_session.write_handoff("session-here", workspace, chain=_chain(100, start=None))
    codex_session.write_handoff("session-elsewhere", other, chain=_chain(100, start=None))

    # With no start time, the resolver uses the current workspace only.
    assert (
        codex_session.resolve_codex_session(workspace, chain=_chain(100, start=None))
        == "session-here"
    )


def test_non_proc_record_must_corroborate_its_cwd(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    other = _workspace(tmp_path, "other")
    directory = codex_session.state_root() / codex_session._workspace_key(workspace)
    _write_raw_record(
        directory,
        pid=100,
        session_id="session-elsewhere",
        cwd=other,
        written_at=time.time(),
        start=None,
    )

    assert codex_session.resolve_codex_session(workspace, chain=_chain(100, start=None)) is None


def test_relative_state_dir_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = _workspace(tmp_path)
    monkeypatch.setenv("MANSIO_CODEX_STATE_DIR", "relative-state")

    with pytest.raises(ValueError):
        codex_session.state_root()
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


def test_state_dir_that_is_a_file_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path)
    state_file = tmp_path / "state-file"
    state_file.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("MANSIO_CODEX_STATE_DIR", str(state_file))

    with pytest.raises(ValueError):
        codex_session.state_root()
    assert codex_session.resolve_codex_session(workspace, chain=_chain(100)) is None


def test_malformed_records_are_ignored(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    directory = codex_session.state_root() / codex_session._workspace_key(workspace)
    directory.mkdir(parents=True)
    (directory / "100.json").write_text("{not json", encoding="utf-8")
    _write_raw_record(
        directory,
        pid=200,
        session_id="session-a",
        cwd=workspace,
        written_at=time.time(),
    )

    assert codex_session.resolve_codex_session(workspace, chain=_chain(200)) == "session-a"
    assert codex_session.resolve_codex_session(workspace, chain=_chain(300)) is None
