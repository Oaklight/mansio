"""Core-readiness cell runner delegating execution and analysis to v1_scale.

Live cells are intentionally host-guarded.  The candidate changes only shard
selection and queue construction; the base producer, cell loop, oracle, and
analysis remain the v1_scale implementations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import partial, wraps
from pathlib import Path

from research.core_polling import N3_SYSTEMS, arm_flags, is_candidate
from research.v1_scale import runner as base_runner
from research.v1_scale.hostguard import require_lambda10
from research.v1_scale.queues import MansioSystem
from research.v1_scale.queues import make_system as base_make_system
from research.v1_scale.runner import Cell as BaseCell

_BASE_PROVENANCE = base_runner.provenance

PRODUCTION_HEAD = "2816290b82903cfd32aa70fa558e8bc636d245c8"
PRODUCTION_TREE = "9a42e2171f8ddb2210fe74b96d6255a4355b830d"
BASELINE_HARNESS_TREE = "6505a5b9d9a26616c1d6d5c3a805515a254279b3"
MIN_MEM_AVAILABLE_KB = 6 * 1024 * 1024
MAX_CANDIDATE_THREADS_PER_SHARD = 32
MAX_SAMPLED_RSS_MB = 8192


@dataclass(frozen=True)
class ArmConfig:
    """Explicit process-pool and readiness resources for one candidate arm."""

    system: str
    db_workers: int = 2
    work_workers: int = 2
    readiness_min_interval_s: float = 0.02
    readiness_max_interval_s: float = 1.0
    sync_work: bool = False
    local_write_admission: bool = False
    max_inflight: int | None = 128
    n3_profile: bool = False
    readiness: bool = True
    elastic: bool = True

    def __post_init__(self) -> None:
        if not (is_candidate(self.system) or self.n3_profile or self.system in N3_SYSTEMS):
            raise ValueError(f"not a core-polling arm: {self.system}")
        if self.db_workers < 1 or self.work_workers < 1:
            raise ValueError("db_workers and work_workers must be positive")
        if self.readiness_min_interval_s <= 0:
            raise ValueError("readiness min interval must be positive")
        if self.readiness_max_interval_s < self.readiness_min_interval_s:
            raise ValueError("readiness max interval must be >= min interval")
        if self.max_inflight is not None and self.max_inflight < 1:
            raise ValueError("max_inflight must be positive")


def resolve_arm(
    system: str,
    *,
    db_workers: int = 2,
    work_workers: int = 2,
    poll_s: float = 0.02,
    readiness_max_interval_s: float | None = None,
    local_write_admission: bool | None = None,
    max_inflight: int | None = 128,
    n3_profile: bool = False,
) -> ArmConfig | None:
    """Resolve candidate defaults; legacy non-candidate systems retain base behavior."""
    n3 = bool(n3_profile or system in {"mansio_elastic_only", "mansio_readiness_only"})
    if not (is_candidate(system) or n3):
        return None
    if readiness_max_interval_s is None:
        readiness_max_interval_s = 5.0 if system.endswith("_idle") else 1.0
    if local_write_admission is None:
        local_write_admission = os.environ.get("MANSIO_V1_LOCAL_WRITE_ADMISSION") == "1"
    if system in N3_SYSTEMS:
        readiness, elastic = arm_flags(system)
    else:
        readiness, elastic = True, True
    return ArmConfig(
        system=system,
        db_workers=db_workers,
        work_workers=work_workers,
        readiness_min_interval_s=poll_s,
        readiness_max_interval_s=readiness_max_interval_s,
        sync_work=system.endswith("_sync"),
        local_write_admission=local_write_admission,
        max_inflight=max_inflight,
        n3_profile=n3,
        readiness=readiness,
        elastic=elastic,
    )


@dataclass(frozen=True)
class CoreCell(BaseCell):
    """Base cell plus candidate resources, included in its work-directory id."""

    db_workers: int = 2
    work_workers: int = 2
    readiness_max_interval_s: float | None = None
    max_inflight: int = 128

    def arm(self) -> ArmConfig:
        arm = arm_for_cell(self)
        assert arm is not None
        return arm

    @property
    def id(self) -> str:
        arm = self.arm()
        inflight = "unbounded" if arm.max_inflight is None else str(arm.max_inflight)
        suffix = (
            f"db{arm.db_workers}-w{arm.work_workers}-"
            f"r{arm.readiness_max_interval_s:g}-i{inflight}"
        )
        if arm.local_write_admission:
            suffix += "-lwa1"
        if arm.n3_profile:
            suffix += "-n3"
        return f"{super().id}-{suffix}"


def arm_for_cell(cell: BaseCell) -> ArmConfig | None:
    n3 = bool(getattr(cell, "n3_profile", False)) or cell.system in {
        "mansio_elastic_only", "mansio_readiness_only"
    }
    return resolve_arm(
        cell.system,
        db_workers=getattr(cell, "db_workers", 2),
        work_workers=getattr(cell, "work_workers", 2),
        poll_s=cell.poll_s,
        readiness_max_interval_s=getattr(cell, "readiness_max_interval_s", None),
        local_write_admission=getattr(cell, "local_write_admission", None),
        max_inflight=getattr(cell, "max_inflight", 128),
        n3_profile=n3,
    )


def make_system(name: str, db: Path, lease_ms: int):
    """Use production mailbox introspection for candidates and base otherwise."""
    if is_candidate(name):
        return MansioSystem(db, lease_ms)
    return base_make_system(name, db, lease_ms)


def shard_module(cfg: dict, arm: ArmConfig | None) -> str:
    """Route N3 cells to the factorial shard implementations; legacy arms unchanged."""
    if arm is not None and arm.n3_profile:
        if cfg["role"] == "producer":
            return "research.core_polling.threaded_shard"
        if arm.elastic:
            return "research.core_polling.shard"
        return "research.core_polling.threaded_shard"
    if arm is not None and cfg["role"] == "shard":
        return "research.core_polling.shard"
    return "research.v1_scale.shard"


def spawn(
    cfg: dict,
    wd: Path,
    name: str,
    *,
    arm: ArmConfig | None = None,
) -> subprocess.Popen:
    """Spawn a base-compatible child, aliasing only the producer's queue name."""
    cfg = dict(cfg, out=str(wd / f"{name}.out.json"))
    if arm is not None:
        cfg["arm"] = asdict(arm)
        if cfg["role"] == "producer":
            # The unmodified base producer knows the production queue as mansio.
            cfg["system"] = "mansio"
    module = shard_module(cfg, arm)
    cfgp = wd / f"{name}.cfg.json"
    cfgp.write_text(json.dumps(cfg))
    env = dict(
        os.environ,
        PYTHONPATH=f"{base_runner.REPO / 'src'}:{base_runner.REPO}",
        PYTHONDONTWRITEBYTECODE="1",
    )
    if arm is not None and arm.n3_profile:
        env["MANSIO_N3_PROFILE"] = "1"
    with open(wd / f"{name}.log", "w") as log:
        return subprocess.Popen(
            [sys.executable, "-m", module, str(cfgp)],
            cwd=base_runner.REPO,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def provenance() -> dict:
    """Add core adapter identity without discarding base harness identity."""
    result = _BASE_PROVENANCE()
    head = base_runner.git("rev-parse", "HEAD")
    result.update(
        {
            "base_harness_head": head,
            "base_harness_tree": result.get("harness_tree", ""),
            "core_polling_head": head,
            "core_polling_tree": base_runner.git(
                "rev-parse", "HEAD:research/core_polling"
            ),
            "core_polling_dirty": bool(
                base_runner.git(
                    "status", "--porcelain", "--", "research/core_polling"
                )
            ),
        }
    )
    result["dirty"] = bool(result["dirty"] or result["core_polling_dirty"])
    return result


@contextmanager
def _run_globals(cell: BaseCell, arm: ArmConfig | None) -> Iterator[None]:
    """Adapt candidate globals and guard analysis for both matched arms."""
    names = ("make_system", "spawn", "provenance", "analyze_cell")
    previous = {name: getattr(base_runner, name) for name in names}
    base_runner.make_system = make_system
    base_runner.spawn = partial(spawn, arm=arm)
    base_runner.provenance = provenance
    base_runner.analyze_cell = _analysis_guard(previous["analyze_cell"], arm)
    try:
        yield
    finally:
        for name, value in previous.items():
            setattr(base_runner, name, value)


def run_cell(cell: BaseCell, keep: bool = False) -> dict:
    """Run base Cell/oracle/analysis with output and protocol validation."""
    arm = arm_for_cell(cell)
    with _run_globals(cell, arm):
        return base_runner.run_cell(cell, keep=keep)


# -- fail-closed formal execution and evidence guards ----------------------


def _git_tree_hash(root: Path) -> str:
    """Hash working-tree bytes in Git tree format, ignoring Python caches."""

    def blob(data: bytes) -> bytes:
        return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).digest()

    def walk(directory: Path) -> bytes | None:
        entries: list[tuple[bytes, bytes]] = []
        for path in directory.iterdir():
            if path.name == "__pycache__" or path.suffix == ".pyc":
                continue
            if path.is_symlink():
                mode = "120000"
                oid = blob(os.readlink(path).encode())
                sort_name = path.name
            elif path.is_dir():
                child = walk(path)
                if child is None:
                    continue
                mode = "40000"
                oid = child
                sort_name = path.name + "/"
            elif path.is_file():
                mode = "100755" if path.stat().st_mode & 0o111 else "100644"
                oid = blob(path.read_bytes())
                sort_name = path.name
            else:
                raise ValueError(f"unsupported source entry: {path}")
            entries.append(
                (sort_name.encode(), f"{mode} {path.name}".encode() + b"\0" + oid)
            )
        if not entries:
            return None
        payload = b"".join(entry for _, entry in sorted(entries))
        return hashlib.sha1(b"tree " + str(len(payload)).encode() + b"\0" + payload).digest()

    result = walk(root)
    if result is None:
        raise ValueError(f"empty source tree: {root}")
    return result.hex()


