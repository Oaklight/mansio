"""Fail-closed lambda10/A7 runner for the frozen N1 deterministic matrix.

This module never makes model calls. Formal execution requires the exact host,
an actual slot.sh ancestor, coord-core's window tag, the frozen source commit
and offline-source pin, and a fresh output root. Tests use injected proc/env/
host parameters; the CLI does not expose safety overrides.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from research.handoff.analyzer import summarize
from research.handoff.runner import (
    SCENARIOS,
    SEEDS,
    _run_durable,
    _run_manual,
    _run_transcript_control,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SLOT = "/var/tmp/pding/a7/slot.sh"
RAW_BASE = Path("/var/tmp/pding/a7/raw")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
PIN_RE = re.compile(r"[0-9a-f]{64}")
FROZEN_SOURCE_FILES = frozenset({
    "src/mansio_v1/mailbox.py",
    "src/mansio_v1/worker.py",
    "src/mansio_v1/runtime.py",
    "src/mansio_v1/artifacts.py",
    "src/mansio_v1/envelope.py",
    "research/handoff/__init__.py",
    "research/handoff/adapters.py",
    "research/handoff/analyzer.py",
    "research/handoff/record.py",
    "research/handoff/runner.py",
})


class LaunchError(ValueError):
    """A formal launch guard failed; no cell was allowed to start."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _git_head(repo_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True, timeout=10
    ).strip()


def validate_source(
    repo_root: Path, expected_commit: str, expected_pin: str,
    raw_path: Path | None = None,
) -> dict[str, Any]:
    """Require exact HEAD, frozen raw pin, and every frozen source hash."""
    if not COMMIT_RE.fullmatch(expected_commit):
        raise LaunchError("source commit must be a full 40-character SHA")
    if not PIN_RE.fullmatch(expected_pin):
        raise LaunchError("source pin must be a full SHA-256 of offline-raw.json")
    if _git_head(repo_root) != expected_commit:
        raise LaunchError("HEAD does not equal the frozen source commit")
    raw_path = raw_path or HERE / "results" / "offline-raw.json"
    if sha256(raw_path) != expected_pin:
        raise LaunchError("offline raw source pin does not match")
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    if raw.get("host") != "x1-offline" or raw.get("formal") is not False:
        raise LaunchError("source pin is not the frozen offline matrix")
    pins = raw.get("source_pins")
    if not isinstance(pins, dict) or not FROZEN_SOURCE_FILES <= set(pins):
        raise LaunchError("offline raw source pins are incomplete")
    for relative in sorted(FROZEN_SOURCE_FILES):
        path = repo_root / relative
        if not path.is_file() or sha256(path) != pins[relative]:
            raise LaunchError(f"frozen source hash mismatch: {relative}")
    return raw


