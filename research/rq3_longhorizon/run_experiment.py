"""Run bounded RQ3 H3.3 experiment: Mansio L3 vs minimal queue + app protocol."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from research.rq3_longhorizon.analyze import summarize  # noqa: E402
from research.rq3_longhorizon.common import summarize_calls  # noqa: E402
from research.rq3_longhorizon.l3_protocol import run_l3_trial  # noqa: E402
from research.rq3_longhorizon.queue_baseline_app import run_baseline_trial  # noqa: E402
from research.rq3_longhorizon.workload import (  # noqa: E402
    PROJECTS,
    prompt_builder,
    response_builder,
)

PROTOCOLS = ("mansio_l3", "queue_plus_app_protocol")


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(_ROOT), *args], text=True, timeout=10
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _fs_type(path: str) -> str:
    try:
        return subprocess.check_output(
            ["stat", "-f", "-c", "%T", path], text=True, timeout=5
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _probe_info(adapter: Any) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        caps = adapter.probe()
        ok = True
        error = None
    except Exception as exc:  # noqa: BLE001
        caps = None
        ok = False
        error = f"{type(exc).__name__}: {exc}"
    elapsed = round((time.perf_counter() - started) * 1000.0, 3)
    meta = getattr(adapter, "last_response_metadata", None)
    info: dict[str, Any] = {"ok": ok, "error": error, "duration_ms": elapsed, "metadata": meta}
    if caps is not None and hasattr(caps, "safe_point"):
        info["safe_point_capability"] = getattr(caps, "safe_point")
    return info


def run_matrix(
    adapter: Any,
    *,
    seeds: list[int],
    projects: tuple[str, ...],
    protocols: tuple[str, ...] = PROTOCOLS,
    lease_ms: int = 25_000,
    workdir_root: Path | None = None,
    do_probe: bool = True,
    keep_db: bool = False,
) -> dict[str, Any]:
    started_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    root = workdir_root or Path(tempfile.mkdtemp(prefix="mansio-rq3-", dir="/var/tmp"))
    root.mkdir(parents=True, exist_ok=True)
    db_root_fs = _fs_type(str(root))
    probe = _probe_info(adapter) if do_probe else {"ok": True, "error": None, "duration_ms": 0.0, "metadata": None}
    if not probe["ok"]:
        raise RuntimeError(f"adapter probe failed: {probe['error']}")
    trials: list[dict[str, Any]] = []
    try:
        for protocol in protocols:
            for idx, seed in enumerate(seeds):
                ordered_projects = projects if idx % 2 == 0 else tuple(reversed(projects))
                trial_dir = root / f"{protocol}-s{seed}"
                if trial_dir.exists():
                    shutil.rmtree(trial_dir)
                trial_dir.mkdir(parents=True, exist_ok=True)
                if protocol == "mansio_l3":
                    outcome = run_l3_trial(
                        base_adapter=adapter,
                        seed=seed,
                        projects=ordered_projects,
                        workdir=trial_dir,
                        lease_ms=lease_ms,
                    )
                elif protocol == "queue_plus_app_protocol":
                    outcome = run_baseline_trial(
                        base_adapter=adapter,
                        seed=seed,
                        projects=ordered_projects,
                        workdir=trial_dir,
                        lease_ms=lease_ms,
                    )
                else:
                    raise ValueError(f"unknown protocol {protocol}")
                token_summary = summarize_calls(outcome.calls)
                record = dataclasses.asdict(outcome)
                record["tokens"] = token_summary
                record["projects"] = list(outcome.projects)
                trials.append(record)
    finally:
        if not keep_db:
            shutil.rmtree(root, ignore_errors=True)
    raw = {
        "generated_at": started_at,
        "host": socket.gethostname(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "git_head": _git("rev-parse", "HEAD"),
        "source_dirty": bool(
            _git(
                "status",
                "--porcelain",
                "--",
                "src",
                "research/rq3_longhorizon",
                ":(exclude)research/rq3_longhorizon/results",
            )
        ),
        "db_root": str(root) if keep_db else "temporary /var/tmp directory removed after run",
        "db_root_fs": db_root_fs,
        "seeds": seeds,
        "projects": list(projects),
        "protocols": list(protocols),
        "lease_ms": lease_ms,
        "model": getattr(adapter, "model", "fake"),
        "host_gateway": getattr(adapter, "host", None),
        "connect_to": getattr(adapter, "connect_to", None),
        "probe": probe,
        "oracle_semantics": (
            "Two projects x 6 causal turns; each artifact records value, step, project, "
            "producer, prev_digest, final; every reply revises predecessor message id; "
            "artifacts resolved by intended recipient and rejected for mallory; "
            "one crash injected after ACK per project and resumed without duplicate model calls."
        ),
        "trials": trials,
    }
    raw["summary"] = summarize(raw)
    return raw


def make_rosetta_adapter(args: argparse.Namespace) -> Any:
    from mansio_v1.rosetta import RosettaChatAdapter

    return RosettaChatAdapter(
        model=args.model,
        host=args.host,
        connect_to=args.connect_to,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        timeout=args.timeout,
        prompt_builder=prompt_builder,
        response_builder=response_builder,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "results"))
    ap.add_argument("--model", default="inkling-2-small")
    ap.add_argument("--host", default="rosetta.service.oaklight.top")
    ap.add_argument("--connect-to", default="rosetta.service.oaklight.top:443")
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--seeds", default="20261220,20261221")
    ap.add_argument("--projects", default="P1,P2")
    ap.add_argument("--protocols", default="mansio_l3,queue_plus_app_protocol")
    ap.add_argument("--lease-ms", type=int, default=0)
    ap.add_argument("--keep-db", action="store_true")
    args = ap.parse_args()
    seeds = [int(x) for x in args.seeds.split(",") if x]
    projects = tuple(x.strip() for x in args.projects.split(",") if x.strip())
    protocols = tuple(x.strip() for x in args.protocols.split(",") if x.strip())
    unknown = [p for p in projects if p not in PROJECTS]
    if unknown:
        ap.error(f"unknown projects: {unknown}")
    lease_ms = args.lease_ms or int(args.timeout * 1000) + 5000
    adapter = make_rosetta_adapter(args)
    raw = run_matrix(
        adapter,
        seeds=seeds,
        projects=projects,
        protocols=protocols,
        lease_ms=lease_ms,
        do_probe=True,
        keep_db=args.keep_db,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "run.json.tmp"
    tmp.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(out / "run.json")
    (out / "summary.json").write_text(
        json.dumps(raw["summary"], indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {out / 'run.json'} and {out / 'summary.json'}")
    return 0 if all(t.get("ok") for t in raw["trials"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
