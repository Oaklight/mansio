"""Small shared helpers for benchmark subprocesses (research only)."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER_SCRIPT = HERE / "bench_server.py"
SEED_SCRIPT = HERE / "seed.py"


def start_bench_server(
    *,
    db_path: str,
    auth_fastpath: bool = True,
    log_path: str | None = None,
) -> tuple[subprocess.Popen, str, threading.Thread, object]:
    """Start bench_server on an ephemeral port and return (proc, url, drainer, log_fh)."""
    log_fh = open(log_path or os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    argv = [
        sys.executable,
        str(SERVER_SCRIPT),
        "--db",
        str(db_path),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--enable-longpoll",
    ]
    if auth_fastpath:
        argv.append("--auth-fastpath")
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    base_url = ""
    deadline = time.time() + 30.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(f"bench server exited early (log: {log_path})")
            continue
        if line.startswith("LISTENING "):
            base_url = line.split(" ", 1)[1].strip()
            break
    if not base_url:
        stop_process(proc, log_fh)
        raise RuntimeError("bench server did not print LISTENING")

    def _drain() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                log_fh.write(line)
                log_fh.flush()
        except Exception:
            pass

    drainer = threading.Thread(target=_drain, daemon=True)
    drainer.start()
    return proc, base_url, drainer, log_fh


def stop_process(proc: subprocess.Popen, log_fh: object | None = None) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=4)
    for _ in range(10):
        if not Path(f"/proc/{proc.pid}").exists():
            break
        try:
            os.kill(proc.pid, signal.SIGKILL)
        except OSError:
            break
        time.sleep(0.05)
    if log_fh is not None:
        with contextlib.suppress(Exception):
            log_fh.close()  # type: ignore[attr-defined]


def seed_database(db_path: str, agents: int, out_path: str) -> dict:
    subprocess.run(
        [
            sys.executable,
            str(SEED_SCRIPT),
            "--db",
            str(db_path),
            "--agents",
            str(agents),
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(Path(out_path).read_text())
