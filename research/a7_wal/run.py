"""Run one v1_scale cell with an A7 variant (lambda10 only; call via slot.sh).

    A7_VARIANT=ac4000 python -m research.a7_wal.run --system mansio --n 512 --seed 1 \
        --hist-per-agent 20 --out DIR

Wraps research.v1_scale.runner without editing it: shards are spawned through
research.a7_wal.shard, WORKROOT is redirected, and A7 counters + 1 Hz WAL size are added
to the cell JSON as "a7". Variant "stock" installs nothing and spawns the
stock shard, so the baseline is the untouched production + harness path.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from research.v1_scale import runner

VARIANT = os.environ.get("A7_VARIANT", "base")
ACTIVE = VARIANT != "stock"


def _wal_sampling_spawn(orig_spawn):
    def spawn(cfg, wd, name):  # type: ignore[no-untyped-def]
        p = orig_spawn(cfg, wd, name)
        return p

    return spawn


def main() -> None:
    runner.WORKROOT = Path(os.environ.get("A7_WORKROOT", "/var/tmp/pding/a7/work"))
    from research.a7_wal import variants

    if ACTIVE:
        variants.THREADS_OK[0] = False
        variants.install()
        orig_spawn = runner.spawn

        def spawn(cfg, wd, name):  # type: ignore[no-untyped-def]
            import subprocess

            cfgp = wd / f"{name}.cfg.json"
            cfg = dict(cfg, out=str(wd / f"{name}.out.json"))
            cfgp.write_text(json.dumps(cfg))
            env = dict(
                os.environ,
                PYTHONPATH=f"{runner.REPO / 'src'}:{runner.REPO}",
                PYTHONDONTWRITEBYTECODE="1",
            )
            mod = "research.a7_wal.shard" if cfg["role"] == "shard" else "research.v1_scale.shard"
            return subprocess.Popen(
                [sys.executable, "-m", mod, str(cfgp)],
                cwd=runner.REPO, env=env,
                stdout=open(wd / f"{name}.log", "w"), stderr=subprocess.STDOUT,
            )

        runner.spawn = spawn  # type: ignore[assignment]
    # WAL size at 1 Hz and merged shard counters, recorded for every variant incl. base
    orig_analyze = runner.analyze_cell
    wal_state: dict = {}

    def analyze(cell, wl, spec, final, wd, t0, t_end, series, sample_cost, max_rss_sum):  # type: ignore[no-untyped-def]
        out = orig_analyze(cell, wl, spec, final, wd, t0, t_end, series, sample_cost, max_rss_sum)
        out["a7"] = merge(wd, wal_state.get("samples", []))
        return out

    runner.analyze_cell = analyze  # type: ignore[assignment]
    _sample_wal(wal_state)
    runner.sys.argv = ["runner", "cell", *sys.argv[1:]]
    runner.main()


def _sample_wal(state: dict) -> None:
    """Sample <db>-wal size at 1 Hz in the parent while run_cell runs."""
    import threading
    import time

    state["samples"] = []

    def loop() -> None:
        while True:
            time.sleep(1.0)
            for wd in runner.WORKROOT.glob("*/q.db-wal"):
                try:
                    state["samples"].append(wd.stat().st_size)
                except OSError:
                    pass

    threading.Thread(target=loop, daemon=True).start()


def merge(wd: Path, wal_samples: list[int]) -> dict:
    snaps = []
    for p in sorted(wd.glob("*.out.json")):
        try:
            a = json.loads(p.read_text()).get("a7") or {}
        except (OSError, ValueError):
            continue
        if a:
            snaps.append(a)
    ws = sorted(wal_samples)
    out: dict = {
        "variant": VARIANT,
        "wal_max_bytes_1hz": ws[-1] if ws else 0,
        "wal_p50_bytes": ws[len(ws) // 2] if ws else 0,
        "wal_p99_bytes": ws[min(len(ws) - 1, int(0.99 * len(ws)))] if ws else 0,
    }
    if snaps:
        c = [a["commit"] for a in snaps]
        n = sum(x["n"] for x in c)
        out["commit"] = {
            "n": n,
            "mean_ms": sum(x["mean_ms"] * x["n"] for x in c) / max(1, n),
            "max_shard_p99_ms": max(x["p99_ms"] for x in c),
            "max_shard_p999_ms": max(x["p999_ms"] for x in c),
            "max_ms": max(x["max_ms"] for x in c),
            "n_ge_floor": sum(x["n_ge_floor"] for x in c),
            "n_ge_50ms": sum(x["n_ge_50ms"] for x in c),
            "n_ge_200ms": sum(x["n_ge_200ms"] for x in c),
        }
        out["ckpt_thread"] = {
            k: sum(a["ckpt_thread"][k] for a in snaps) for k in ("runs", "busy", "pages_ckpt", "total_s")
        } | {"max_s": max(a["ckpt_thread"]["max_s"] for a in snaps)}
        out["wal_max_bytes_inproc"] = max(a["wal_max_bytes"] for a in snaps)
    return out


if __name__ == "__main__":
    main()
