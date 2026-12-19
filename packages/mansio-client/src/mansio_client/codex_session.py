"""Cross-process session handoff for Codex CLI.

Codex CLI 0.162.1 trims the environment of MCP child processes: an MCP
server started from Codex sees only a small allowlist of variables and no
``CODEX_SESSION_ID``/``CODEX_THREAD_ID``.  The SessionStart and Stop hooks do
receive the thread id, but only in their JSON payload on stdin.

To let a Codex-hosted MCP tool use the thread-scoped cursor without an
explicit ``session_id`` argument, the SessionStart hook writes a small state
file and the MCP process reads it back.  The file is keyed by the process
chain that produced it:

- the hook records the pid (and ``/proc`` start time) of the Codex process
  that spawned it, plus that process's ancestors;
- the MCP process walks its own ancestor chain and matches the nearest
  recorded pid.

Two Codex sessions in the same workspace therefore never share a handoff
record even though they see the same workspace and the same ``HOME``.  When
no record matches, or when the nearest pid maps to more than one session,
the resolver returns ``None`` and callers fall back to user-level behavior
or an explicit session argument.  It never guesses.

Records are accepted only while they are fresh (seven days by default), owned
by the current user, and not readable or writable by group/other.  On a
platform without ``/proc``, start times are unavailable, so matching is
restricted to the current workspace digest and the record's ``cwd`` must
corroborate it.  Linux keeps the broader ancestor-chain search because the
start time makes pid reuse exact.

The default state root is ``~/.local/state/mansio/codex-sessions``.  Both the
hook and the MCP child see ``HOME`` even though Codex trims other variables,
so they agree on the path without extra configuration.  ``HOME`` must not be
changed between the hook and the MCP child.  ``MANSIO_CODEX_STATE_DIR``
overrides the root for both sides when set in both environments (for example
through the MCP server's ``env`` block); it must be an absolute path.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from mansio_client.env import validate_session_id

STATE_ENV = "MANSIO_CODEX_STATE_DIR"
HANDOFF_VERSION = 1
DEFAULT_TTL_SECONDS = 7 * 24 * 60 * 60.0
_MAX_FUTURE_SKEW_SECONDS = 300.0
_MAX_PROCESS_CHAIN = 8
_RECORD_SUFFIX = ".json"


def state_root() -> Path:
    """Return the validated directory that holds Codex session handoff records.

    ``MANSIO_CODEX_STATE_DIR`` must be absolute; an existing path must be a
    directory.  The default is per-user state under ``HOME``.

    Raises:
        ValueError: If the override is relative or an existing non-directory.
    """
    configured = os.environ.get(STATE_ENV)
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{STATE_ENV} must be an absolute path: {configured!r}")
        if path.exists() and not path.is_dir():
            raise ValueError(f"{STATE_ENV} must be a directory: {path}")
        return path
    return Path.home() / ".local" / "state" / "mansio" / "codex-sessions"


def _workspace_key(workspace: str | Path) -> str:
    """Return a stable digest for a workspace path."""
    resolved = os.path.realpath(os.fspath(workspace))
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:32]


def _read_proc_stat(pid: int) -> dict[str, Any] | None:
    """Return ``pid``'s process stat fields, or ``None`` when unavailable.

    ``start`` is field 22 of ``/proc/<pid>/stat`` (process start time in
    clock ticks).  It guards against pid reuse; it is ``None`` on platforms
    without ``/proc``.
    """
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end < 0 or end < start:
        return None
    rest = text[end + 1 :].split()
    if len(rest) < 20:
        return None
    try:
        ppid = int(rest[1])
        process_start = int(rest[19])
    except ValueError:
        return None
    return {
        "pid": pid,
        "ppid": ppid,
        "comm": text[start + 1 : end],
        "start": process_start,
    }


def _process_chain(
    *,
    start_pid: int | None = None,
    limit: int = _MAX_PROCESS_CHAIN,
) -> list[dict[str, Any]]:
    """Return ``start_pid`` and its ancestors, nearest first.

    The default ``start_pid`` is this process's parent: under Codex the hook
    is spawned by the Codex process, while an MCP child is its direct child.
    When ``/proc`` is unavailable the chain stops after the first pid with an
    unknown start time; matching then falls back to the current workspace.
    """
    chain: list[dict[str, Any]] = []
    pid = os.getppid() if start_pid is None else start_pid
    for _ in range(limit):
        info = _read_proc_stat(pid)
        if info is None:
            chain.append({"pid": pid, "ppid": None, "comm": None, "start": None})
            break
        chain.append(info)
        if info["pid"] == 1 or info["ppid"] == info["pid"]:
            break
        pid = info["ppid"]
    return chain


def _atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically with owner-only permissions."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise


def _prune(directory: Path, *, now: float, ttl: float) -> None:
    """Remove records older than *ttl* seconds; ignore unreadable entries."""
    try:
        entries = list(directory.glob(f"*{_RECORD_SUFFIX}"))
    except OSError:
        return
    for entry in entries:
        try:
            if now - entry.stat().st_mtime > ttl:
                entry.unlink()
        except OSError:
            continue


def _trim_to_runtime(chain: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stop the recorded chain at the nearest Codex process.

    Keeping ancestors above Codex would let an *outer* Codex session match
    the handoff record of a session nested inside it.  The nearest process
    whose ``comm`` contains ``codex`` is the session owner; a hook launched
    through a shell keeps the shell and the Codex pid, nothing above it.
    When the runtime executable is not identifiable (for example a wrapper
    that keeps its own name), the whole chain is retained and matching stays
    fail-safe rather than guessing.
    """
    for index, entry in enumerate(chain):
        comm = entry.get("comm")
        if isinstance(comm, str) and "codex" in comm.lower():
            return chain[: index + 1]
    return chain


