"""Shared helpers for the subprocess protocol workers."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any


def write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def write_marker(
    marker_dir: Path, *, project: str, agent: str, message_id: str, turn: int
) -> bool:
    """Atomically create the crash marker once; return True if newly created."""
    marker = marker_dir / f"crash-{project}.json"
    if marker.exists():
        return False
    write_json_atomic(
        marker,
        {
            "project": project,
            "agent": agent,
            "message_id": message_id,
            "turn": turn,
            "pid": os.getpid(),
            "created_ns": time.time_ns(),
        },
    )
    return True


def sleep_for_sigkill() -> None:
    """Wait for the parent harness to deliver SIGKILL at this exact point."""
    while True:
        time.sleep(0.5)


def mark_initialized(path: Path, projects: tuple[str, ...]) -> None:
    write_json_atomic(path, {"projects": list(projects)})


def write_status(workdir: Path, obj: dict[str, Any]) -> None:
    write_json_atomic(workdir / "status.json", obj)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--protocol", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--projects", required=True)
    parser.add_argument("--lease-ms", type=int, required=True)
    parser.add_argument("--max-calls", type=int, required=True)
    parser.add_argument("--max-tokens", type=int, required=True)
    parser.add_argument("--adapter", default="fake")
    parser.add_argument("--fake-mode", default="correct")
    parser.add_argument("--model", default="inkling-2-small")
    parser.add_argument("--host", default="rosetta.service.oaklight.top")
    parser.add_argument("--connect-to", default="rosetta.service.oaklight.top:443")
    parser.add_argument("--request-timeout", type=float, default=20.0)
    parser.add_argument("--max-call-tokens", type=int, default=256)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--safe-point-verified", action="store_true")
    parser.add_argument("--max-hop", type=int, default=16)
    parser.add_argument("--worker-max-turns", type=int, default=100)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    add_common_args(parser)
    args = parser.parse_args(argv)
    args.workdir = Path(args.workdir).resolve()
    args.workdir.mkdir(parents=True, exist_ok=True)
    try:
        if args.protocol == "mansio_l3":
            from research.rq3_dialogue.l3_child import run_l3_child

            run_l3_child(args)
        elif args.protocol == "queue_plus_app_protocol":
            from research.rq3_dialogue.baseline_child import run_baseline_child

            run_baseline_child(args)
        else:
            raise ValueError(f"unknown protocol {args.protocol!r}")
    except Exception as exc:  # noqa: BLE001
        write_status(args.workdir, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
