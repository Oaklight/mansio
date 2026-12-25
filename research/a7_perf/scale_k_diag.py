"""Frozen A7 N=4096 shard-count diagnostic; formal runs only on lambda10.

Set SCALE_K_DIAG_PRODUCER=1 only in the producer child. The wrapper preserves
successful enqueue evidence when the runner terminates an unfinished producer.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import resource
import signal
import sqlite3
import subprocess as subprocess_module
import tempfile
import time
from collections import Counter
from pathlib import Path

from research.v1_scale import runner
from research.v1_scale.hostguard import require_lambda10
from research.v1_scale.workload import Workload, build

BASE_HEAD = "b8c18bde551d84186f1b69e6cf08028db9bd40de"
SEED = 20270140
SHARD_ORDER = (2, 4, 1)
DEFAULT_RUN_PARENT = Path("/var/tmp/pding/a7/runs")
DEFAULT_REFERENCE_TREE = Path("/var/tmp/pding/a7/trees/main-b8c18bd")
MANIFEST_NAME = "REMOTE_SHA256_MANIFEST_k_diagnostic.txt"
DIAGNOSTIC_PATHS = frozenset(
    {
        "research/a7_perf/SCALE_K_DIAGNOSTIC_PROTOCOL.md",
        "research/a7_perf/scale_k_diag.py",
        "research/a7_perf/tests/test_scale_k_diag.py",
    }
)


class EvidenceError(RuntimeError):
    pass


class DiagnosticInterrupted(RuntimeError):
    pass


def install_producer_wrapper() -> None:
    original_spawn = runner.spawn

    def spawn(cfg, wd, name):
        if cfg.get("role") != "producer":
            return original_spawn(cfg, wd, name)
        import subprocess
        import sys
        config_path = wd / f"{name}.cfg.json"
        config_path.write_text(json.dumps(dict(cfg, out=str(wd / f"{name}.out.json"))))
        log = (wd / f"{name}.log").open("w")
        env = dict(
            os.environ,
            PYTHONPATH=f"{runner.REPO / 'src'}:{runner.REPO}",
            PYTHONDONTWRITEBYTECODE="1",
            SCALE_K_DIAG_PRODUCER="1",
        )
        return subprocess.Popen(
            [sys.executable, "-c",
             "import sys; from research.a7_perf.scale_k_diag import producer_main; producer_main(sys.argv[1])",
             str(config_path)],
            cwd=runner.REPO,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

    runner.spawn = spawn


def producer_main(cfg_path: str) -> None:
    if os.environ.get("SCALE_K_DIAG_PRODUCER") != "1":
        raise EvidenceError("producer wrapper requires SCALE_K_DIAG_PRODUCER=1")

    from research.v1_scale import shard

    cfg = json.loads(Path(cfg_path).read_text())
    params = shard.Params(**cfg["params"])
    workload = build(params)
    system = shard.make_system(cfg["system"], Path(cfg["db"]), cfg["lease_ms"])
    stats = shard.Stats()
    attempted: list[str] = []
    succeeded: dict[str, float] = {}
    cfg["_extra"] = {
        "lag_max_s": 0.0,
        "enq_return": succeeded,
        "enq_attempted": attempted,
        "enq_succeeded": [],
        "complete": False,
        "terminated": False,
    }
    terminated = False

    def on_term(_signum, _frame) -> None:
        nonlocal terminated
        terminated = True

    previous_term = signal.signal(signal.SIGTERM, on_term)
    previous_int = signal.signal(signal.SIGINT, on_term)

    def dump() -> None:
        cfg["_extra"]["enq_return"] = dict(succeeded)
        cfg["_extra"]["enq_attempted"] = list(attempted)
        cfg["_extra"]["enq_succeeded"] = list(succeeded)
        cfg["_extra"]["terminated"] = terminated
        shard.dump(cfg, stats)

    try:
        handle = system.handle()
        pending = sorted(
            (task for task in workload.tasks if task.arrival_s > 0.0),
            key=lambda task: task.arrival_s,
        )
        start = cfg["t0"]
        lag_max = 0.0
        for task in pending:
            if terminated:
                break
            while not terminated:
                remaining = start + task.arrival_s - time.time()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.05))
            if terminated:
                break
            lag_max = max(lag_max, time.time() - (start + task.arrival_s))
            cfg["_extra"]["lag_max_s"] = lag_max
            attempted.append(task.id)
            before = time.perf_counter()
            try:
                handle.add(task)
            except Exception as exc:  # noqa: BLE001
                stats.err("enqueue:" + type(exc).__name__)
                continue
            stats.h["enqueue"].add(time.perf_counter() - before)
            succeeded[task.id] = time.time()
        cfg["_extra"]["complete"] = (
            not terminated and len(succeeded) == len(pending) and not stats.errors
        )
    finally:
        try:
            dump()
        finally:
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)



def atomic_json(path: Path, value: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_snapshot(root: Path) -> dict[str, str]:
    if root.is_symlink() or not root.is_dir():
        raise EvidenceError(f"invalid tree root: {root}")
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        if path.is_symlink():
            raise EvidenceError(f"symlink in archived tree: {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = sha256_file(path)
    return files


def snapshot_digest(files: dict[str, str]) -> str:
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def read_tree_head(root: Path) -> str:
    head = (root / "TREE_HEAD").read_text().strip()
    if len(head) != 40 or any(c not in "0123456789abcdef" for c in head):
        raise EvidenceError(f"invalid TREE_HEAD in {root}")
    return head


def verify_provenance(diagnostic_root: Path, reference_root: Path, diagnostic_head: str) -> dict:
    if read_tree_head(reference_root) != BASE_HEAD:
        raise EvidenceError("reference tree is not the frozen base")
    if read_tree_head(diagnostic_root) != diagnostic_head:
        raise EvidenceError("diagnostic TREE_HEAD does not match the requested head")
    diagnostic = tree_snapshot(diagnostic_root)
    reference = tree_snapshot(reference_root)
    excluded = DIAGNOSTIC_PATHS | {"TREE_HEAD"}
    diagnostic_comparable = {k: v for k, v in diagnostic.items() if k not in excluded}
    reference_comparable = {k: v for k, v in reference.items() if k not in excluded}
    if diagnostic_comparable != reference_comparable:
        changed = sorted(
            k
            for k in set(diagnostic_comparable) | set(reference_comparable)
            if diagnostic_comparable.get(k) != reference_comparable.get(k)
        )
        raise EvidenceError(f"tree differs from frozen base outside diagnostic files: {changed[:20]}")
    return {
        "base_head": BASE_HEAD,
        "diagnostic_head": diagnostic_head,
        "diagnostic_tree_sha256": snapshot_digest(
            {k: v for k, v in diagnostic.items() if k != "TREE_HEAD"}
        ),
        "reference_tree_sha256": snapshot_digest(
            {k: v for k, v in reference.items() if k != "TREE_HEAD"}
        ),
        "src_sha256": snapshot_digest({k: v for k, v in diagnostic.items() if k.startswith("src/")}),
        "harness_sha256": snapshot_digest(
            {k: v for k, v in diagnostic.items() if k.startswith("research/v1_scale/")}
        ),
    }


def diagnostic_cells() -> list[runner.Cell]:
    return [
        runner.Cell(
            system="mansio",
            n=4096,
            seed=SEED,
            hist_per_agent=0,
            arrival="uniform",
            shards=k,
            fault="",
            cap_s=400.0,
            lease_ms=8000,
            poll_s=0.16,
        )
        for k in SHARD_ORDER
    ]


def verify_execution_context() -> dict:
    require_lambda10("scale_k_diag.py")
    if os.environ.get("MANSIO_V1_LOCAL_WRITE_ADMISSION") != "1":
        raise EvidenceError("MANSIO_V1_LOCAL_WRITE_ADMISSION=1 is required")
    affinity = set(os.sched_getaffinity(0))
    if affinity != set(range(12)):
        raise EvidenceError(f"formal cells require cores 0-11, got {sorted(affinity)}")
    nice = os.nice(0)
    if nice != 10:
        raise EvidenceError(f"formal cells require nice 10, got {nice}")
    soft_fd, hard_fd = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft_fd < 8192:
        raise EvidenceError(f"soft fd limit {soft_fd} is below 8192; hard limit is {hard_fd}")
    return {"affinity": sorted(affinity), "nice": nice, "soft_fd": soft_fd, "hard_fd": hard_fd}


def prepare_run_root(root: Path, allowed_parent: Path = DEFAULT_RUN_PARENT) -> tuple[Path, Path]:
    if root.parent != allowed_parent or os.path.lexists(root):
        raise EvidenceError(f"run root must be a fresh direct child of {allowed_parent}: {root}")
    allowed_parent.mkdir(parents=True, exist_ok=True)
    if allowed_parent.is_symlink() or not allowed_parent.is_dir():
        raise EvidenceError(f"invalid run parent: {allowed_parent}")
    root.mkdir(mode=0o700)
    cells = root / "cells"
    work = root / "work"
    analysis = root / "analysis"
    cells.mkdir(mode=0o700)
    work.mkdir(mode=0o700)
    analysis.mkdir(mode=0o700)
    return cells, work


def load_events(path: Path, expected_sha256: str) -> dict:
    if sha256_file(path) != expected_sha256:
        raise EvidenceError(f"event hash mismatch: {path}")
    try:
        with gzip.open(path, "rt") as handle:
            value = json.load(handle)
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"invalid event archive {path}: {exc}") from exc
    if not isinstance(value, dict) or not isinstance(value.get("claims"), list):
        raise EvidenceError(f"invalid event payload: {path}")
    return value


def read_claim_log(path: Path) -> list[list]:
    claims = []
    try:
        lines = path.read_text().splitlines()
        for line in lines:
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, list) or len(record) < 5:
                raise ValueError("short claim record")
            claims.append(record)
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"invalid durable claim log {path}: {exc}") from exc
    return claims


def classify_tasks(
    workload: Workload,
    rows: dict[str, dict],
    claim_ids: set[str],
    enqueued_ids: set[str],
) -> dict:
    task_ids = {task.id for task in workload.tasks}
    spec = workload.spec()
    if not enqueued_ids <= task_ids or not claim_ids <= task_ids:
        raise EvidenceError("claim or enqueue evidence contains unknown task IDs")
    if set(rows) != enqueued_ids:
        raise EvidenceError(
            f"DB/enqueue mismatch: db={len(rows)} enqueued={len(enqueued_ids)} "
            f"db_only={sorted(set(rows) - enqueued_ids)[:5]} "
            f"enqueued_only={sorted(enqueued_ids - set(rows))[:5]}"
        )
    for task_id, row in rows.items():
        claimed = task_id in claim_ids
        if row["attempt"] == 0 and claimed:
            raise EvidenceError(f"claim log exists for attempt-zero row {task_id}")
        if row["attempt"] > 0 and not claimed:
            raise EvidenceError(f"final attempt has no durable claim evidence for {task_id}")
    children: dict[str, list[str]] = {task_id: [] for task_id in task_ids}
    for task in workload.tasks:
        for dependency in task.deps:
            children[dependency].append(task.id)
    dead = {task_id for task_id, row in rows.items() if row["status"] == "dead"}
    dead_closure = set(dead)
    stack = list(dead)
    while stack:
        for child in children[stack.pop()]:
            if child not in dead_closure:
                dead_closure.add(child)
                stack.append(child)

    details = []
    counts = Counter()
    for task in workload.tasks:
        task_id = task.id
        row = rows.get(task_id)
        if row is None:
            category = "not_enqueued"
        elif row["status"] == "acked":
            continue
        elif task_id in dead_closure and task_id not in dead:
            category = "dead_descendant"
        elif task_id in claim_ids:
            category = "claimed_unresolved"
        elif all(rows.get(dependency, {}).get("status") == "acked" for dependency in task.deps):
            category = "ready_unexplained"
        else:
            category = "blocked_unresolved"
        direct_blockers = [
            dependency
            for dependency in task.deps
            if rows.get(dependency, {}).get("status") != "acked"
        ]
        roots: set[str] = set()
        seen: set[str] = set()
        stack = [task_id]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            if rows.get(current, {}).get("status") == "dead":
                roots.add(current)
            stack.extend(spec[current].deps)
        detail = {
            "task_id": task_id,
            "category": category,
            "db_row": row is not None,
            "status": row["status"] if row else None,
            "attempt": row["attempt"] if row else None,
            "direct_blockers": direct_blockers,
            "dead_roots": sorted(roots),
        }
        counts[category] += 1
        details.append(detail)
    categories = (
        "not_enqueued",
        "dead_descendant",
        "claimed_unresolved",
        "ready_unexplained",
        "blocked_unresolved",
    )
    acknowledged = sum(row["status"] == "acked" for row in rows.values())
    if acknowledged + len(details) != len(workload.tasks):
        raise EvidenceError("dependency partition does not cover the workload")
    return {
        "counts": {category: counts[category] for category in categories},
        "acknowledged": acknowledged,
        "tasks": details,
    }


def read_final_rows(db: Path, run_root: Path) -> tuple[dict[str, dict], str]:
    for suffix in ("", "-wal", "-shm"):
        source = Path(str(db) + suffix)
        if source.exists() and not source.is_file():
            raise EvidenceError(f"invalid DB artifact: {source}")
    with tempfile.TemporaryDirectory(prefix=".analyze-", dir=run_root) as temporary:
        copied = Path(temporary) / "q.db"
        source = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        destination = sqlite3.connect(copied)
        try:
            source.execute("PRAGMA query_only=1")
            source.backup(destination)
            integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
            destination.execute("PRAGMA query_only=1")
            maximum = destination.execute(
                "SELECT COALESCE(MAX(rowid),0) FROM mailbox_messages WHERE id LIKE 'h%'"
            ).fetchone()[0]
            if maximum:
                raise EvidenceError("unexpected history rows in no-history diagnostic")
            records = destination.execute(
                "SELECT id,status,attempt,fence,acked_at_ms,result FROM mailbox_messages"
            ).fetchall()
        finally:
            destination.close()
            source.close()
    if integrity != "ok":
        raise EvidenceError(f"SQLite integrity_check failed: {integrity}")
    rows = {
        record[0]: {
            "status": record[1],
            "attempt": record[2],
            "fence": record[3],
            "acked_at_ms": record[4],
            "result": record[5],
        }
        for record in records
    }
    if len(rows) != len(records):
        raise EvidenceError("duplicate task IDs in final DB")
    return rows, integrity


def analyze_cell(cell: runner.Cell, result: dict, work_root: Path, run_root: Path) -> dict:
    if cell.hist_per_agent != 0 or cell.fault:
        raise EvidenceError("this analyzer is frozen to the no-history, no-fault diagnostic")
    workdir = work_root / cell.id
    names = [f"shard{i}" for i in range(cell.k)] + ["producer"]
    outputs = {}
    for name in names:
        for suffix in (".cfg.json", ".log", ".out.json"):
            path = workdir / f"{name}{suffix}"
            if not path.is_file():
                raise EvidenceError(f"missing cell artifact: {path}")
        if name.startswith("shard") and not (workdir / f"{name}.claims.jsonl").is_file():
            raise EvidenceError(f"missing durable claim log for {name}")
        try:
            outputs[name] = json.loads((workdir / f"{name}.out.json").read_text())
        except (OSError, ValueError) as exc:
            raise EvidenceError(f"invalid output for {name}: {exc}") from exc
        if outputs[name].get("role") != ("producer" if name == "producer" else "shard"):
            raise EvidenceError(f"wrong output role for {name}")

    events_path = workdir / "events.json.gz"
    if not events_path.is_file() or not (workdir / "q.db").is_file():
        raise EvidenceError(f"missing events or DB in {workdir}")
    events = load_events(events_path, result["events_sha256"])
    event_claims = events["claims"]
    event_ids = {record[0] for record in event_claims if isinstance(record, list) and record}
    if any(not isinstance(record, list) or len(record) < 8 for record in event_claims):
        raise EvidenceError("malformed event claim record")
    durable_claims = [
        record
        for i in range(cell.k)
        for record in read_claim_log(workdir / f"shard{i}.claims.jsonl")
    ]
    durable_counter = Counter(tuple(record[:4]) for record in durable_claims)
    event_counter = Counter(tuple(record[:4]) for record in event_claims)
    event_without_durable = event_counter - durable_counter
    durable_without_event = durable_counter - event_counter
    if event_without_durable:
        raise EvidenceError("event claims are absent from durable claim logs")

    workload = build(cell.params())
    task_ids = {task.id for task in workload.tasks}
    if not event_ids <= task_ids:
        raise EvidenceError("event claims contain unknown task IDs")
    producer_extra = outputs["producer"].get("extra", {})
    enq_return = producer_extra.get("enq_return")
    enq_attempted = producer_extra.get("enq_attempted")
    enq_succeeded = producer_extra.get("enq_succeeded")
    if not isinstance(enq_return, dict) or not isinstance(enq_attempted, list) or not isinstance(enq_succeeded, list):
        raise EvidenceError("producer enqueue evidence is missing")
    if set(enq_succeeded) != set(enq_return) or not set(enq_succeeded) <= set(enq_attempted):
        raise EvidenceError("inconsistent producer enqueue evidence")
    enqueued_ids = {task.id for task in workload.tasks if task.arrival_s == 0.0} | set(enq_return)
    rows, integrity = read_final_rows(workdir / "q.db", run_root)
    claim_ids = {record[0] for record in durable_claims}
    max_logged_attempt: dict[str, int] = {}
    for record in durable_claims:
        max_logged_attempt[record[0]] = max(max_logged_attempt.get(record[0], 0), record[2])
    for task_id, attempt in max_logged_attempt.items():
        if task_id not in rows or rows[task_id]["attempt"] < attempt:
            raise EvidenceError(f"durable claim exceeds final DB attempt for {task_id}")
    for record in event_claims:
        if record[7] == "ok" and rows.get(record[0], {}).get("status") != "acked":
            raise EvidenceError(f"accepted ACK is not reflected in final DB for {record[0]}")

    partition = classify_tasks(workload, rows, claim_ids, enqueued_ids)
    spec = workload.spec()
    status_counts = Counter(row["status"] for row in rows.values())
    acked = {
        task_id: row["acked_at_ms"]
        for task_id, row in rows.items()
        if row["status"] == "acked" and row["result"] == workload.expected[task_id]
    }
    wrong = sum(
        row["status"] == "acked" and row["result"] != workload.expected[task_id]
        for task_id, row in rows.items()
    )
    per_task = Counter(record[0] for record in event_claims)
    double_ack = sum(
        sum(record[7] == "ok" for record in event_claims if record[0] == task_id) > 1
        for task_id in per_task
    )
    dep_violations = 0
    for record in event_claims:
        for dependency in spec[record[0]].deps:
            if dependency in acked and record[4] * 1000 < acked[dependency]:
                dep_violations += 1
    stale = sum(record[7] == "stale" for record in event_claims)
    recomputed_counts = {
        "n_tasks": len(workload.tasks),
        "final_status": dict(status_counts),
        "verified": len(acked),
        "wrong_result": wrong,
        "missing_rows": len(task_ids - set(rows)),
        "claim_events": len(event_claims),
        "multi_claim_tasks": sum(count > 1 for count in per_task.values()),
    }
    for key, expected in recomputed_counts.items():
        if result["counts"].get(key) != expected:
            raise EvidenceError(f"result/DB mismatch for counts.{key}")
    recomputed_checks = {
        "dep_order_violations": dep_violations,
        "double_accepted_ack": double_ack,
        "stale_acks_rejected": stale,
    }
    for key, expected in recomputed_checks.items():
        if result["checks"].get(key) != expected:
            raise EvidenceError(f"result/event mismatch for checks.{key}")

    correctness_failure = bool(wrong or recomputed_counts["missing_rows"] or dep_violations or double_ack)
    errors = sum(result.get("errors", {}).values())
    clean = bool(
        result.get("end_reason") == "drained"
        and len(acked) == len(workload.tasks)
        and result["ready_wait_ms"]["p95"] <= 4000
        and not correctness_failure
        and errors == 0
    )
    return {
        "cell_id": cell.id,
        "db_integrity": integrity,
        "artifact_outputs": len(outputs),
        "event_claims": len(event_claims),
        "durable_claims": len(durable_claims),
        "durable_claims_without_event_record": sum(durable_without_event.values()),
        "event_claims_without_durable_record": sum(event_without_durable.values()),
        "recomputed_counts": recomputed_counts,
        "recomputed_checks": recomputed_checks,
        "dependency_partition": partition,
        "correctness_failure": correctness_failure,
        "clean_sustained": clean,
    }


def cell_summary(cell: runner.Cell, result: dict, analysis: dict) -> dict:
    return {
        "cell_id": cell.id,
        "shards": cell.k,
        "end_reason": result.get("end_reason"),
        "verified": analysis["recomputed_counts"]["verified"],
        "n_tasks": analysis["recomputed_counts"]["n_tasks"],
        "clean_sustained": analysis["clean_sustained"],
        "correctness_failure": analysis["correctness_failure"],
        "claim_hit_p99_ms": result["ops"]["claim_hit"].get("p99_ms"),
        "ready_wait_p95_ms": result["ready_wait_ms"]["p95"],
        "cpu_ms_per_task": result["resources"]["cpu_per_verified_task_ms"],
        "errors": result.get("errors", {}),
        "dead": analysis["recomputed_counts"]["final_status"].get("dead", 0),
        "reclaims": result["recovery"]["reclaims"],
        "stale_acks_rejected": analysis["recomputed_checks"]["stale_acks_rejected"],
        "polls": result["concurrency"]["polls_total"],
        "lock": result["lock"],
        "dependency_partition": analysis["dependency_partition"]["counts"],
    }


def decision_for(records: list[dict]) -> dict:
    if len(records) != 3 or len({record["cell_id"] for record in records}) != 3:
        return {"status": "not_evaluated_incomplete", "association": False}
    by_k = {record["shards"]: record for record in records}
    if set(by_k) != {1, 2, 4}:
        return {"status": "not_evaluated_incomplete", "association": False}
    fractions = {k: by_k[k]["verified"] / by_k[k]["n_tasks"] for k in (1, 2, 4)}
    monotone = fractions[1] >= fractions[2] >= fractions[4]
    association = by_k[1]["clean_sustained"] and not by_k[4]["clean_sustained"] and monotone
    return {
        "status": "association" if association else "no_association",
        "association": association,
        "verified_fractions": fractions,
        "monotone_nonincreasing_with_k": monotone,
        "limit": "One seed; K also changes thread/GIL and process-gate scope; association is not causality.",
    }


def write_manifest(run_root: Path) -> None:
    manifest = run_root / MANIFEST_NAME
    lines = []
    for path in sorted(run_root.rglob("*")):
        if path.is_symlink():
            raise EvidenceError(f"symlink in run evidence: {path}")
        if path.is_file() and path.name != MANIFEST_NAME and not path.name.endswith(".tmp"):
            lines.append(f"{sha256_file(path)}  {path.relative_to(run_root).as_posix()}")
    temporary = manifest.with_name(manifest.name + ".tmp")
    temporary.write_text("\n".join(lines) + "\n")
    os.replace(temporary, manifest)


def process_group_members(pgid: int) -> list[tuple[int, str]]:
    members = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pgid:
                members.append((int(entry.name), fields[0]))
        except (OSError, ValueError, IndexError):
            continue
    return members


def process_group_exists(pgid: int) -> bool:
    return bool(process_group_members(pgid))


def terminate_process_group(process: subprocess_module.Popen) -> dict:
    status = {"pgid": process.pid, "signal": None, "forced": False, "group_empty": False}
    try:
        os.killpg(process.pid, signal.SIGTERM)
        status["signal"] = "TERM"
        deadline = time.monotonic() + 20
        while process_group_exists(process.pid) and time.monotonic() < deadline:
            process.poll()
            time.sleep(0.05)
        if process_group_exists(process.pid):
            status["forced"] = True
            os.killpg(process.pid, signal.SIGKILL)
            deadline = time.monotonic() + 20
            while process_group_exists(process.pid) and time.monotonic() < deadline:
                process.poll()
                time.sleep(0.05)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess_module.TimeoutExpired:
        status["forced"] = True
        process.kill()
        process.wait(timeout=5)
    status["group_empty"] = not process_group_exists(process.pid)
    status["remaining_members"] = process_group_members(process.pid)
    status["returncode"] = process.returncode
    if not status["group_empty"]:
        raise EvidenceError(f"owned process group {process.pid} survived cleanup")
    return status


def cell_bootstrap() -> None:
    import sys

    work_root = Path(sys.argv[1])
    result_path = Path(sys.argv[2])
    cell_id = sys.argv[3]
    runner.WORKROOT = work_root
    install_producer_wrapper()
    cell = next(cell for cell in diagnostic_cells() if cell.id == cell_id)
    result = runner.run_cell(cell, keep=True)
    atomic_json(result_path, result)


def cell_subprocess(cell: runner.Cell, cells_root: Path, work_root: Path, run_root: Path) -> dict:
    env = dict(
        os.environ,
        PYTHONPATH=f"{runner.REPO / 'src'}:{runner.REPO}",
        PYTHONDONTWRITEBYTECODE="1",
    )
    result_path = cells_root / f"{cell.id}.result.tmp"
    command = [
        os.sys.executable,
        "-c",
        "from research.a7_perf.scale_k_diag import cell_bootstrap; cell_bootstrap()",
        str(work_root),
        str(result_path),
        cell.id,
    ]
    process = subprocess_module.Popen(
        command,
        cwd=runner.REPO,
        env=env,
        stdout=subprocess_module.PIPE,
        stderr=subprocess_module.PIPE,
        text=True,
        start_new_session=True,
    )
    cleanup = None
    failure = None
    try:
        stdout, stderr = process.communicate(timeout=cell.cap_s + cell.n / 24 + 180)
        if process.returncode != 0:
            raise EvidenceError(f"cell subprocess failed rc={process.returncode}: {cell.id}")
    except subprocess_module.TimeoutExpired:
        failure = EvidenceError(f"cell timeout: {cell.id}")
    except BaseException as exc:
        failure = exc
    finally:
        cleanup = terminate_process_group(process)
        stdout, stderr = process.communicate(timeout=20)
        (cells_root / f"{cell.id}.stdout.log").write_text(stdout)
        (cells_root / f"{cell.id}.stderr.log").write_text(stderr)
        atomic_json(cells_root / f"{cell.id}.cleanup.json", cleanup)
    if failure is not None:
        atomic_json(cells_root / f"{cell.id}.harness_error.json", {"error": repr(failure), "cleanup": cleanup})
        raise failure
    if not result_path.is_file():
        raise EvidenceError(f"cell result file is missing: {cell.id}")
    try:
        result = json.loads(result_path.read_text())
    except ValueError as exc:
        raise EvidenceError(f"invalid cell result file: {cell.id}") from exc
    destination = cells_root / f"{cell.id}.json"
    os.replace(result_path, destination)
    return result


def run_campaign(
    run_root: Path,
    reference_root: Path,
    diagnostic_head: str,
) -> dict:
    context = verify_execution_context()
    if os.path.lexists(run_root):
        raise EvidenceError(f"refusing existing run root: {run_root}")
    diagnostic_root = Path(__file__).resolve().parents[2]
    provenance = verify_provenance(diagnostic_root, reference_root, diagnostic_head)
    cells_root, work_root = prepare_run_root(run_root)
    atomic_json(run_root / "provenance.json", {"context": context, **provenance})
    records = []
    summary = {
        "protocol": "SCALE_K_DIAGNOSTIC_PROTOCOL.md",
        "base_head": BASE_HEAD,
        "diagnostic_head": diagnostic_head,
        "seed": SEED,
        "shard_order": SHARD_ORDER,
        "status": "running",
        "cells": records,
    }
    failure = None
    try:
        for cell in diagnostic_cells():
            result = cell_subprocess(cell, cells_root, work_root, run_root)
            analysis = analyze_cell(cell, result, work_root, run_root)
            atomic_json(run_root / "analysis" / f"{cell.id}.json", analysis)
            records.append(cell_summary(cell, result, analysis))
            host_failure = bool(result.get("aborted")) or result.get("end_reason") == "aborted"
            harness_failure = result.get("status") != "ok" or bool(result.get("forced_kill"))
            if analysis["correctness_failure"] or host_failure or harness_failure:
                summary["status"] = "stopped"
                summary["stop_reason"] = (
                    "correctness_failure" if analysis["correctness_failure"]
                    else "host_abort" if host_failure else "harness_failure"
                )
            summary["decision"] = decision_for(records)
            atomic_json(run_root / "summary.json", summary)
            current = verify_provenance(diagnostic_root, reference_root, diagnostic_head)
            if current["diagnostic_tree_sha256"] != provenance["diagnostic_tree_sha256"]:
                raise EvidenceError("diagnostic tree changed during the campaign")
            if summary["status"] == "stopped":
                break
        else:
            summary["status"] = "complete"
            summary["decision"] = decision_for(records)
    except BaseException as exc:
        failure = exc
        summary["status"] = "harness_error"
        summary["error"] = repr(exc)
    finally:
        atomic_json(run_root / "summary.json", summary)
        write_manifest(run_root)
    if failure is not None:
        raise failure
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--reference-tree", type=Path, default=DEFAULT_REFERENCE_TREE)
    parser.add_argument("--tree-head", required=True)
    args = parser.parse_args(argv)

    def interrupted(signum, _frame):
        raise DiagnosticInterrupted(f"signal {signum}")

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        summary = run_campaign(args.run_root, args.reference_tree, args.tree_head)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(json.dumps(summary["decision"], sort_keys=True))
    return 0 if summary["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
