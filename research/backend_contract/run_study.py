#!/usr/bin/env python3
"""Run bounded backend-contract study and emit raw JSON provenance."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, timeout=10).strip()
    except Exception:
        return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "results" / "contract_study.json"))
    ap.add_argument("--dsn", default=os.environ.get("MANSIO_PG_DSN", ""))
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    if not args.dsn:
        raise SystemExit("DSN required (--dsn or MANSIO_PG_DSN)")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    env_base = dict(os.environ)
    env_base["PYTHONPATH"] = f"{ROOT / 'src'}:{ROOT}"
    env_base["PYTHONDONTWRITEBYTECODE"] = "1"
    test_file = "research/backend_contract/test_backend_contract.py"
    runs = {}
    for label, env_extra, extra_args in (
        ("sqlite_only", {"MANSIO_PG_DSN": ""}, ["-k", "sqlite"]),
        ("postgres_only", {"MANSIO_PG_DSN": args.dsn}, ["-k", "postgres"]),
        ("combined", {"MANSIO_PG_DSN": args.dsn}, []),
    ):
        env = dict(env_base)
        env.update(env_extra)
        cmd = [args.python, "-m", "pytest", test_file, "-o", "addopts=", "-q", "-p", "no:cacheprovider", *extra_args]
        started = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cp = subprocess.run(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True, timeout=120)
        runs[label] = {
            "cmd": cmd,
            "started_at": started,
            "finished_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "returncode": cp.returncode,
            "stdout": cp.stdout.strip(),
            "stderr": cp.stderr.strip()[-2000:],
        }
    pg_version = None
    try:
        import psycopg
        with psycopg.connect(args.dsn) as conn:
            pg_version = conn.execute("SELECT version()").fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        pg_version = f"unavailable: {type(exc).__name__}"
    scripts = [
        "contract_core.py", "sqlite_backend.py", "pg_backend.py",
        "test_backend_contract.py", "run_study.py",
    ]
    result = {
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": socket.gethostname(),
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "python": sys.version.split()[0],
        "postgres_server_version": pg_version,
        "git_head": git("rev-parse", "HEAD"),
        "source_dirty_for_study": bool(
            git(
                "status", "--porcelain", "--",
                "research/backend_contract/contract_core.py",
                "research/backend_contract/sqlite_backend.py",
                "research/backend_contract/pg_backend.py",
                "research/backend_contract/test_backend_contract.py",
                "research/backend_contract/run_study.py",
            )
        ),
        "script_sha256": {name: sha256_file(HERE / name) for name in scripts},
        "runs": runs,
        "scope": "bounded loopback PostgreSQL 16 container + SQLite WAL reference; not multi-host/production evidence",
    }
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}")
    return 0 if all(r["returncode"] == 0 for r in runs.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
