#!/usr/bin/env python3
"""Offline deterministic probes for the N2 overlap guard.

No model, network, paid resource, or lambda10 launch is performed here.  The
single-flight probe uses a forked process to exercise durable state across
process boundaries; all other probes use fresh SQLite files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import sys
import socket
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mansio_v1.scheduler import Task  # noqa: E402
from research.overlap_model.guard import (  # noqa: E402
    ArtifactVerificationError,
    DurableOverlapQueue,
    ReleaseArtifactError,
)


def _task(task_id: str, project: str = "P1", requires: list[str] | None = None) -> Task:
    return Task(
        id=task_id,
        project_id=project,
        title=task_id,
        payload={"task": task_id},
        requires=requires or [],
    )


def _child_claim(
    path: str, agent: str, project: str, durable: bool, output: Any
) -> None:
    try:
        q = DurableOverlapQueue(path, durable_single_flight=durable)
        claimed = q.claim(agent, project)
        output.put({"claim": None if claimed is None else claimed.id, "error": None})
        q.close()
    except BaseException as exc:  # report probe infrastructure failures explicitly
        output.put({"claim": None, "error": f"{type(exc).__name__}: {exc}"})


def single_flight_probe(path: Path, *, durable: bool) -> dict[str, Any]:
    """Return whether a second process can hold the same agent identity."""
    q = DurableOverlapQueue(path, durable_single_flight=durable)
    q.set_membership({"A": ["P1"]})
    q.add(_task("one"))
    q.add(_task("two"))
    first = q.claim("A", "P1")
    if first is None:
        q.close()
        raise RuntimeError("probe could not establish its initial claim")
    first_id = first.id
    q.close()  # no parent SQLite connection is inherited by the child
    context = multiprocessing.get_context("fork")
    output = context.Queue()
    process = context.Process(
        target=_child_claim, args=(str(path), "A", "P1", durable, output)
    )
    process.start()
    process.join(timeout=10)
    if process.is_alive():
        process.terminate()
        process.join(timeout=2)
        raise RuntimeError("single-flight probe child exceeded its bound")
    if process.exitcode != 0:
        raise RuntimeError(f"single-flight probe child exited {process.exitcode}")
    result = output.get(timeout=2)
    output.close()
    if result.get("error"):
        raise RuntimeError(result["error"])
    return {
        "mode": "durable_single_flight" if durable else "process_local_single_flight",
        "durable_single_flight": durable,
        "first_task": first_id,
        "second_process_task": result["claim"],
        "concurrent_claims": int(result["claim"] is not None),
        "expected": "none" if durable else "a second task may be claimed",
    }


def membership_probe(path: Path) -> dict[str, Any]:
    q = DurableOverlapQueue(path)
    q.set_membership({"member": ["P1"]})
    q.add(_task("secret"))
    denied = q.claim("outsider", "P1")
    pending_after_denial = q.task_status("secret")["status"] == "pending"
    q.close()
    reopened = DurableOverlapQueue(path)
    denied_after_reopen = reopened.claim("outsider", "P1")
    member = reopened.claim("member", "P1")
    result = {
        "nonmember_claim": denied is not None or denied_after_reopen is not None,
        "pending_after_denial": pending_after_denial,
        "member_claim": member is not None,
        "durable_across_reopen": denied_after_reopen is None,
    }
    if member is not None:
        reopened.done("member", "secret", "ok", claim=member.claim)
    reopened.close()
    result["passed"] = not result["nonmember_claim"] and pending_after_denial and result["member_claim"]
    return result


def dependency_probe(path: Path) -> dict[str, Any]:
    q = DurableOverlapQueue(path)
    q.set_membership({"producer_agent": ["P1"], "consumer_agent": ["P2"]})
    q.add(_task("producer", "P1"))
    q.add(_task("blocked", "P2", ["producer"]))
    q.add(_task("released", "P2", ["producer"]))
    body = b"n2-verified-release"
    digest = hashlib.sha256(body).hexdigest()
    q.add_release_edge("producer", "released", "pkg", expected_sha256=digest)
    producer = q.claim("producer_agent", "P1")
    if producer is None:
        raise RuntimeError("dependency probe could not claim producer")
    missing_rejected = False
    bad_digest_rejected = False
    try:
        q.done("producer_agent", "producer", "ok", claim=producer.claim)
    except ReleaseArtifactError:
        missing_rejected = True
    try:
        q.done(
            "producer_agent", "producer", "ok", claim=producer.claim,
            artifacts={"pkg": b"wrong"},
        )
    except ArtifactVerificationError:
        bad_digest_rejected = True
    before_release = q.claim("consumer_agent", "P2")
    q.done(
        "producer_agent", "producer", "ok", claim=producer.claim,
        artifacts={"pkg": body},
    )
    released = q.claim("consumer_agent", "P2")
    artifact_ok = False
    private_excluded = False
    outsider_denied = False
    if released is not None:
        artifact_ok = q.read_release_artifact("consumer_agent", "released", "pkg") == body
        private_excluded = "pkg" not in released.payload and "body" not in released.payload
        try:
            q.read_release_artifact("producer_agent", "released", "pkg")
        except PermissionError:
            outsider_denied = True
        q.done("consumer_agent", "released", "ok", claim=released.claim)
    result = {
        "missing_artifact_rejected": missing_rejected,
        "bad_digest_rejected": bad_digest_rejected,
        "blocked_before_release": before_release is None,
        "undeclared_cross_project_blocked": q.task_status("blocked")["status"] == "pending",
        "verified_release_claimed": released is not None and released.id == "released",
        "artifact_verified": artifact_ok,
        "private_payload_excluded": private_excluded,
        "artifact_outside_membership_denied": outsider_denied,
    }
    result["passed"] = all(result.values())
    q.close()
    return result


def run_probes(
    work_root: Path, *, execution_mode: str = "offline", a7_window: str | None = None
) -> dict[str, Any]:
    if execution_mode not in {"offline", "formal"}:
        raise ValueError("execution_mode must be offline or formal")
    if execution_mode == "formal" and (
        "lambda10" not in socket.gethostname().lower() or not a7_window
    ):
        raise ValueError("formal probes require lambda10 and a coordinated A7 window")
    work_root.mkdir(parents=True, exist_ok=True)
    return {
        "schema_version": 1,
        "kind": "n2_guard_probes",
        "execution_mode": execution_mode,
        "a7_window": a7_window if execution_mode == "formal" else None,
        "host": {"hostname": socket.gethostname()},
        "membership": membership_probe(work_root / "membership.db"),
        "single_flight_process_local": single_flight_probe(
            work_root / "single-flight-local.db", durable=False
        ),
        "single_flight_durable": single_flight_probe(
            work_root / "single-flight-durable.db", durable=True
        ),
        "dependency": dependency_probe(work_root / "dependency.db"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--formal", action="store_true")
    parser.add_argument("--a7-window", default=None)
    args = parser.parse_args(argv)
    mode = "formal" if args.formal else "offline"
    if mode == "formal" and "lambda10" not in socket.gethostname().lower():
        raise SystemExit("formal probes refused: formal runs require lambda10")
    if mode == "formal" and not args.a7_window:
        raise SystemExit("formal probes refused: coordinated --a7-window is required")
    payload = run_probes(
        args.work_root.resolve(), execution_mode=mode, a7_window=args.a7_window
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_suffix(args.out.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, args.out)
    print(json.dumps({"out": str(args.out), "passed": payload["dependency"]["passed"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
