#!/usr/bin/env python3
"""R1: bounded functional auth and notification-latency checks on lambda10.

Starts the read-only v0 auth-diagnosis server against a temporary SQLite
database on node-local ext4, with v0 imported from an archive worktree. It
checks authentication decision semantics and takes a tiny number of sequential
request timings for the ``none``, ``real``, and ``fixed`` profiles. This is a
bounded functional check, not a load or concurrency benchmark.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

SERVER_SCRIPT = Path(__file__).resolve()
DIAG_HERE: Path | None = None


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v0-root", required=True)
    parser.add_argument(
        "--diag-dir",
        required=True,
        help="research/auth-diagnosis directory with server.py/bootstrap.py",
    )
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--seq", type=int, default=10, help="sequential requests per tiny latency cell"
    )
    return parser.parse_args()


def _start_server(
    v0_root: Path,
    diag_dir: Path,
    db_path: Path,
    profile: str,
    work: Path,
    timeout_s: float = 30.0,
):
    log_path = work / f"server-{profile}.log"
    log_fh = log_path.open("w", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["MANSIO_V0_ROOT"] = str(v0_root)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(diag_dir / "server.py"),
            "--v0-root",
            str(v0_root),
            "--db",
            str(db_path),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--auth-profile",
            profile,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    base_url = ""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"server {profile} exited early rc={proc.returncode}: "
                    f"{log_path.read_text(encoding='utf-8', errors='replace')[-500:]}"
                )
            continue
        if line.startswith("LISTENING "):
            base_url = line.split(" ", 1)[1].strip()
            break
    if not base_url:
        _stop_server(proc, log_fh)
        raise RuntimeError(f"server {profile} did not print LISTENING")

    def drain() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                log_fh.write(line)
                log_fh.flush()
        except Exception:
            pass

    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    return proc, base_url, log_fh


def _stop_server(proc: subprocess.Popen, log_fh) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(timeout=5)
    with contextlib.suppress(Exception):
        log_fh.close()


def _request(
    base_url: str,
    path: str,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, str]:
    hdrs = dict(headers or {})
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        base_url + path, headers=hdrs, method=method, data=body
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _seed(v0_root: Path, db_path: Path, agents: int) -> dict:
    sys.path.insert(0, str(DIAG_HERE))
    import bootstrap  # noqa: PLC0415

    bootstrap.add_v0_paths(v0_root)
    from mansio.backends import SQLiteBackend  # noqa: PLC0415
    from mansio.bus import Bus  # noqa: PLC0415
    from mansio.token_store import TokenStore  # noqa: PLC0415

    backend = SQLiteBackend(str(db_path))
    bus = Bus(backend=backend)
    store = TokenStore(str(db_path))
    store.register_prefix("mbx", label="r1 auth diagnosis prefix")
    host = store.create_token(None, label="r1-host")
    agents_out = []
    for i in range(agents):
        user = f"agent-{i:04d}"
        token = store.create_token(user, label="r1-agent")
        channel = f"mbx:{i:04d}"
        bus.create_channel(
            channel, owner="r1-host", visibility="public", stream_type="queue"
        )
        agents_out.append(
            {
                "index": i,
                "user": user,
                "channel": channel,
                "token": token["token"],
                "token_id": token["id"],
            }
        )
    backend.close()
    return {
        "host_token": host["token"],
        "agents": agents_out,
        "seeded_agents": len(agents_out),
    }


def _seed_semantics(v0_root: Path, db_path: Path, diag_dir: Path) -> dict:
    sys.path.insert(0, str(diag_dir))
    import bootstrap  # noqa: PLC0415

    bootstrap.add_v0_paths(v0_root)
    from mansio.backends import SQLiteBackend  # noqa: PLC0415
    from mansio.bus import Bus  # noqa: PLC0415
    from mansio.token_store import TokenStore  # noqa: PLC0415

    backend = SQLiteBackend(str(db_path))
    bus = Bus(backend=backend)
    store = TokenStore(str(db_path))
    store.register_prefix("mbx", label="r1 semantics prefix")
    store.create_token(None, label="r1-host")
    user = store.create_token("agent-0000", label="r1-agent")
    store.create_token("agent-disabled", label="r1-disabled")
    store.set_account_state(
        "agent-disabled", "disabled", reason="r1 functional check", actor="r1-host"
    )
    rotated = store.create_token("agent-rotate", label="r1-rotate")
    rotated_new = store.rotate_token(rotated["id"])
    assert rotated_new is not None
    legacy_plain = "pzt-" + "c" * 48
    conn = store._conn()  # noqa: SLF001 - test seed writes a legacy token row directly
    try:
        conn.execute(
            "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, "
            "created_at) VALUES ('legacy1', ?, ?, 'agent-legacy', NULL, '', "
            "'2026-01-01T00:00:00+00:00')",
            (hashlib.sha256(legacy_plain.encode()).hexdigest(), legacy_plain[:8]),
        )
        conn.commit()
    finally:
        conn.close()
    bus.create_channel(
        "mbx:0000", owner="r1-host", visibility="public", stream_type="queue"
    )
    backend.close()
    return {
        "user": user["token"],
        "rotated_old": rotated["token"],
        "rotated_new": rotated_new["token"],
        "disabled": None,
        "legacy": legacy_plain,
    }


def main() -> int:
    global DIAG_HERE
    args = _parse_args()
    shared_root = Path(args.shared_root).resolve()
    active_root = Path(args.active_root).resolve()
    v0_root = Path(args.v0_root).resolve()
    diag_dir = Path(args.diag_dir).resolve()
    DIAG_HERE = diag_dir
    rec = common.Recorder("r1_notification_auth")
    work = Path(tempfile.mkdtemp(prefix="r1-work-", dir=active_root))
    context = {
        "shared_root": str(shared_root),
        "active_root": str(active_root),
        "v0_root": str(v0_root),
        "diag_dir": str(diag_dir),
        "source_commits": common.source_commits(
            v0_root=v0_root, diag_dir=diag_dir, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [__file__, Path(__file__).parent / "common.py"]
        ),
        "seq_per_cell": args.seq,
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "bounded_functional_only": True,
        "concurrency_requests": 0,
    }

    try:
        # -- functional auth semantics on the real profile ---------------------
        sem = _seed_semantics(v0_root, work / "r1-semantics.db", diag_dir)

        def case_auth_semantics():
            proc, base, log_fh = _start_server(
                v0_root, diag_dir, work / "r1-semantics.db", "real", work
            )
            try:
                q = "/v1/query?" + urllib.parse.urlencode(
                    {"channel": "mbx:0000", "limit": 10}
                )
                outcomes = {}
                outcomes["health_no_auth"] = _request(base, "/health")[0]
                outcomes["auth_check"] = _request(base, "/v1/auth/check")
                outcomes["valid_user"] = _request(base, q, token=sem["user"])[0]
                outcomes["no_header"] = _request(base, q)[0]
                outcomes["invalid_token"] = _request(base, q, token="mst-" + "f" * 48)[
                    0
                ]
                outcomes["bad_scheme"] = _request(
                    base, q, headers={"Authorization": "Basic abc"}
                )[0]
                outcomes["legacy_pzt"] = _request(base, q, token=sem["legacy"])[0]
                outcomes["rotated_old"] = _request(base, q, token=sem["rotated_old"])[0]
                outcomes["rotated_new"] = _request(base, q, token=sem["rotated_new"])[0]
                # Disabled account token: create one and disable the account.
                sys.path.insert(0, str(diag_dir))
                import bootstrap  # noqa: PLC0415

                bootstrap.add_v0_paths(v0_root)
                from mansio.token_store import TokenStore  # noqa: PLC0415

                store = TokenStore(str(work / "r1-semantics.db"))
                fresh_disabled = store.create_token(
                    "agent-disabled", label="r1-disabled-fresh"
                )
                store.set_account_state(
                    "agent-disabled",
                    "disabled",
                    reason="r1 functional check",
                    actor="r1-host",
                )
                outcomes["disabled_account"] = _request(
                    base, q, token=fresh_disabled["token"]
                )[0]
                assert outcomes["health_no_auth"] == 200, outcomes
                assert outcomes["auth_check"][0] == 200, outcomes
                assert json.loads(outcomes["auth_check"][1])["auth_mode"] == "required"
                assert outcomes["valid_user"] == 200, outcomes
                assert outcomes["no_header"] == 401, outcomes
                assert outcomes["invalid_token"] == 401, outcomes
                assert outcomes["bad_scheme"] == 401, outcomes
                assert outcomes["legacy_pzt"] == 200, outcomes
                assert outcomes["rotated_old"] == 401, outcomes
                assert outcomes["rotated_new"] == 200, outcomes
                assert outcomes["disabled_account"] == 403, outcomes
                context["semantics"] = outcomes
                return outcomes
            finally:
                _stop_server(proc, log_fh)

        rec.run("auth_decision_semantics_real_profile", case_auth_semantics)

        def case_none_profile_semantics():
            proc, base, log_fh = _start_server(
                v0_root, diag_dir, work / "r1-semantics.db", "none", work
            )
            try:
                q = "/v1/query?" + urllib.parse.urlencode(
                    {"channel": "mbx:0000", "limit": 10}
                )
                health = _request(base, "/health")
                query = _request(base, q)
                check = _request(base, "/v1/auth/check")
                assert health[0] == 200 and json.loads(health[1])["status"] == "ok"
                assert query[0] == 200
                assert json.loads(check[1])["auth_mode"] == "disabled"
                return {
                    "health": health[0],
                    "query_no_auth": query[0],
                    "auth_mode": json.loads(check[1])["auth_mode"],
                }
            finally:
                _stop_server(proc, log_fh)

        rec.run("none_profile_open_api_semantics", case_none_profile_semantics)

        # -- bounded sequential latency cells ----------------------------------
        cells = []
        for agents in (1, 100):
            seed_db = work / f"r1-latency-{agents}.db"
            seed = _seed(v0_root, seed_db, agents)

            def one_cell(profile: str, seed=seed, seed_db=seed_db, agents=agents):
                proc, base, log_fh = _start_server(
                    v0_root, diag_dir, seed_db, profile, work
                )
                try:
                    q = "/v1/query?" + urllib.parse.urlencode(
                        {"channel": seed["agents"][0]["channel"], "limit": 10}
                    )
                    token = (
                        seed["agents"][0]["token"]
                        if profile in ("real", "fixed")
                        else None
                    )
                    for _ in range(2):
                        code, _ = _request(base, q, token=token)
                        assert code == 200, (profile, code)
                    latencies = []
                    for _ in range(args.seq):
                        t0 = time.perf_counter()
                        code, _ = _request(base, q, token=token)
                        latencies.append((time.perf_counter() - t0) * 1000.0)
                        assert code == 200, (profile, code)
                    health_code, _ = _request(base, "/health")
                    assert health_code == 200
                    return {
                        "tokens": agents,
                        "seeded_agents": seed["seeded_agents"],
                        "profile": profile,
                        "sequential_requests": args.seq,
                        "concurrency_requests": 0,
                        "latency_ms": common.round_stats(latencies),
                        "health_status": health_code,
                        "interpretation": (
                            "sequential single-connection requests on a shared host; "
                            "bounded functional timing, not a capacity measurement"
                        ),
                    }
                finally:
                    _stop_server(proc, log_fh)

            for profile in ("none", "real", "fixed"):
                seed_cell = {"tokens": agents, "profile": profile}

                def run_and_record(
                    profile=profile, one_cell=one_cell, seed_cell=seed_cell
                ):
                    result = one_cell(profile)
                    cells.append(result)
                    return result

                rec.run(f"sequential_latency_tokens{agents}_{profile}", run_and_record)

        context["latency_cells"] = cells
        context["min_semantics_tokens"] = 4
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return rec.write(args.out, extra=context)


if __name__ == "__main__":
    raise SystemExit(main())
