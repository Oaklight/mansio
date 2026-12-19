"""Shared helpers for the lambda10 Mansio v1 experiment suite.

The suite is deterministic and tiny: fixed clocks for state-machine tests,
real process crashes only where a test asks for them, and explicit node-local
ext4 paths for every live SQLite file. Result JSON is written only by the
test scripts to a path chosen by the runner.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

_CAS_SRC: Path | None = None
_MAILBOX_SRC: Path | None = None


def configure_sources(
    *, cas_src: str | Path | None, mailbox_src: str | Path | None
) -> None:
    """Set the source roots for the two PR checkouts under test."""
    global _CAS_SRC, _MAILBOX_SRC
    _CAS_SRC = Path(cas_src).resolve() if cas_src else None
    _MAILBOX_SRC = Path(mailbox_src).resolve() if mailbox_src else None


def git_head(path: str | Path | None) -> str:
    """Return the git HEAD commit of *path* or ``unknown``."""
    if path is None:
        return "unknown"
    try:
        out = subprocess.check_output(
            ["git", "-C", str(Path(path).resolve()), "rev-parse", "--short=12", "HEAD"],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def source_commits(
    *,
    cas_src: str | Path | None = None,
    mailbox_src: str | Path | None = None,
    v0_root: str | Path | None = None,
    diag_dir: str | Path | None = None,
    script_file: str | Path | None = None,
) -> dict[str, str]:
    """Echo the relevant source-tree commits into a result JSON."""
    commits: dict[str, str] = {}
    if cas_src is not None:
        commits["pr595_artifact_reduction_src"] = git_head(cas_src)
    if mailbox_src is not None:
        commits["pr594_minimal_core_src"] = git_head(mailbox_src)
    if v0_root is not None:
        commits["v0_archive_worktree"] = git_head(v0_root)
    if diag_dir is not None:
        commits["diagnosis_dir"] = git_head(diag_dir)
    if script_file is not None:
        commits["experiment_script_dir"] = git_head(Path(script_file).resolve().parent)
    return commits


def script_sha256(paths: list[str | Path]) -> dict[str, str]:
    """Return name -> sha256 for the experiment script files that ran."""
    return {Path(p).name: sha256_file(Path(p)) for p in paths}


def import_artifacts():
    """Import ``mansio_v1.artifacts`` from the configured PR #595 source tree."""
    if _CAS_SRC is None:
        raise RuntimeError("cas source not configured")
    src = str(_CAS_SRC)
    if src not in sys.path:
        sys.path.insert(0, src)
    import mansio_v1.artifacts as artifacts  # noqa: PLC0415

    return artifacts


def import_mailbox():
    """Load ``mailbox.py`` from the configured PR #594 source tree by path.

    PR #594's tree has no ``__init__.py``; loading by file path avoids a stray
    ``src/mansio_v1`` from the other checkout shadowing it.
    """
    if _MAILBOX_SRC is None:
        raise RuntimeError("mailbox source not configured")
    module_path = _MAILBOX_SRC / "mansio_v1" / "mailbox.py"
    if not module_path.is_file():
        raise FileNotFoundError(module_path)
    name = "mansio_v1_mailbox_pr594"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def child_env(mailbox_src: str | Path) -> dict[str, str]:
    """Environment for a child process that imports the mailbox module."""
    env = os.environ.copy()
    src = str(Path(mailbox_src).resolve())
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def file_mode(path: Path) -> int:
    """Return the permission bits of *path*."""
    return stat.S_IMODE(path.stat().st_mode)


def assert_wal_sidecars_local(db_path: Path, active_root: Path) -> None:
    """Fail if a live WAL database or its sidecars are not under *active_root*."""
    active = active_root.resolve()
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            resolved = path.resolve()
            if active not in resolved.parents:
                raise AssertionError(f"{resolved} is not under active root {active}")
    conn = sqlite3.connect(db_path)
    try:
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()
    if mode != "wal":
        raise AssertionError(f"{db_path} journal_mode is {mode!r}, expected wal")


def sql_scalar(db_path: Path, sql: str, default: Any = None) -> Any:
    """Return the first column of the first row, or *default*."""
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(sql).fetchone()
        return row[0] if row is not None else default
    finally:
        conn.close()


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of one file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_sqlite_artifacts_under(root: Path) -> list[str]:
    """List any SQLite database or WAL sidecar files under *root*."""
    hits: list[str] = []
    if not root.exists():
        return hits
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        name = path.name
        if name.endswith(("-wal", "-shm", "-journal")) or name.endswith(".db"):
            hits.append(str(path))
    return sorted(hits)


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile for a non-empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((pct / 100.0) * len(ordered) + 0.999999))
    return ordered[min(rank, len(ordered)) - 1]


def round_stats(values: list[float]) -> dict[str, Any]:
    """Return count/min/p50/p95/max rounded to four decimals."""
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 4),
        "p50": round(percentile(values, 50), 4),
        "p95": round(percentile(values, 95), 4),
        "max": round(max(values), 4),
    }


class Recorder:
    """Collect per-case pass/fail evidence without hiding failures."""

    def __init__(self, experiment: str) -> None:
        self.experiment = experiment
        self.cases: list[dict[str, Any]] = []
        self.started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def run(self, name: str, fn: Callable[[], Any]) -> None:
        """Run one case and record its result; never raise for a failure."""
        start = time.perf_counter()
        try:
            detail = fn()
            ok = True
            error = None
        except BaseException as exc:  # noqa: BLE001 - record all failures
            detail = None
            ok = False
            error = f"{type(exc).__name__}: {exc}"
            if not isinstance(exc, AssertionError):
                error += "\n" + "".join(traceback.format_exception(exc)[-3:]).strip()
        case: dict[str, Any] = {
            "name": name,
            "ok": ok,
            "duration_ms": round((time.perf_counter() - start) * 1000.0, 3),
        }
        if detail is not None:
            case["detail"] = detail
        if error is not None:
            case["error"] = error
        self.cases.append(case)
        status = "PASS" if ok else "FAIL"
        print(
            f"{status} {self.experiment}/{name} ({case['duration_ms']} ms)", flush=True
        )
        if error is not None:
            print(f"  {error.splitlines()[0]}", flush=True)

    def write(self, path: str | Path, extra: dict[str, Any] | None = None) -> int:
        """Write the result JSON atomically and return 1 if any case failed."""
        passed = sum(1 for case in self.cases if case["ok"])
        failed = len(self.cases) - passed
        payload: dict[str, Any] = {
            "experiment": self.experiment,
            "started_at": self.started_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "passed": passed,
            "failed": failed,
            "cases": self.cases,
        }
        if extra:
            payload.update(extra)
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(tmp, out)
        print(
            f"RESULT {self.experiment}: {passed} passed, {failed} failed -> {out}",
            flush=True,
        )
        return 1 if failed else 0
