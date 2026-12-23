"""Release latency: L1 release, SIGTERM-to-pending vs SIGKILL-to-reclaimable.

Small and bounded (default ~400 L1 operations, 15 SIGTERM and 5 SIGKILL child
runs). Run it on node-local ext4 with ``taskset -c 0 nice -n 19``. It is a
latency probe, not a load test and not a capacity claim.

    python research/graceful_exit/latency.py --dir /var/tmp/x --out out.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from mansio_v1.envelope import Envelope  # noqa: E402
from mansio_v1.mailbox import Mailbox  # noqa: E402
from tests.test_worker_graceful_exit import CHILD  # noqa: E402

BODY = Envelope(text="job").to_body()


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def dist(xs: list[float]) -> dict:
    return {"n": len(xs), "p50": pct(xs, 0.5), "p95": pct(xs, 0.95),
            "p99": pct(xs, 0.99), "max": max(xs), "mean": statistics.fmean(xs)}


def l1_release(base: Path, n: int) -> dict:
    box = Mailbox(base / "l1.db")
    for i in range(n):
        box.enqueue("a", BODY, sender="u", message_id=f"m{i}")
    claim_ms, rel_ms = [], []
    for _ in range(n):
        t = time.perf_counter()
        c = box.claim("a", "o", lease_ms=60_000)
        claim_ms.append((time.perf_counter() - t) * 1e3)
        t = time.perf_counter()
        box.release(c)
        rel_ms.append((time.perf_counter() - t) * 1e3)
        # take it out of the way so the next claim sees the next row
        box.ack(box.claim("a", "o", lease_ms=60_000), result="x")
    return {"release_ms": dist(rel_ms), "claim_ms": dist(claim_ms)}


def spawn(base: Path, tag: str, lease_ms: int):
    d = base / tag
    d.mkdir()
    db = d / "p.db"
    Mailbox(db).enqueue("alice", BODY, sender="u", message_id="m1")
    marker = d / "marker"
    env = dict(os.environ, PYTHONPATH=f"{ROOT / 'src'}{os.pathsep}{ROOT}")
    proc = subprocess.Popen([sys.executable, "-c", CHILD, str(db), str(marker), str(lease_ms)],
                            env=env, cwd=ROOT)
    t_end = time.monotonic() + 30
    while not marker.exists():
        if time.monotonic() > t_end or proc.poll() is not None:
            raise RuntimeError("child did not claim")
        time.sleep(0.002)
    return db, proc


def sigterm_run(base: Path, i: int) -> float:
    db, proc = spawn(base, f"term{i}", 60_000)
    box = Mailbox(db)
    t0 = time.perf_counter()
    proc.send_signal(signal.SIGTERM)
    while box.get("m1").status != "pending":  # readable by another process
        time.sleep(0.0005)
    ms = (time.perf_counter() - t0) * 1e3
    proc.wait(timeout=30)
    return ms


def sigkill_run(base: Path, i: int, lease_ms: int) -> float:
    db, proc = spawn(base, f"kill{i}", lease_ms)
    box = Mailbox(db)
    t0 = time.perf_counter()
    proc.kill()
    proc.wait()
    while box.claim("alice", "next", lease_ms=1000) is None:
        time.sleep(0.005)
    return (time.perf_counter() - t0) * 1e3


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--l1-n", type=int, default=200)
    ap.add_argument("--term-n", type=int, default=15)
    ap.add_argument("--kill-n", type=int, default=5)
    ap.add_argument("--lease-ms", type=int, default=1500)
    a = ap.parse_args()
    base = Path(tempfile.mkdtemp(prefix="gexit-", dir=a.dir))
    out = {
        "host": platform.node(), "python": sys.version.split()[0],
        "source_commit": os.environ.get("MANSIO_SOURCE_COMMIT", "unknown"),
        "dir": str(base), "lease_ms": a.lease_ms,
        "l1": l1_release(base, a.l1_n),
        "sigterm_to_pending_ms": dist([sigterm_run(base, i) for i in range(a.term_n)]),
        "sigkill_to_reclaimable_ms": dist([sigkill_run(base, i, a.lease_ms) for i in range(a.kill_n)]),
    }
    Path(a.out).write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