def write_handoff(
    session_id: str,
    workspace: str | Path,
    *,
    chain: list[dict[str, Any]] | None = None,
    now: float | None = None,
    ttl: float = DEFAULT_TTL_SECONDS,
) -> Path | None:
    """Record *session_id* for the Codex process that owns this workspace.

    Args:
        session_id: Runtime session id from the hook payload.
        workspace: Workspace directory reported by the hook payload.
        chain: Process chain of the hook's parent; defaults to the live
            ``/proc`` chain.  Injectable for tests.
        now: Current UNIX time; injectable for tests.
        ttl: Age after which old records in the same workspace are pruned.

    Returns:
        The record path, or ``None`` when *session_id* is not a valid session
        id (a malformed hook value is ignored rather than crashing the hook).

    Raises:
        ValueError: If ``MANSIO_CODEX_STATE_DIR`` is invalid.
        OSError: If the state directory cannot be written.  The caller
            decides whether a failed handoff is fatal; the poll hook treats
            it as best-effort.
    """
    try:
        session = validate_session_id(session_id)
    except ValueError:
        return None
    if not chain:
        chain = _process_chain()
    chain = _trim_to_runtime(chain)
    direct = chain[0]["pid"]
    timestamp = time.time() if now is None else now
    record = {
        "version": HANDOFF_VERSION,
        "session_id": session,
        "cwd": os.path.realpath(os.fspath(workspace)),
        "written_at": timestamp,
        "pids": [
            {
                "pid": entry.get("pid"),
                "start": entry.get("start"),
                "comm": entry.get("comm"),
            }
            for entry in chain
            if isinstance(entry.get("pid"), int)
        ],
    }
    directory = state_root() / _workspace_key(workspace)
    _prune(directory, now=timestamp, ttl=ttl)
    path = directory / f"{direct}{_RECORD_SUFFIX}"
    _atomic_write(path, json.dumps(record, sort_keys=True))
    return path


def _start_matches(record_start: Any, live_start: int | None) -> bool:
    """Return whether a recorded start time is compatible with a live one."""
    if not isinstance(record_start, int):
        return True
    if live_start is None:
        return True
    return record_start == live_start


def _record_matches(record: dict[str, Any], chain: list[dict[str, Any]]) -> tuple[int, str] | None:
    """Return ``(depth, session_id)`` for the nearest matching process.

    ``depth`` is the index in *chain* (0 is the MCP's parent).  A record only
    matches when a recorded pid equals the live pid and, when both sides know
    it, the process start time also agrees.
    """
    live = {entry["pid"]: entry.get("start") for entry in chain}
    best: tuple[int, str] | None = None
    pids = record.get("pids")
    if not isinstance(pids, list):
        return None
    session = record.get("session_id")
    if not isinstance(session, str):
        return None
    for entry in pids:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("pid")
        if not isinstance(pid, int) or pid not in live:
            continue
        if not _start_matches(entry.get("start"), live[pid]):
            continue
        depth = next(index for index, item in enumerate(chain) if item["pid"] == pid)
        if best is None or depth < best[0]:
            best = (depth, session)
    return best


