#!/usr/bin/env python3
"""Run-scoped SnugPy isolation sampler and fail-closed evidence analyzer.

Polling is operator evidence, not continuous proof.  The analyzer deliberately
rejects incomplete identity, process, timing, and external A7 records.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BUILD_CORES = "36-47"
TIMING_CORES = "12-15"
A7_CORES = "0-11"
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z")
RUN_ID = re.compile(r"[A-Za-z0-9_.-]+")
ROLES = {"controller", "controller_child", "agent", "agent_child", "build", "timing", "unknown"}
MODULES = {
    "research.v1_scale.snugpy.run_p1": "controller",
    "research.v1_scale.snugpy.live_agent": "agent",
    "research.v1_scale.snugpy.timing_ab": "timing",
    "snugpy_build.cli": "build",
    "test": "build",  # CPython regrtest/full-gate module
}
WRAPPERS = {"env", "taskset", "nice", "ionice", "timeout", "bash", "sh", "time"}
CHILD_ROLE = {
    "controller": "controller_child", "controller_child": "controller_child",
    "agent": "agent_child", "agent_child": "agent_child",
    "build": "build", "timing": "timing", "ignore": "controller_child",
}


def utc_now(timespec: str = "microseconds") -> str:
    return datetime.now(timezone.utc).isoformat(timespec=timespec).replace("+00:00", "Z")


def parse_time(value: object) -> datetime:
    if not isinstance(value, str) or not ISO.fullmatch(value):
        raise ValueError("invalid ISO timestamp")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.tzinfo != timezone.utc:
        raise ValueError("timestamp is not UTC")
    return parsed


def gate_time(value: str) -> str:
    """Whole-second display for the frozen gate; the hashed raw log stays authoritative."""
    return parse_time(value).replace(microsecond=0).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_time(value: object) -> bool:
    try:
        parse_time(value)
        return True
    except ValueError:
        return False


def cores(text: str) -> set[int]:
    if not isinstance(text, str) or len(text) > 256 or not re.fullmatch(r"\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*", text):
        raise ValueError(f"invalid CPU affinity {text!r}")
    out: set[int] = set()
    for part in text.split(","):
        bounds = part.split("-", 1)
        lo, hi = int(bounds[0]), int(bounds[-1])
        if lo < 0 or hi < lo or hi > 4095:
            raise ValueError(f"invalid CPU affinity {text!r}")
        out.update(range(lo, hi + 1))
    return out


def explicit_role(pid: int, sid: int, cmdline: tuple[str, ...]) -> str:
    # Only the authenticated session leader is ignored.  Sampler text in an
    # arbitrary argument never hides a process, and ignore never propagates.
    if pid == sid and any(Path(arg).name == "p1_launch.sh" for arg in cmdline):
        return "ignore"
    if (len(cmdline) >= 3 and Path(cmdline[0]).name.startswith("python") and cmdline[1] == "-m"):
        return MODULES.get(cmdline[2], "unknown")
    return "unknown"


def _proc_entries(root: Path):
    for entry in root.iterdir():
        if entry.name.isdigit() and entry.is_dir():
            yield int(entry.name), entry


def _stat_fields(directory: Path) -> list[str]:
    stat = (directory / "stat").read_text()
    return stat[stat.rfind(")") + 2 :].split()


def _process(pid: int, directory: Path) -> dict | None:
    try:
        fields = _stat_fields(directory)
        status = (directory / "status").read_text()
        affinity = re.search(r"^Cpus_allowed_list:\s*(\S+)", status, re.M).group(1)
        cmdline = tuple(part.decode() for part in (directory / "cmdline").read_bytes().split(b"\0") if part)
        return {"pid": pid, "ppid": int(fields[1]), "sid": int(fields[3]), "state": fields[0],
                "cpu": int(fields[36]), "affinity": affinity, "cmdline": cmdline}
    except (OSError, ValueError, IndexError, AttributeError, UnicodeError):
        return None


def sample_processes(root: Path, sid: int, own_pid: int) -> tuple[list[dict], list[dict], list[str]]:
    observed: dict[int, dict] = {}
    a7 = []
    errors = []
    for pid, directory in _proc_entries(root):
        if pid == own_pid:
            continue
        proc = _process(pid, directory)
        if proc is None:
            try:
                if int(_stat_fields(directory)[3]) == sid:
                    errors.append(f"unreadable target process pid={pid}")
            except FileNotFoundError:
                pass  # unrelated short-lived processes commonly disappear during a /proc scan
            except (OSError, ValueError, IndexError):
                pass
            continue
        cmdline = proc.pop("cmdline")
        proc_sid = proc.pop("sid")
        state = proc.pop("state")
        if state == "Z":
            continue  # a zombie cannot execute or touch a CPU
        if proc_sid == sid:
            observed[pid] = {**proc, "cmdline": cmdline}
        elif any("/var/tmp/pding/a7/" in arg for arg in cmdline):
            a7.append(proc)

    children: dict[int, list[int]] = {}
    for pid, proc in observed.items():
        children.setdefault(proc["ppid"], []).append(pid)

    def resolve(pid: int, seen: frozenset[int] = frozenset()) -> str:
        if pid in seen or pid not in observed:
            return "unknown"
        proc = observed[pid]
        explicit = explicit_role(pid, sid, proc["cmdline"])
        if explicit != "unknown":
            return explicit
        seen = seen | {pid}
        # Known launch wrappers may inherit a known worker role from either
        # direction.  This covers launcher->taskset->...->run_p1 and
        # run_p1->taskset->nice->ionice->timeout->snugpy_build.cli chains.
        if proc["cmdline"] and Path(proc["cmdline"][0]).name in WRAPPERS:
            inherited = {CHILD_ROLE.get(resolve(child, seen), "unknown") for child in children.get(pid, [])}
            inherited.discard("unknown")
            if len(inherited) == 1:
                return inherited.pop()
        parent = resolve(proc["ppid"], seen)
        # Only the exact leader is omitted; its descendants remain visible as
        # controller children and therefore cannot hide by inheriting ignore.
        return CHILD_ROLE.get(parent, "unknown")

    scoped = []
    for pid, proc in observed.items():
        role = resolve(pid)
        if role != "ignore":
            scoped.append({key: value for key, value in proc.items() if key != "cmdline"} | {"role": role})
    return (sorted(scoped, key=lambda p: p["pid"]), sorted(a7, key=lambda p: p["pid"]), sorted(set(errors)))


def a7_locks() -> list[str]:
    try:
        result = subprocess.run(["lslocks", "-n", "-o", "PATH"], capture_output=True, text=True,
                                timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return ["unavailable"]
    return sorted({line.strip() for line in result.stdout.splitlines()
                   if line.strip().endswith(("/a7.lock", "/disk.lock"))})


def launcher_state(root: Path, sid: int) -> str:
    """Return exited only when no live process remains anywhere in the SID."""
    try:
        entries = list(_proc_entries(root))
    except OSError:
        return "unknown"
    for pid, directory in entries:
        try:
            fields = _stat_fields(directory)
            proc_sid, state = int(fields[3]), fields[0]
        except FileNotFoundError:
            continue
        except (OSError, ValueError, IndexError):
            return "unknown"
        if proc_sid == sid and state != "Z":
            return "alive"
    return "exited"


def sampler_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sid", required=True, type=int)
    parser.add_argument("--output", required=True)
    parser.add_argument("--window-s", type=float, default=9000)
    parser.add_argument("--interval-s", type=float, default=30)
    parser.add_argument("--proc-root", type=Path, default=Path("/proc"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not RUN_ID.fullmatch(args.run_id) or args.sid <= 0:
        parser.error("invalid run id or session id")
    if not math.isfinite(args.window_s) or not math.isfinite(args.interval_s) or args.window_s <= 0 or args.interval_s <= 0:
        parser.error("window and interval must be finite and positive")
    if os.getsid(0) == args.sid:
        parser.error("sampler must run outside the target launcher session")

    stream = sys.stdout if args.output == "-" else open(args.output, "x", encoding="utf-8")
    sequence = 0
    def emit(record: dict) -> None:
        stream.write(json.dumps(record, sort_keys=True) + "\n")
        stream.flush()

    emit({"type": "start", "sequence": sequence, "monotonic_ns": time.monotonic_ns(),
          "run_id": args.run_id, "sid": args.sid, "sampler_sid": os.getsid(0), "host": socket.gethostname(),
          "started": utc_now(), "interval_s": args.interval_s, "build_cores": BUILD_CORES, "timing_cores": TIMING_CORES})
    deadline = time.monotonic() + args.window_s
    failed = False
    final_launcher_state = "unknown"
    try:
        while True:
            processes, a7, errors = sample_processes(args.proc_root, args.sid, os.getpid())
            load = [float(value) for value in (args.proc_root / "loadavg").read_text().split()[:3]]
            sequence += 1
            emit({"type": "sample", "sequence": sequence, "monotonic_ns": time.monotonic_ns(),
                  "ts": utc_now(), "load": load, "processes": processes,
                  "a7_processes": a7, "a7_locks": a7_locks(), "errors": errors})
            state = launcher_state(args.proc_root, args.sid)
            if state == "exited":
                final_launcher_state = "exited"
                break
            if state == "unknown":
                emit({"type": "error", "error": "launcher session state could not be read"})
                failed = True
                break
            final_launcher_state = state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                emit({"type": "error", "error": "sample window expired while launcher session was alive"})
                failed = True
                break
            time.sleep(min(args.interval_s, remaining))
    except BaseException as exc:
        emit({"type": "error", "error": f"{type(exc).__name__}: {exc}"})
        raise
    finally:
        sequence += 1
        emit({"type": "end", "sequence": sequence, "monotonic_ns": time.monotonic_ns(),
              "ended": utc_now(), "launcher_state": final_launcher_state})
        if stream is not sys.stdout:
            stream.close()
    return 4 if failed else 0


def invalid(reason: str) -> dict:
    return {"host": "", "started": "", "ended": "", "build_cores": BUILD_CORES,
            "timing_cores": TIMING_CORES, "forbidden_cores_touched": [f"EVIDENCE_INCOMPLETE: {reason}"],
            "build_concurrent_with_timing": False, "a7_block_state": "unconfirmed",
            "evidence_complete": False, "valid": False, "errors": [reason]}


def _int(value: object, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _process_errors(proc: object, a7: bool = False) -> list[str]:
    if not isinstance(proc, dict):
        return ["malformed process record"]
    errors = []
    for key in ("pid", "ppid", "cpu"):
        if not _int(proc.get(key)):
            errors.append(f"malformed process {key}")
    if not isinstance(proc.get("affinity"), str):
        errors.append("malformed process affinity")
    else:
        try:
            cores(proc["affinity"])
        except ValueError:
            errors.append("malformed process affinity")
    if not a7 and proc.get("role") not in ROLES:
        errors.append("unknown or missing process role")
    return errors


def schema_errors(records: list[dict]) -> list[str]:
    if not all(isinstance(record, dict) for record in records):
        return ["every sampler record must be a JSON object"]
    starts = [r for r in records if r.get("type") == "start"]
    ends = [r for r in records if r.get("type") == "end"]
    samples = [r for r in records if r.get("type") == "sample"]
    errors = [f"unexpected record type: {r.get('type')}" for r in records
              if r.get("type") not in ("start", "sample", "end")]
    if len(starts) != 1 or len(ends) != 1 or not samples or records[0] is not starts[0] or records[-1] is not ends[0]:
        return errors + ["expected one boundary start, one boundary end, and at least one sample"]
    start, end = starts[0], ends[0]
    for key in ("run_id", "host"):
        if not isinstance(start.get(key), str) or not start[key]:
            errors.append(f"invalid start {key}")
    for key in ("sid", "sampler_sid", "sequence", "monotonic_ns"):
        if not _int(start.get(key), 1 if key != "sequence" else 0):
            errors.append(f"invalid start {key}")
    if _int(start.get("sid"), 1) and start.get("sampler_sid") == start.get("sid"):
        errors.append("sampler shares the target session")
    if not valid_time(start.get("started")) or not valid_time(end.get("ended")):
        errors.append("invalid boundary timestamp")
    for key in ("sequence", "monotonic_ns"):
        if not _int(end.get(key), 1):
            errors.append(f"invalid end {key}")
    if end.get("launcher_state") != "exited":
        errors.append("sampler did not record confirmed session exit")
    interval = start.get("interval_s")
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval) or interval <= 0:
        errors.append("invalid sample interval")
    if start.get("build_cores") != BUILD_CORES or start.get("timing_cores") != TIMING_CORES:
        errors.append("core declaration mismatch")
    for sample in samples:
        if not valid_time(sample.get("ts")):
            errors.append("invalid sample timestamp")
        for key in ("sequence", "monotonic_ns"):
            if not _int(sample.get(key), 1):
                errors.append(f"invalid sample {key}")
        load = sample.get("load")
        if (not isinstance(load, list) or len(load) != 3 or
                any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in load)):
            errors.append("invalid load sample")
        for key in ("processes", "a7_processes", "a7_locks", "errors"):
            if not isinstance(sample.get(key), list):
                errors.append(f"missing or invalid sample {key}")
        if isinstance(sample.get("errors"), list):
            if any(not isinstance(error, str) for error in sample["errors"]):
                errors.append("malformed sampler error record")
            if sample["errors"]:
                errors.append("sampler recorded process-read errors")
        if isinstance(sample.get("a7_locks"), list):
            for lock in sample["a7_locks"]:
                if not isinstance(lock, str) or not lock.startswith("/") or not lock.endswith(("/a7.lock", "/disk.lock")):
                    errors.append("A7 lock observation unavailable or malformed")
        for key, a7 in (("processes", False), ("a7_processes", True)):
            if isinstance(sample.get(key), list):
                for proc in sample[key]:
                    errors.extend(_process_errors(proc, a7=a7))
    if not errors:
        ordered = [start, *samples, end]
        if start["sequence"] != 0 or [s["sequence"] for s in samples] != list(range(1, len(samples) + 1)) \
                or end["sequence"] != len(samples) + 1:
            errors.append("noncontiguous sampler sequence (missing or inserted records)")
        monotonic = [r["monotonic_ns"] for r in ordered]
        if any(later <= earlier for earlier, later in zip(monotonic, monotonic[1:])):
            errors.append("nonmonotonic sampler clock")
        walls = [parse_time(start["started"]), *(parse_time(s["ts"]) for s in samples), parse_time(end["ended"])]
        if any(later < earlier for earlier, later in zip(walls, walls[1:])) or \
                any(later == earlier for earlier, later in zip(walls[1:-1], walls[2:-1])):
            errors.append("nonmonotonic or equal sample timestamps")
        max_gap = max(5.0, 2.0 * float(interval) + 1.0)
        if any((later - earlier) / 1e9 > max_gap for earlier, later in zip(monotonic, monotonic[1:])):
            errors.append("sampling gap exceeds the declared interval tolerance")
    return errors


def attestation_errors(attestation: object, start: dict, end: dict, expected_run_id: str,
                       expected_host: str) -> list[str]:
    if not isinstance(attestation, dict):
        return ["external A7 attestation is required"]
    errors = []
    if attestation.get("run_id") != expected_run_id or attestation.get("host") != expected_host:
        errors.append("A7 attestation run/host mismatch")
    if not valid_time(attestation.get("started")) or not valid_time(attestation.get("ended")):
        errors.append("invalid A7 attestation window")
    elif not (parse_time(attestation["started"]) <= parse_time(start["started"]) and
              parse_time(attestation["ended"]) >= parse_time(end["ended"])):
        errors.append("A7 attestation does not cover the sampler window")
    if attestation.get("state") not in ("idle", "running_cores_0-11_only"):
        errors.append("invalid A7 attestation state")
    if not isinstance(attestation.get("source"), str) or not attestation["source"]:
        errors.append("A7 attestation source is required")
    return errors


def analyze_records(records: list[dict], expected_host: str = "lambda10", expected_run_id: str = "",
                    expected_sid: int = 0, a7_attestation: object = None) -> dict:
    errors = schema_errors(records)
    if errors:
        return invalid("; ".join(sorted(set(errors))))
    if not RUN_ID.fullmatch(expected_run_id):
        return invalid("a nonempty valid expected run id is required")
    if not _int(expected_sid, 1):
        return invalid("a positive expected session id is required")
    if expected_host != "lambda10":
        return invalid("isolation evidence is valid only for lambda10")
    start, end = records[0], records[-1]
    samples = records[1:-1]
    if start["run_id"] != expected_run_id:
        errors.append("run id mismatch")
    if start["sid"] != expected_sid:
        errors.append("session id mismatch")
    if start["host"] != expected_host:
        errors.append("host mismatch")
    if parse_time(start["started"]) > parse_time(end["ended"]):
        errors.append("invalid time window")
    errors.extend(attestation_errors(a7_attestation, start, end, expected_run_id, expected_host))

    build_allowed, timing_allowed, a7_allowed = cores(BUILD_CORES), cores(TIMING_CORES), cores(A7_CORES)
    violations: list[str] = []
    build_seen = timing_seen = concurrent = False
    build_instants = timing_instants = 0
    a7_observed = False
    for sample in samples:
        sample_build = sample_timing = False
        for proc in sample["processes"]:
            affinity, cpu, role = cores(proc["affinity"]), proc["cpu"], proc["role"]
            if role == "unknown":
                errors.append(f"unclassified same-session process pid={proc['pid']}")
                continue
            allowed = {"controller": build_allowed, "controller_child": build_allowed,
                       "agent": build_allowed, "agent_child": build_allowed,
                       "build": build_allowed, "timing": timing_allowed}[role]
            if not affinity <= allowed or cpu not in affinity:
                violations.append(f"{sample['ts']} pid={proc['pid']} role={role} "
                                  f"affinity={proc['affinity']} cpu={cpu}")
            sample_build |= role == "build"
            sample_timing |= role == "timing"
        for proc in sample["a7_processes"]:
            affinity, cpu = cores(proc["affinity"]), proc["cpu"]
            if not affinity <= a7_allowed or cpu not in affinity:
                violations.append(f"{sample['ts']} A7 pid={proc['pid']} "
                                  f"affinity={proc['affinity']} cpu={cpu}")
        build_seen |= sample_build
        timing_seen |= sample_timing
        build_instants += int(sample_build)
        timing_instants += int(sample_timing)
        concurrent |= sample_build and sample_timing
        a7_observed |= bool(sample["a7_processes"] or sample["a7_locks"])
    if not build_seen:
        errors.append("no snugpy_build worker directly observed")
    if not timing_seen:
        errors.append("no timing_ab worker directly observed")
    state = a7_attestation.get("state") if isinstance(a7_attestation, dict) else "unconfirmed"
    if a7_observed and state == "idle":
        errors.append("sampler observed A7 activity but attestation says idle")
        state = "unconfirmed"
    if errors:
        state = "unconfirmed"

    forbidden = violations + [f"EVIDENCE_INCOMPLETE: {error}" for error in sorted(set(errors))]
    valid = not forbidden and not concurrent and state in ("idle", "running_cores_0-11_only")
    return {"host": start["host"], "started": gate_time(start["started"]), "ended": gate_time(end["ended"]),
            "build_cores": BUILD_CORES, "timing_cores": TIMING_CORES,
            "forbidden_cores_touched": forbidden, "build_concurrent_with_timing": concurrent,
            "a7_block_state": state, "run_id": start["run_id"], "sid": start["sid"],
            "sampler_samples": len(samples), "sampler_instants_with_build_workers": build_instants,
            "sampler_instants_with_timing_workers": timing_instants,
            "worker_affinity_violations": len(violations), "evidence_complete": not errors,
            "valid": valid, "errors": sorted(set(errors)),
            "note": "G6 also requires the external A7 attestation and mandatory report-wrapper revalidation."}


def analyzer_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sampler-log", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sid", required=True, type=int)
    parser.add_argument("--a7-attestation", required=True, type=Path)
    args = parser.parse_args(argv)
    if not RUN_ID.fullmatch(args.run_id) or args.sid <= 0:
        parser.error("a nonempty valid run id and positive session id are required")
    sampler_bytes = attestation_bytes = b""
    try:
        sampler_bytes = args.sampler_log.read_bytes()
        attestation_bytes = args.a7_attestation.read_bytes()
        records = [json.loads(line) for line in sampler_bytes.decode().splitlines() if line.strip()]
        attestation = json.loads(attestation_bytes)
        result = analyze_records(records, expected_run_id=args.run_id, expected_sid=args.sid,
                                 a7_attestation=attestation)
        result["sampler_log_sha256"] = hashlib.sha256(sampler_bytes).hexdigest()
        result["a7_attestation_sha256"] = hashlib.sha256(attestation_bytes).hexdigest()
    except Exception as exc:
        result = invalid(f"malformed input: {type(exc).__name__}: {exc}")
    result["analyzer_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"valid": result["valid"], "errors": result.get("errors", []),
                      "forbidden_cores_touched": result["forbidden_cores_touched"]}, indent=2))
    return 0 if result["valid"] else 3


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "analyze":
        raise SystemExit(analyzer_main(sys.argv[2:]))
    raise SystemExit(sampler_main(sys.argv[1:]))