def _proc_cmdline(proc_root: Path, pid: int) -> list[str]:
    try:
        raw = (proc_root / str(pid) / "cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _proc_ppid(proc_root: Path, pid: int) -> int | None:
    try:
        stat = (proc_root / str(pid) / "stat").read_text(encoding="utf-8")
        # The command name is parenthesized and may contain spaces.
        fields = stat[stat.rfind(")") + 2:].split()
        return int(fields[1])
    except (FileNotFoundError, ProcessLookupError, IndexError, ValueError):
        return None


def slot_ancestors(proc_root: Path, pid: int) -> list[tuple[int, list[str]]]:
    """Return this process and its ancestors without following shell text blindly."""
    result: list[tuple[int, list[str]]] = []
    seen: set[int] = set()
    current: int | None = pid
    for _ in range(64):
        if current is None or current in seen or current <= 0:
            break
        seen.add(current)
        result.append((current, _proc_cmdline(proc_root, current)))
        current = _proc_ppid(proc_root, current)
    return result


def validate_slot(
    slot_tag: str, env: dict[str, str], proc_root: Path, pid: int,
) -> str:
    if not TAG_RE.fullmatch(slot_tag):
        raise LaunchError("slot tag must be a safe nonempty identifier")
    full_tag = f"N1-724-{slot_tag}"
    for name in ("A7_MAX_WAIT_S", "A7_MAX_RUN_S"):
        value = env.get(name, "")
        if not value.isdigit() or int(value) <= 0:
            raise LaunchError(f"{name} must be a positive integer bound")
    if env.get("MANSIO_A7_WINDOW_GO") != full_tag:
        raise LaunchError("MANSIO_A7_WINDOW_GO must equal the coord-core slot tag")
    for _ancestor, command in slot_ancestors(proc_root, pid):
        for index, argument in enumerate(command[:-1]):
            if argument == SLOT and command[index + 1] == full_tag:
                return full_tag
    raise LaunchError("no matching /var/tmp/pding/a7/slot.sh ancestor with the slot tag")


def validate_output_root(output_root: Path, slot_tag: str, raw_base: Path) -> Path:
    if not TAG_RE.fullmatch(slot_tag):
        raise LaunchError("invalid slot tag")
    if not output_root.is_absolute() or not raw_base.is_absolute():
        raise LaunchError("formal paths must be absolute")
    expected = raw_base / f"n1-724-{slot_tag}"
    if output_root != expected or output_root.parent != raw_base:
        raise LaunchError("output root must be /var/tmp/pding/a7/raw/n1-724-<slot-tag>")
    if not raw_base.is_dir() or raw_base.is_symlink():
        raise LaunchError("A7 raw base must be a real directory")
    if output_root.is_symlink() or output_root.exists():
        raise LaunchError("formal output root must be fresh and not a symlink")
    return output_root


def accept_cell(cell: dict[str, Any]) -> tuple[bool, str]:
    """Apply the frozen acceptance rule, including expected negative controls."""
    metrics = cell.get("metrics") or {}
    control = cell.get("control")
    scenario = cell.get("scenario")
    if control == "transcript_control":
        ok = bool(metrics.get("completion")) and int(metrics.get("transcript_leakage_count", 0)) > 0 and not bool(metrics.get("clean"))
        return ok, "positive transcript channel detected" if ok else "transcript control not detected"
    if control == "missing_state_mutant":
        ok = not bool(metrics.get("completion")) and bool(cell.get("errors")) and int(metrics.get("lost_required_state_bits", 0)) > 0
        return ok, "missing-state mutant rejected" if ok else "missing-state mutant was not detected"
    if not metrics:
        return False, "cell has no derived metrics"
    if int(metrics.get("required_state_bits", 0)) != 7 or not bool(metrics.get("artifact_integrity")):
        return False, "required state or artifact integrity failed"
    if int(metrics.get("transcript_leakage_count", 0)) != 0:
        return False, "unexpected transcript leakage"
    if int(metrics.get("orphan_lost_tasks", 0)) != 0:
        return False, "lost successor"
    if cell.get("arm") == "manual" and scenario in {"double_launch", "stale_resume"}:
        ok = (
            bool(metrics.get("completion"))
            and int(metrics.get("duplicate_committed_effects", 0)) >= 1
            and int(metrics.get("duplicate_committed_acks", 0)) >= 1
        )
        return ok, "expected unfenced manual duplicate" if ok else "manual negative control did not reproduce"
    if not bool(metrics.get("completion")) or not bool(metrics.get("clean")):
        return False, "completion/clean acceptance failed"
    if cell.get("arm") == "durable" and scenario == "stale_resume" and int(metrics.get("stale_ack_rejections", 0)) < 1:
        return False, "stale ACK was not rejected"
    if cell.get("arm") == "durable" and scenario == "crash_after_effect" and int(metrics.get("external_effect_repetitions", 0)) < 1:
        return False, "pre-commit repetition was not disclosed"
    if cell.get("arm") == "durable" and scenario == "double_launch" and int(metrics.get("adapter_invocations", 0)) != 1:
        return False, "double launch invoked more than once"
    return True, "accepted"


def _default_cell_runner(
    root: Path, arm: str, scenario: str, seed: int, control: str | None,
) -> dict[str, Any]:
    if control is not None:
        return _run_transcript_control(
            root, seed, inject_transcript=control == "transcript_control",
            require_transcript=True,
        )
    if arm == "durable":
        return _run_durable(root, scenario, seed)
    if arm == "manual":
        return _run_manual(root, scenario, seed)
    raise LaunchError(f"unknown arm {arm}")


def execute_matrix(
    root: Path,
    cell_runner: Callable[[Path, str, str, int, str | None], dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool, str]:
    """Run the frozen order and stop immediately after the first rejection."""
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    cells: list[dict[str, Any]] = []
    stopped = False
    reason = ""
    with tempfile.TemporaryDirectory(prefix=".n1-formal-", dir=work) as temporary:
        base = Path(temporary)
        jobs = [
            (arm, scenario, seed, None)
            for arm in ("durable", "manual")
            for scenario in SCENARIOS
            for seed in SEEDS
        ] + [
            ("durable", "direction_ab", seed, control)
            for control in ("transcript_control", "missing_state_mutant")
            for seed in SEEDS
        ]
        for index, (arm, scenario, seed, control) in enumerate(jobs):
            cell_root = base / f"cell-{index}"
            cell_root.mkdir()
            try:
                cell = cell_runner(cell_root, arm, scenario, seed, control)
            except BaseException as exc:  # preserve the failed cell and stop closed
                cell = {
                    "cell_id": f"error:{arm}:{scenario}:{seed}", "arm": arm,
                    "scenario": scenario, "seed": seed, "control": control,
                    "errors": [f"{type(exc).__name__}: {exc}"], "metrics": {},
                }
            cells.append(cell)
            _write_json(root / "cells" / f"{len(cells):02d}.json", cell)
            accepted, reason = accept_cell(cell)
            if not accepted:
                stopped = True
                break
    return cells, stopped, reason


def _write_evidence(
    root: Path, cells: list[dict[str, Any]], stopped: bool, reason: str,
    launch: dict[str, Any],
) -> dict[str, Any]:
    raw = {
        "schema_version": 1, "host": "lambda10", "formal": True,
        "live_calls": 0, "slot_tag": launch["slot_tag"],
        "source_commit": launch["source_commit"], "source_pin": launch["source_pin"],
        "cells": cells, "stopped": stopped, "stop_reason": reason,
        "acceptance": "frozen N1 matrix; stop on first non-clean cell",
    }
    _write_json(root / "raw.json", raw)
    if not stopped and len(cells) == 32:
        summary = summarize(raw)
        summary.pop("offline_mechanism_pass", None)
        hypotheses = summary.pop("hypotheses")
        summary["hypotheses"] = {
            "H_N1.1_formal_supported": hypotheses["H_N1.1_offline_supported"],
            "H_N1.2_formal_supported": hypotheses["H_N1.2_offline_supported"],
            "H_N1.3_matched_distinction_observed": hypotheses["H_N1.3_matched_distinction_observed"],
            "H_N1.4": hypotheses["H_N1.4"],
        }
        summary["formal"] = True
        summary["host"] = "lambda10"
        summary["slot_tag"] = launch["slot_tag"]
        summary["source_commit"] = launch["source_commit"]
        summary["source_pin"] = launch["source_pin"]
        summary["formal_mechanism_pass"] = all(accept_cell(cell)[0] for cell in cells)
        summary["interpretation"] = (
            "Deterministic lambda10/A7 mechanism evidence only; no live-model, "
            "speed, superiority, paid, or first-of-kind claim."
        )
    else:
        summary = {
            "schema_version": 1, "host": "lambda10", "formal": True,
            "live_calls": 0, "formal_mechanism_pass": False,
            "cells_executed": len(cells), "stopped": stopped, "stop_reason": reason,
        }
    _write_json(root / "formal-summary.json", summary)
    files = sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.name != "SHA256SUMS"
    )
    (root / "SHA256SUMS").write_text("".join(
        f"{sha256(path)}  {path.relative_to(root)}\n" for path in files
    ), encoding="utf-8")
    return raw


def run_formal(
    *, slot_tag: str, source_commit: str, source_pin: str, output_root: Path,
    hostname: str | None = None, env: dict[str, str] | None = None,
    proc_root: Path = Path("/proc"), raw_base: Path = RAW_BASE,
    pid: int | None = None,
    cell_runner: Callable[[Path, str, str, int, str | None], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Path]:
    """Validate every launch guard before creating or executing any cell."""
    actual_host = hostname or socket.gethostname()
    if actual_host != "lambda10":
        raise LaunchError(f"formal N1 runs require lambda10 (host={actual_host})")
    validate_source(ROOT, source_commit, source_pin)
    environment = os.environ if env is None else env
    full_tag = validate_slot(slot_tag, environment, proc_root, pid or os.getpid())
    root = validate_output_root(output_root, slot_tag, raw_base)
    root.mkdir()
    launch = {
        "host": actual_host, "slot_tag": full_tag, "source_commit": source_commit,
        "source_pin": source_pin, "output_root": str(root), "live_calls": 0,
        "slot_ancestor_verified": True,
        "formal_runner_sha256": sha256(Path(__file__)),
        "max_run_s": int(environment["A7_MAX_RUN_S"]),
        "max_wait_s": int(environment["A7_MAX_WAIT_S"]),
    }
    _write_json(root / "launch.json", launch)
    cells, stopped, reason = execute_matrix(root, cell_runner or _default_cell_runner)
    raw = _write_evidence(root, cells, stopped, reason, launch)
    return raw, root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot-tag", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-pin", required=True)
    parser.add_argument("--output-root", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        raw, root = run_formal(
            slot_tag=args.slot_tag, source_commit=args.source_commit,
            source_pin=args.source_pin, output_root=args.output_root,
        )
    except Exception as exc:
        print(f"formal N1 launch/run failed closed: {type(exc).__name__}: {exc}")
        return 2
    print(f"formal evidence: {root / 'raw.json'}")
    return 2 if raw.get("stopped") else 0


if __name__ == "__main__":
    raise SystemExit(main())