def _has_start_times(chain: list[dict[str, Any]]) -> bool:
    """Return whether every live chain entry carries a ``/proc`` start time."""
    return bool(chain) and all(isinstance(entry.get("start"), int) for entry in chain)


def _cwd_matches(record: dict[str, Any], workspace: str | Path) -> bool:
    """Return whether a record's recorded ``cwd`` is *workspace*."""
    cwd = record.get("cwd")
    if not isinstance(cwd, str):
        return False
    return os.path.realpath(cwd) == os.path.realpath(os.fspath(workspace))


def _record_is_trusted(path: Path) -> bool:
    """Return whether a record file is a regular owner-only file for this user."""
    try:
        info = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if os.name != "posix":
        return True
    try:
        euid = os.geteuid()
    except AttributeError:
        return True
    return info.st_uid == euid and (stat.S_IMODE(info.st_mode) & 0o077) == 0


def _load_records(directory: Path, *, now: float, ttl: float) -> list[dict[str, Any]]:
    """Load fresh, trusted records from one workspace directory.

    A record is ignored when its file is not owner-only, its JSON is invalid,
    its ``written_at`` is missing, not a finite number or older than *ttl*, or its file mtime is
    older than *ttl*.  Both clocks are checked so a copied or backdated record
    cannot outlive the TTL.
    """
    records: list[dict[str, Any]] = []
    try:
        paths = list(directory.glob(f"*{_RECORD_SUFFIX}"))
    except OSError:
        return records
    for path in paths:
        if not _record_is_trusted(path):
            continue
        try:
            info = path.stat()
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("version") != HANDOFF_VERSION:
            continue
        written_at = data.get("written_at")
        # JSON allows NaN/Infinity and any type; only a finite number is a time.
        if (
            isinstance(written_at, bool)
            or not isinstance(written_at, (int, float))
            or not math.isfinite(written_at)
        ):
            continue
        if now - written_at > ttl or written_at > now + _MAX_FUTURE_SKEW_SECONDS:
            continue
        if now - info.st_mtime > ttl:
            continue
        records.append(data)
    return records


def resolve_codex_session(
    workspace: str | Path | None = None,
    *,
    chain: list[dict[str, Any]] | None = None,
) -> str | None:
    """Resolve the Codex session recorded for this process and workspace.

    Args:
        workspace: Current workspace.  Defaults to the process working
            directory.
        chain: Process chain to match; defaults to the live ancestor chain
            starting at this process's parent.  Injectable for tests.

    Returns:
        A validated session id, or ``None`` when no record matches or the
        nearest match is ambiguous.  Callers must treat ``None`` as "no
        implicit session" and never fall back to a different session.
    """
    workspace = Path(os.path.realpath(os.fspath(Path.cwd() if workspace is None else workspace)))
    if chain is None:
        chain = _process_chain()
    if not chain:
        return None

    try:
        root = state_root()
    except (OSError, ValueError):
        return None

    exact = root / _workspace_key(workspace)
    start_times_available = _has_start_times(chain)
    directories = [exact]
    if start_times_available and root.is_dir():
        try:
            known = {exact.resolve()}
            directories.extend(
                child for child in root.iterdir() if child.is_dir() and child.resolve() not in known
            )
        except OSError:
            pass

    now = time.time()
    candidates: dict[int, dict[str, float]] = {}
    for directory in directories:
        for record in _load_records(directory, now=now, ttl=DEFAULT_TTL_SECONDS):
            if not start_times_available and not _cwd_matches(record, workspace):
                continue
            match = _record_matches(record, chain)
            if match is None:
                continue
            depth, session = match
            written_at = float(record["written_at"])
            per_session = candidates.setdefault(depth, {})
            if written_at > per_session.get(session, float("-inf")):
                per_session[session] = written_at

    # A depth whose records were all skipped has no sessions: drop it so the
    # max() below can never see an empty mapping.
    candidates = {depth: sessions for depth, sessions in candidates.items() if sessions}
    if not candidates:
        return None
    nearest = min(candidates)
    per_session = candidates[nearest]
    newest = max(per_session.values())
    sessions = {session for session, written_at in per_session.items() if written_at == newest}
    if len(sessions) != 1:
        return None
    try:
        return validate_session_id(next(iter(sessions)))
    except ValueError:
        return None