def _proc_ancestors(proc: Path) -> list[tuple[int, str]]:
    ancestors: list[tuple[int, str]] = []
    pid = os.getpid()
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        stat_parts = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        command = (proc / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode()
        ancestors.append((pid, command))
        pid = int(stat_parts[1])
    return ancestors


def verify_slot_lock(
    *, proc: Path = Path("/proc"), lock_path: Path = Path("/var/tmp/pding/a7/a7.lock")
) -> None:
    """Require a slot.sh ancestor and its A7 flock in proc's lock table."""
    ancestors = _proc_ancestors(proc)
    if not any("slot.sh" in command for _, command in ancestors):
        raise RuntimeError("formal cell requires a parent research/a7_perf/slot.sh")
    lock_stat = lock_path.stat()
    expected_device = (
        os.major(lock_stat.st_dev),
        os.minor(lock_stat.st_dev),
        lock_stat.st_ino,
    )
    inherited = False
    for pid, _ in ancestors:
        fd_root = proc / str(pid) / "fd"
        if not fd_root.is_dir():
            continue
        for descriptor in fd_root.iterdir():
            try:
                target = descriptor.stat()
            except FileNotFoundError:
                continue
            if (os.major(target.st_dev), os.minor(target.st_dev), target.st_ino) == expected_device:
                inherited = True
                break
        if inherited:
            break
    if not inherited:
        raise RuntimeError("slot.sh ancestor does not hold an inherited A7 lock descriptor")
    for line in (proc / "locks").read_text().splitlines():
        parts = line.split()
        if len(parts) < 7 or parts[1] != "FLOCK" or parts[3] != "WRITE":
            continue
        major, minor, inode = parts[5].split(":")
        # /proc/locks uses hex major/minor but a DECIMAL inode.
        device = (int(major, 16), int(minor, 16), int(inode))
        if device == expected_device:
            # slot.sh's short-lived flock child may be the recorded owner even
            # though its long-lived parent retains the inherited descriptor.
            return
    raise RuntimeError("A7 lock file has no exclusive flock holder")


def _git_output(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=base_runner.REPO, capture_output=True, text=True, check=check
    )


def verify_source_tree() -> dict[str, str]:
    """Pin committed/archived source and harness bytes to the assigned head."""
    source_head = os.environ.get("MANSIO_A7_SOURCE_HEAD", "")
    harness_head = os.environ.get("MANSIO_A7_HARNESS_HEAD", "")
    harness_tree = os.environ.get("MANSIO_A7_HARNESS_TREE", "")
    if source_head != PRODUCTION_HEAD:
        raise RuntimeError(f"MANSIO_A7_SOURCE_HEAD must equal {PRODUCTION_HEAD}")
    if len(harness_head) != 40 or len(harness_tree) != 40:
        raise RuntimeError("full MANSIO_A7_HARNESS_HEAD and MANSIO_A7_HARNESS_TREE are required")
    actual = {
        "source_tree": _git_tree_hash(base_runner.REPO / "src" / "mansio_v1"),
        "baseline_harness_tree": _git_tree_hash(base_runner.REPO / "research" / "v1_scale"),
        "harness_tree": _git_tree_hash(base_runner.REPO / "research" / "core_polling"),
    }
    if actual["source_tree"] != PRODUCTION_TREE:
        raise RuntimeError(f"production source tree mismatch: {actual['source_tree']}")
    if actual["baseline_harness_tree"] != BASELINE_HARNESS_TREE:
        raise RuntimeError("frozen research/v1_scale tree mismatch")
    if actual["harness_tree"] != harness_tree:
        raise RuntimeError(f"candidate harness tree mismatch: {actual['harness_tree']}")
    if (base_runner.REPO / ".git").exists():
        head = _git_output("rev-parse", "HEAD").stdout.strip()
        if head != harness_head:
            raise RuntimeError(f"integrated HEAD {head} != assigned {harness_head}")
        ancestor = _git_output("merge-base", "--is-ancestor", PRODUCTION_HEAD, "HEAD", check=False)
        if ancestor.returncode != 0:
            raise RuntimeError("assigned harness head does not contain the pinned production head")
        dirty = _git_output(
            "status", "--porcelain", "--", "src/mansio_v1", "research/v1_scale", "research/core_polling"
        ).stdout.strip()
        if dirty:
            raise RuntimeError("formal source/harness trees must be committed and clean")
    else:
        tree_head = (base_runner.REPO / "TREE_HEAD").read_text().strip()
        if tree_head != harness_head:
            raise RuntimeError("archived TREE_HEAD does not match assigned harness head")
    return {"source_head": source_head, "harness_head": harness_head, **actual}


def _formal_resources() -> tuple[int, set[int], int]:
    meminfo = Path("/proc/meminfo").read_text()
    available = next(
        (int(line.split()[1]) for line in meminfo.splitlines() if line.startswith("MemAvailable:")),
        0,
    )
    return available, set(os.sched_getaffinity(0)), os.nice(0)


def verify_formal_cell(cell: BaseCell, *, window_tag: str | None = None) -> dict[str, str]:
    """Fail before creating output if host/window/source/resources are wrong."""
    require_lambda10("research/core_polling/runner.py")
    expected_tag = window_tag or f"core-readiness-{cell.id}"
    if os.environ.get("MANSIO_A7_WINDOW_GO") != expected_tag:
        raise RuntimeError(f"MANSIO_A7_WINDOW_GO must equal {expected_tag!r}")
    provenance = verify_source_tree()
    verify_slot_lock()
    available, affinity, nice = _formal_resources()
    if available < MIN_MEM_AVAILABLE_KB:
        raise RuntimeError(f"MemAvailable {available} KiB is below 6 GiB")
    if affinity != set(range(12)):
        raise RuntimeError("formal cells require taskset -c 0-11")
    if nice != 10:
        raise RuntimeError("formal cells require nice -n 10")
    return provenance


def dependency_coverage(workload: object) -> dict[str, int]:
    """Count same/cross edges and mixed tasks without changing the workload."""
    projects = {task.id: task.project for task in workload.tasks}
    coverage = {
        "intra_edges": 0,
        "inter_edges": 0,
        "mixed_tasks": 0,
        "intra_only_tasks": 0,
        "inter_only_tasks": 0,
    }
    for task in workload.tasks:
        kinds = {
            "intra" if projects[dependency] == task.project else "inter"
            for dependency in task.deps
        }
        coverage["intra_edges"] += sum(
            projects[dependency] == task.project for dependency in task.deps
        )
        coverage["inter_edges"] += sum(
            projects[dependency] != task.project for dependency in task.deps
        )
        if kinds == {"intra", "inter"}:
            coverage["mixed_tasks"] += 1
        elif kinds == {"intra"}:
            coverage["intra_only_tasks"] += 1
        elif kinds == {"inter"}:
            coverage["inter_only_tasks"] += 1
    return coverage


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number in shard output: {value}")


def validate_output_files(wd: Path, cell: BaseCell) -> None:
    """Reject missing/extra/malformed child output before base analysis."""
    configs = sorted(wd.glob("*.cfg.json"))
    if not configs:
        raise ValueError("no child configs; output integrity cannot be established")
    expected: set[str] = set()
    for config_path in configs:
        cfg = json.loads(config_path.read_text())
        output = Path(cfg["out"])
        expected.add(output.name)
        if not output.is_file():
            raise ValueError(f"missing child output: {output.name}")
        value = json.loads(output.read_text(), parse_constant=_reject_json_constant)
        if not isinstance(value, dict):
            raise TypeError(f"child output is not an object: {output.name}")
        required = {"role", "hist", "claims", "errors", "polls", "lock", "proc", "extra"}
        if not required <= value.keys():
            raise ValueError(f"incomplete child output: {output.name}")
        cfg_arm = cfg.get("arm") or {}
        n3_elastic = bool(cfg_arm.get("n3_profile")) and bool(cfg_arm.get("elastic", True))
        if (is_candidate(cell.system) or cfg_arm.get("n3_profile")) and cfg.get("role") == "shard":
            extra = value["extra"]
            if not {"readiness", "elastic", "dump_errors"} <= extra.keys():
                raise ValueError(f"candidate metrics missing: {output.name}")
            if extra["dump_errors"] or extra["readiness"]["scan_errors"] or extra["elastic"]["errors"]:
                raise ValueError(f"candidate dump/scan/scheduler errors: {output.name}")
            if ((is_candidate(cell.system) and not cfg_arm.get("n3_profile")) or n3_elastic) and (
                value["proc"]["threads"] > MAX_CANDIDATE_THREADS_PER_SHARD
            ):
                raise ValueError(f"candidate thread guard exceeded: {output.name}")
    actual = {path.name for path in wd.glob("*.out.json")}
    if actual != expected:
        raise ValueError(f"extra/unregistered child outputs: {sorted(actual ^ expected)}")


def claim_log_integrity(
    wd: Path, cell: BaseCell, final: dict | None = None
) -> tuple[dict, list[str]]:
    """Reconcile durable (task,fence) logs with each shard's final records."""
    issues: list[str] = []
    report = {
        "log_rows": 0,
        "output_rows": 0,
        "crash_orphans_reconciled": 0,
        "torn_crash_tails": 0,
        "orphans": [],
    }
    seen: dict[tuple[str, int], str] = {}
    for log_path in sorted(wd.glob("*.claims.jsonl")):
        output_path = log_path.with_name(log_path.name.replace(".claims.jsonl", ".out.json"))
        if not output_path.is_file():
            issues.append(f"missing output for claim log {log_path.name}")
            continue
        output = json.loads(output_path.read_text())
        output_keys = {(record[0], record[3]) for record in output["claims"]}
        report["output_rows"] += len(output["claims"])
        if len(output_keys) != len(output["claims"]):
            issues.append(f"duplicate output (task,fence) in {output_path.name}")
        raw = log_path.read_bytes()
        lines = raw.splitlines(keepends=True)
        for index, line in enumerate(lines):
            try:
                record = json.loads(line)
                if not isinstance(record, list) or len(record) < 5:
                    raise ValueError("invalid claim-log record")
                key = (record[0], record[3])
                if not isinstance(key[0], str) or not isinstance(key[1], int):
                    raise TypeError("invalid claim-log key")
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                allowed_tail = (
                    cell.fault == "crash"
                    and log_path.name == "shard0.claims.jsonl"
                    and index == len(lines) - 1
                    and not raw.endswith(b"\n")
                )
                if allowed_tail:
                    report["torn_crash_tails"] += 1
                    continue
                issues.append(f"malformed claim log {log_path.name}:{index + 1}: {exc}")
                continue
            report["log_rows"] += 1
            if key in seen:
                issues.append(
                    f"duplicate durable (task,fence) {key} in {seen[key]} and {log_path.name}"
                )
            else:
                seen[key] = log_path.name
            if key not in output_keys:
                if cell.fault == "crash" and log_path.name == "shard0.claims.jsonl":
                    report["crash_orphans_reconciled"] += 1
                    if len(report["orphans"]) < 32:
                        report["orphans"].append(
                            {"log": log_path.name, "task": key[0], "fence": key[1]}
                        )
                    if final is not None:
                        row = final.get(key[0])
                        if row is None:
                            issues.append(f"crash orphan missing from final DB: {key[0]}")
                        elif row[0] != "acked":
                            issues.append(
                                f"crash orphan final status {row[0]}: {key[0]}"
                            )
                else:
                    issues.append(f"unreconciled claim {key} in {log_path.name}")
    return report, issues


def protocol_issues(result: dict, cell: BaseCell, coverage: dict[str, int]) -> list[str]:
    """Return frozen stop-rule violations while preserving all raw metrics."""
    issues: list[str] = []
    if "status" in result and result["status"] != "ok":
        issues.append(f"status={result['status']}")
        return issues
    if "end_reason" in result and result["end_reason"] != "drained":
        issues.append(f"end_reason={result['end_reason']}")
    counts = result["counts"]
    checks = result["checks"]
    final_status = counts.get("final_status", {})
    if final_status.get("acked", 0) != counts["n_tasks"] or any(
        status != "acked" and count for status, count in final_status.items()
    ):
        issues.append(f"final_status={final_status}")
    if counts["verified"] != counts["n_tasks"] or not checks["all_verified"]:
        issues.append("not all tasks verified")
    for key in ("wrong_result", "missing_rows"):
        if counts[key]:
            issues.append(f"{key}={counts[key]}")
    for key in ("dep_order_violations", "double_accepted_ack"):
        if checks[key]:
            issues.append(f"{key}={checks[key]}")
    if counts["final_status"].get("dead", 0):
        issues.append(f"dead={counts['final_status']['dead']}")
    if result["errors"]:
        issues.append(f"errors={result['errors']}")
    for key in ("intra_edges", "inter_edges", "mixed_tasks"):
        if not coverage[key]:
            issues.append(f"dependency coverage {key}=0")
    claim_p99 = result["ops"]["claim_hit"].get("p99_ms", float("inf"))
    if claim_p99 >= cell.lease_ms:
        issues.append(f"claim_hit_p99_ms={claim_p99} exceeds lease")
    if max((row[6] for row in result["series"]), default=0) > MAX_SAMPLED_RSS_MB:
        issues.append("sampled RSS guard exceeded")
    orphaned = result["recovery"]["claims_without_ack_record"]
    if cell.fault != "crash" and orphaned:
        issues.append(f"unexplained claims_without_ack_record={orphaned}")
    if cell.fault == "crash" and "fault_log" in result and not any(
        event.get("event") == "SIGKILL shard0" for event in result["fault_log"]
    ):
        issues.append("crash cell has no SIGKILL reconciliation event")
    return issues


def fault_event_issues(cell: BaseCell, result: dict) -> list[str]:
    """Check injected fault events on the full run_cell result (post-analysis)."""
    issues: list[str] = []
    if not cell.fault:
        return issues
    events = result.get("fault_log")
    if events is None:
        return ["missing fault_log"]
    names = {event.get("event") for event in events}
    if cell.fault == "crash":
        if "SIGKILL shard0" not in names:
            issues.append("crash cell has no SIGKILL shard0 event")
        if "respawn shard0" not in names:
            issues.append("crash cell has no respawn shard0 event")
    elif cell.fault == "pause":
        if "SIGSTOP shard0" not in names:
            issues.append("pause cell has no SIGSTOP shard0 event")
        if "SIGCONT shard0" not in names:
            issues.append("pause cell has no SIGCONT shard0 event")
    return issues


def _n3_components_ms(outputs: list[dict], verified: int) -> dict[str, float]:
    from mansio_v1.profiling import COMPONENTS

    totals_ns = {name: 0 for name in COMPONENTS}
    for output in outputs:
        prof = (output.get("extra") or {}).get("n3_profile") or {}
        comps = prof.get("cpu_ns_per_component") or {}
        for name in COMPONENTS:
            totals_ns[name] += int(comps.get(name, 0))
    scale = 1.0 / (verified * 1_000_000.0)
    return {name: totals_ns[name] * scale for name in COMPONENTS}


def build_n3_cost(cell: BaseCell, result: dict, wd: Path, arm: ArmConfig | None) -> dict:
    """Build the schema-v1 n3_cost object from child profiling snapshots."""
    from mansio_v1.profiling import COMPONENTS, LIFECYCLE_PARTS

    outputs = []
    for path in sorted(wd.glob("*.out.json")):
        outputs.append(json.loads(path.read_text()))
    shards = [output for output in outputs if output.get("role") == "shard"]
    producers = [output for output in outputs if output.get("role") == "producer"]
    verified = int(result["counts"]["verified"])
    if verified <= 0:
        raise ValueError("n3_cost requires positive verified task count")
    shard_ms = _n3_components_ms(shards, verified)
    producer_ms = _n3_components_ms(producers, verified)
    parent_s = float(result.get("parent_cpu_s_total", 0.0))
    parent_ms = 1000.0 * max(0.0, parent_s) / verified
    components = {
        name: shard_ms[name] + producer_ms[name] + (parent_ms if name == "dispatch" else 0.0)
        for name in COMPONENTS
    }
    total = sum(components.values())
    shard_total = sum(shard_ms.values())
    producer_total = sum(producer_ms.values())
    producer_write = producer_ms["txn"]
    producer_arrival = producer_ms["dispatch"]
    lifecycle_ns = {name: 0 for name in LIFECYCLE_PARTS}
    for output in outputs:
        life = ((output.get("extra") or {}).get("n3_profile") or {}).get("lifecycle_cpu_ns") or {}
        for name in LIFECYCLE_PARTS:
            lifecycle_ns[name] += int(life.get(name, 0))
    scale = 1.0 / (verified * 1_000_000.0)
    lifecycle = {
        "startup_import": lifecycle_ns["startup_import"] * scale,
        "dump_serialization": lifecycle_ns["dump_serialization"] * scale,
        "parent_monitor": parent_ms,
    }
    lifecycle["cpu_ms_per_verified_task"] = sum(lifecycle.values())
    # Claims are the durable ownership authority for distinct active agents.
    active_agents = {
        claim[1]
        for output in shards
        for claim in output.get("claims", [])
        if isinstance(claim, list) and len(claim) > 1 and isinstance(claim[1], str)
    }
    registered_n = int(cell.n)
    claimed_max = int(result.get("backlog", {}).get("claimed_max", 0))
    overlap = min(1.0, max(0.0, claimed_max / max(1, registered_n)))
    flags = arm if arm is not None else ArmConfig(
        system=cell.system,
        db_workers=getattr(cell, "db_workers", 2),
        work_workers=getattr(cell, "work_workers", 2),
        max_inflight=getattr(cell, "max_inflight", None),
        n3_profile=True,
        readiness=(cell.system in {"mansio_readiness", "mansio_readiness_only"}),
        elastic=(cell.system in {"mansio_readiness", "mansio_elastic_only"}),
        local_write_admission=bool(getattr(cell, "local_write_admission", False)),
    )
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else 1
    return {
        "schema_version": 1,
        "verified_tasks": verified,
        "arm": {
            "readiness": bool(flags.readiness),
            "elastic": bool(flags.elastic),
            "local_write_admission": bool(flags.local_write_admission),
        },
        "axes": {
            "registered_n": registered_n,
            "active_n": len(active_agents),
            "overlap": overlap,
            "ready_tasks": float(result.get("backlog", {}).get("ready_mean", 0.0)),
            "arrival": cell.arrival,
            "history": int(cell.hist_per_agent),
            "cpu_cores": int(cores),
            "shards": int(cell.k),
            "db_workers": int(flags.db_workers),
            "work_workers": int(flags.work_workers),
            "max_inflight": flags.max_inflight,
            "faults": len(result.get("fault_log", [])),
        },
        "cpu_ms_per_verified_task": components,
        "total_cpu_ms_per_verified_task": total,
        "reconciliation": {
            "shard_cpu_ms_per_verified_task": shard_total,
            "producer_cpu_ms_per_verified_task": producer_total,
            "parent_monitor_cpu_ms_per_verified_task": parent_ms,
            "producer_write_arrival_cpu_ms_per_verified_task": {
                "write_txn": producer_write,
                "arrival_dispatch": producer_arrival,
            },
            "unattributed_cpu_ms_per_verified_task": 0.0,
        },
        "lifecycle": lifecycle,
        "ready_wait_p99_ms": float(result.get("ready_wait_ms", {}).get("p99", 0.0)),
    }


def _analysis_guard(func: object, arm: ArmConfig | None = None) -> object:
    @wraps(func)
    def wrapped(
        cell: BaseCell,
        workload: object,
        spec: object,
        final: object,
        wd: Path,
        *args: object,
        **kwargs: object,
    ) -> dict:
        validate_output_files(wd, cell)
        result = func(cell, workload, spec, final, wd, *args, **kwargs)
        coverage = dependency_coverage(workload)
        result["dependency_coverage"] = coverage
        log_report, log_issues = claim_log_integrity(wd, cell, final)
        result["claim_log_integrity"] = log_report
        issues = protocol_issues(result, cell, coverage) + log_issues
        n3 = bool(arm is not None and arm.n3_profile) or bool(getattr(cell, "n3_profile", False))
        if n3 and result.get("status", "ok") == "ok":
            try:
                cost = build_n3_cost(cell, result, wd, arm_for_cell(cell))
                result["n3_cost"] = cost
                measured = float(result["resources"]["cpu_per_verified_task_ms"])
                recon = cost["reconciliation"]
                attributed = (
                    recon["shard_cpu_ms_per_verified_task"]
                    + recon["producer_cpu_ms_per_verified_task"]
                )
                if abs(attributed - measured) > 0.001:
                    issues.append(
                        f"n3 reconciliation: shard+producer {attributed:.6f} vs {measured:.6f} ms/task"
                    )
            except Exception as exc:  # noqa: BLE001 - fail closed evidence
                issues.append(f"n3_cost: {exc!r}")
        result["protocol_clean"] = not issues
        result["protocol_issues"] = issues
        return result

    return wrapped


def _finite_json(value: object) -> object:
    """Replace non-finite diagnostic floats with null for strict JSON readers."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite_json(item) for item in value]
    return value


def publish_json_no_clobber(path: Path, value: dict) -> None:
    """Atomically link a complete temporary JSON file without replacing data."""
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{time.time_ns()}")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(value, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)  # atomic create; FileExistsError never overwrites
        temporary.unlink()
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    cell = sub.add_parser("cell")
    cell.add_argument("--system", required=True)
    cell.add_argument("--n", type=int, required=True)
    cell.add_argument("--seed", type=int, default=base_runner.SEEDS[0])
    cell.add_argument("--hist-per-agent", type=int, default=0)
    cell.add_argument("--arrival", default="uniform")
    cell.add_argument("--shards", type=int, default=8)
    cell.add_argument("--fault", default="")
    cell.add_argument("--work-mean", type=float, default=2.0)
    cell.add_argument("--window", type=float, default=20.0)
    cell.add_argument("--cap", type=float, default=150.0)
    cell.add_argument("--lease-ms", type=int, default=8000)
    cell.add_argument("--poll-s", type=float, default=0.02)
    cell.add_argument("--out", required=True)
    cell.add_argument("--max-inflight", type=int, default=128)
    cell.add_argument("--db-workers", type=int, default=2)
    cell.add_argument("--work-workers", type=int, default=2)
    cell.add_argument("--n3-profile", action="store_true")
    cell.add_argument(
        "--readiness-max-interval",
        "--readiness-max-interval-s",
        dest="readiness_max_interval_s",
        type=float,
        default=None,
    )
    matrix = sub.add_parser("matrix")
    matrix.add_argument("--manifest", required=True)
    matrix.add_argument("--out", required=True)
    return parser


def _cell_from_args(args: argparse.Namespace) -> BaseCell:
    common = {
        "system": args.system,
        "n": args.n,
        "seed": args.seed,
        "hist_per_agent": args.hist_per_agent,
        "arrival": args.arrival,
        "shards": args.shards,
        "fault": args.fault,
        "work_mean_s": args.work_mean,
        "window_s": args.window,
        "lease_ms": args.lease_ms,
        "cap_s": args.cap,
        "poll_s": args.poll_s,
    }
    if not is_candidate(args.system) and not args.n3_profile and args.system not in {
        "mansio_elastic_only", "mansio_readiness_only"
    }:
        return BaseCell(**common)
    return CoreCell(
        **common,
        db_workers=args.db_workers,
        work_workers=args.work_workers,
        readiness_max_interval_s=args.readiness_max_interval_s,
        max_inflight=args.max_inflight,
        n3_profile=bool(args.n3_profile or args.system in N3_SYSTEMS),
    )


_EXECUTION_MODES = frozenset({"stop_on_first_nonclean", "paired_blocks"})
_PAIR_SHARED_FIELDS = (
    "n",
    "seed",
    "hist_per_agent",
    "arrival",
    "shards",
    "fault",
    "work_mean_s",
    "window_s",
    "lease_ms",
    "cap_s",
    "poll_s",
    "jobs_per_agent",
    "n3_profile",
    "local_write_admission",
)
_IMMEDIATE_ISSUE_PREFIXES = (
    "sampled RSS guard exceeded",
    "unexplained claims_without_ack_record",
    "malformed claim log",
    "unreconciled claim",
    "duplicate durable",
    "duplicate output",
    "missing output for claim log",
    "crash orphan missing from final DB",
    "crash orphan final status",
    "crash cell has no",
    "pause cell has no",
    "missing fault_log",
    "missing protocol verdict",
    "n3_cost:",
    "n3 reconciliation:",
)


def _validate_paired_cells(cells: list[BaseCell]) -> None:
    """Validate adjacent distinct-arm pairs before creating any output."""
    if len(cells) % 2:
        raise ValueError("paired_blocks requires an even number of cells")
    for index in range(0, len(cells), 2):
        first, second = cells[index : index + 2]
        if first.system == second.system:
            raise ValueError(f"paired cells {index + 1}/{index + 2} must have distinct arms")
        for field in _PAIR_SHARED_FIELDS:
            if getattr(first, field) != getattr(second, field):
                raise ValueError(
                    f"paired cells {index + 1}/{index + 2} mismatch field {field}"
                )


def _load_manifest_document(path: Path) -> tuple[str, list[BaseCell], str]:
    value = json.loads(path.read_text())
    if value.get("production_head") != PRODUCTION_HEAD:
        raise ValueError("manifest production_head mismatch")
    if value.get("production_tree") != PRODUCTION_TREE:
        raise ValueError("manifest production_tree mismatch")
    if value.get("baseline_harness_tree") != BASELINE_HARNESS_TREE:
        raise ValueError("manifest baseline_harness_tree mismatch")
    window = value.get("window_go")
    if not isinstance(window, str) or not window:
        raise ValueError("manifest window_go is required")
    execution_mode = value.get("execution_mode", "stop_on_first_nonclean")
    if execution_mode not in _EXECUTION_MODES:
        raise ValueError(f"unsupported manifest execution_mode: {execution_mode!r}")
    manifest_n3 = bool(value.get("n3_profile", False))
    cells: list[BaseCell] = []
    core_names = set(CoreCell.__dataclass_fields__)
    for raw in value["cells"]:
        unknown = set(raw) - core_names
        if unknown:
            raise ValueError(f"unknown cell fields: {sorted(unknown)}")
        system = raw.get("system")
        if system not in N3_SYSTEMS and system != "mansio" and not is_candidate(system):
            raise ValueError(f"unsupported protocol arm: {system}")
        raw = dict(raw)
        if manifest_n3 and "n3_profile" not in raw:
            raw["n3_profile"] = True
        is_n3 = bool(raw.get("n3_profile", False)) or system in {
            "mansio_elastic_only", "mansio_readiness_only"
        }
        if system in N3_SYSTEMS and is_n3:
            if system == "mansio_readiness" and not is_n3:
                pass
            common = {key: raw[key] for key in core_names if key in raw}
            if "max_inflight" in common and common["max_inflight"] is None:
                common["max_inflight"] = None
            cells.append(CoreCell(**common))
        elif is_candidate(system):
            common = {key: raw[key] for key in core_names if key in raw}
            cells.append(CoreCell(**common))
        else:
            common = {key: raw[key] for key in core_names if key in raw}
            cells.append(BaseCell(**common))
    if not cells:
        raise ValueError("manifest has no cells")
    ids = [cell.id for cell in cells]
    if len(ids) != len(set(ids)):
        raise ValueError("manifest cell ids are not unique")
    if execution_mode == "paired_blocks":
        _validate_paired_cells(cells)
    return window, cells, execution_mode


def _load_manifest(path: Path) -> tuple[str, list[BaseCell]]:
    """Compatibility wrapper retaining the original two-value return shape."""
    window, cells, _ = _load_manifest_document(path)
    return window, cells


def _assert_paired_lwa_cell(cell: BaseCell) -> None:
    """Require effective LWA=true for one arm before any paired execution."""
    configured = getattr(cell, "local_write_admission", None)
    if configured is not True:
        raise RuntimeError(
            f"paired_blocks LWA guard: {cell.id} cell.local_write_admission "
            f"must be True, got {configured!r}"
        )
    try:
        arm = arm_for_cell(cell)
    except Exception as exc:  # noqa: BLE001 - normalize guard failure
        raise RuntimeError(f"paired_blocks LWA guard: {cell.id} arm resolution failed: {exc}") from exc
    if (isinstance(cell, CoreCell) or is_candidate(cell.system)) and arm is None:
        raise RuntimeError(f"paired_blocks LWA guard: {cell.id} has no resolved candidate arm")
    resolved = getattr(arm, "local_write_admission", None) if arm is not None else None
    if arm is not None and resolved is not True:
        raise RuntimeError(
            f"paired_blocks LWA guard: {cell.id} resolved arm.local_write_admission "
            f"must be True, got {resolved!r}"
        )


def _validate_paired_lwa_environment(cells: list[BaseCell]) -> None:
    """Fail before guards/output unless both effective environment and arms enable LWA."""
    effective = os.environ.get("MANSIO_V1_LOCAL_WRITE_ADMISSION")
    if effective != "1":
        raise RuntimeError(
            "paired_blocks LWA guard: MANSIO_V1_LOCAL_WRITE_ADMISSION must be exactly '1' "
            f"for both arms, got {effective!r}"
        )
    for cell in cells:
        _assert_paired_lwa_cell(cell)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys while retaining legacy diagnostic numeric values."""
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _published_lwa_guard(cell: BaseCell, out: Path) -> dict[str, object]:
    """Verify published cell identity/LWA and write a separate no-clobber guard record.

    The raw cell JSON is read but never modified. Legacy NaN diagnostics elsewhere in
    cell results remain parseable; the LWA value itself must be the JSON boolean true.
    """
    path = out / f"{cell.id}.json"
    try:
        raw = path.read_bytes()
        value = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"paired_blocks LWA guard: unreadable/malformed {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"paired_blocks LWA guard: {path.name} is not a JSON object")
    if value.get("cell_id") != cell.id:
        raise RuntimeError(
            f"paired_blocks LWA guard: {path.name} cell_id {value.get('cell_id')!r} != {cell.id!r}"
        )
    published_cell = value.get("cell")
    if not isinstance(published_cell, dict) or "local_write_admission" not in published_cell:
        raise RuntimeError(f"paired_blocks LWA guard: {path.name} missing cell.local_write_admission")
    asserted = published_cell["local_write_admission"]
    if asserted is not True:
        raise RuntimeError(
            f"paired_blocks LWA guard: {path.name} cell.local_write_admission "
            f"must be JSON true, got {asserted!r}"
        )
    guard = {
        "check_identity": "paired_blocks.post_cell_lwa_v1",
        "cell_id": cell.id,
        "asserted_local_write_admission": asserted,
        "published_cell_json": path.name,
        "published_sha256": hashlib.sha256(raw).hexdigest(),
    }
    publish_json_no_clobber(out / f"{cell.id}.lwa_guard.json", guard)
    return guard


def _assert_paired_lwa_guards(cells: list[BaseCell], guards: list[dict[str, object]]) -> None:
    """Require two matching, strictly true post-cell LWA records before advancing."""
    if len(cells) != 2 or len(guards) != 2:
        raise RuntimeError("paired_blocks LWA guard: both pair arms require post-cell records")
    values = []
    for cell, guard in zip(cells, guards):
        if guard.get("check_identity") != "paired_blocks.post_cell_lwa_v1":
            raise RuntimeError(f"paired_blocks LWA guard: wrong check identity for {cell.id}")
        if guard.get("cell_id") != cell.id:
            raise RuntimeError(f"paired_blocks LWA guard: cell identity mismatch for {cell.id}")
        value = guard.get("asserted_local_write_admission")
        if value is not True:
            raise RuntimeError(f"paired_blocks LWA guard: {cell.id} did not assert JSON true")
        values.append(value)
    if values[0] != values[1]:
        raise RuntimeError("paired_blocks LWA guard: paired arms have mismatched LWA values")


def _execute_cell(
    cell: BaseCell, out: Path, window: str, *, guard: dict[str, str] | None = None
) -> dict:
    """Execute one guarded cell into a fresh per-run work/output root."""
    if guard is None:
        guard = verify_formal_cell(cell, window_tag=window)
    dest = out / f"{cell.id}.json"
    if dest.exists():
        raise FileExistsError(f"refusing to overwrite completed cell: {dest}")
    base_runner.WORKROOT = out / "work"
    base_runner.WORKROOT.mkdir(parents=True, exist_ok=True)
    print(f"run {cell.id} window={window}", flush=True)
    try:
        result = run_cell(cell, keep=True)
    except Exception as exc:  # noqa: BLE001 - preserve failure and stop escalation
        result = {
            "cell_id": cell.id,
            "cell": asdict(cell),
            "status": "harness_error",
            "error": repr(exc),
            "protocol_clean": False,
            "protocol_issues": [f"harness_error: {exc!r}"],
        }
    if result.get("status") == "ok":
        extra = fault_event_issues(cell, result)
        if extra:
            result["protocol_issues"] = list(result.get("protocol_issues", [])) + extra
            result["protocol_clean"] = False
    result["formal_guard"] = guard
    result["window_go"] = window
    if bool(getattr(cell, "n3_profile", False)) or cell.system in {
        "mansio_elastic_only", "mansio_readiness_only"
    }:
        result = _finite_json(result)
    publish_json_no_clobber(dest, result)
    issues = result.get("protocol_issues", ["missing protocol verdict"])
    print(
        f"  -> status={result.get('status')} clean={result.get('protocol_clean')} "
        f"verified={result.get('counts', {}).get('verified')} issues={issues}",
        flush=True,
    )
    return result


def _paired_immediate_stop(result: dict) -> bool:
    """Return whether a paired run must stop without attempting its partner."""
    if result.get("status") != "ok":
        return True
    if result.get("aborted") or result.get("end_reason") == "aborted":
        return True
    if result.get("forced_kill"):
        return True
    issues = result.get("protocol_issues", [])
    return any(
        isinstance(issue, str) and issue.startswith(_IMMEDIATE_ISSUE_PREFIXES)
        for issue in issues
    )


def _run_sequential_cells(
    cells: list[BaseCell], out: Path, window: str, guards: dict[str, dict[str, str]]
) -> int:
    """Retain the original stop-on-first-non-clean behavior exactly."""
    failures = 0
    for cell in cells:
        try:
            result = _execute_cell(cell, out, window, guard=guards[cell.id])
        except Exception as exc:  # noqa: BLE001 - guard/no-clobber failures stop too
            failures += 1
            print(f"GUARD FAILURE {cell.id}: {exc!r}", flush=True)
            break
        if not result.get("protocol_clean", False):
            failures += 1
            break
    return 1 if failures else 0


def _run_paired_cells(
    cells: list[BaseCell], out: Path, window: str, guards: dict[str, dict[str, str]]
) -> int:
    """Run pairs with fail-closed effective and published LWA assertions."""
    for index in range(0, len(cells), 2):
        pair = cells[index : index + 2]
        pair_failed = False
        lwa_guards: list[dict[str, object]] = []
        for cell in pair:
            try:
                _assert_paired_lwa_cell(cell)
                result = _execute_cell(cell, out, window, guard=guards[cell.id])
                lwa_guard = _published_lwa_guard(cell, out)
                # Metadata is attached only after publication; the raw JSON bytes stay unchanged.
                result["lwa_guard"] = lwa_guard
                lwa_guards.append(lwa_guard)
                immediate = _paired_immediate_stop(result)
            except Exception as exc:  # noqa: BLE001 - every guard failure skips partner
                print(f"GUARD FAILURE {cell.id}: {exc!r}", flush=True)
                return 1
            if immediate:
                print(f"IMMEDIATE STOP {cell.id}; partner will not run", flush=True)
                return 1
            if not result.get("protocol_clean", False):
                pair_failed = True
        try:
            _assert_paired_lwa_guards(pair, lwa_guards)
        except RuntimeError as exc:
            print(f"GUARD FAILURE pair {index // 2 + 1}: {exc}", flush=True)
            return 1
        if pair_failed:
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    execution_mode = "stop_on_first_nonclean"
    if args.cmd == "cell":
        cell = _cell_from_args(args)
        window = f"core-readiness-{cell.id}"
        cells = [cell]
    else:
        window, cells, execution_mode = _load_manifest_document(Path(args.manifest))
    if execution_mode == "paired_blocks":
        try:
            _validate_paired_lwa_environment(cells)
        except Exception as exc:  # noqa: BLE001 - fail closed before output
            print(f"LWA GUARD FAILURE: {exc}", flush=True)
            return 1
    # Validate every cell before creating output/work directories or children.
    guards = {cell.id: verify_formal_cell(cell, window_tag=window) for cell in cells}
    out = Path(args.out)
    # A fresh output root prevents accidental completed-cell reuse/clobbering.
    out.mkdir(parents=True, exist_ok=False)
    if execution_mode == "paired_blocks":
        return _run_paired_cells(cells, out, window, guards)
    return _run_sequential_cells(cells, out, window, guards)



__all__ = [
    "ArmConfig",
    "BaseCell",
    "CoreCell",
    "arm_for_cell",
    "build_n3_cost",
    "make_system",
    "provenance",
    "resolve_arm",
    "run_cell",
    "shard_module",
    "spawn",
]


if __name__ == "__main__":
    raise SystemExit(main())
