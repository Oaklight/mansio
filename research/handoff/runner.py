"""Offline deterministic N1 cross-harness and matched manual-relay matrix."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Mailbox
from mansio_v1.runtime import SafePoint, TurnRequest
from mansio_v1.worker import AgentWorker

from research.handoff.adapters import make_adapter
from research.handoff.analyzer import analyze_observation
from research.handoff.record import (
    canonical_bytes,
    decode_record,
    initial_record,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEEDS = (11, 29)
SCENARIOS = (
    "direction_ab",
    "direction_ba",
    "double_launch",
    "graceful_release",
    "lease_expiry",
    "crash_after_effect",
    "stale_resume",
)
LEASE_MS = 100


class Clock:
    def __init__(self, now_ms: int = 1_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


class SimulatedCrash(BaseException):
    """A test-only crash; BaseException mirrors an abrupt process death."""


class FaultWorker(AgentWorker):
    def __init__(self, *args: Any, crash_stages: set[str] | None = None,
                 release_at_claim: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.crash_stages = crash_stages or set()
        self.release_at_claim = release_at_claim

    def _on_stage(self, stage: str, **info: Any) -> None:
        if stage in self.crash_stages:
            raise SimulatedCrash(stage)
        if stage == "claimed" and self.release_at_claim:
            self.request_stop()


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _source_pins() -> dict[str, str]:
    files = [ROOT / "src" / "mansio_v1" / name for name in (
        "mailbox.py", "worker.py", "runtime.py", "artifacts.py", "envelope.py"
    )]
    files.extend(sorted(HERE.glob("*.py")))
    return {
        str(path.relative_to(ROOT)): _sha256(path.read_bytes())
        for path in files if path.exists()
    }


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, timeout=10
        ).strip()
    except Exception:
        return "unknown"


def _environment(root: Path, clock: Clock) -> tuple[Mailbox, LocalCas]:
    db = root / "mansio.db"
    return Mailbox(db, clock=clock, max_attempts=5), LocalCas(
        root / "cas", db_path=db, clock=clock
    )


def _publish_initial(cas: LocalCas, task_id: str, seed: int) -> tuple[dict[str, Any], Any]:
    record = initial_record(task_id, seed)
    ref = cas.publish(
        canonical_bytes(record), media_type="application/json", producer="operator",
        task=task_id, base_revision="0", readers=("alpha", "beta", "oracle"),
    )
    return record, ref


def _enqueue(box: Mailbox, recipient: str, task_id: str, ref: Any) -> None:
    box.enqueue(
        recipient, Envelope(text="continue", artifact=ref).to_body(),
        sender="operator", message_id=task_id,
    )


def _make_worker(
    recipient: str, kind: str, box: Mailbox, cas: LocalCas, db: Path,
    clock: Clock, direction: str = "single", *,
    crash_stages: set[str] | None = None, release_at_claim: bool = False,
    adapter_kwargs: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    adapter = make_adapter(kind, direction=direction, **(adapter_kwargs or {}))
    kwargs = dict(
        db_path=db, cas=cas, clock=clock, lease_ms=LEASE_MS, max_hop=8,
    )
    if crash_stages is not None or release_at_claim:
        worker = FaultWorker(
            recipient, box, adapter, crash_stages=crash_stages,
            release_at_claim=release_at_claim, **kwargs,
        )
    else:
        worker = AgentWorker(recipient, box, adapter, **kwargs)
    return worker, adapter


def _run_event(worker_name: str, run: Any) -> dict[str, Any]:
    return {
        "event": "run", "worker": worker_name, "message_id": run.message_id,
        "status": run.status, "reused_effect": run.reused_effect,
        "reply_to": run.reply_to, "detail": run.detail,
    }



def _committed_result(box: Mailbox, run: Any) -> dict[str, str]:
    row = box.get(run.message_id) if run.message_id is not None else None
    result = row.result if row is not None and row.result is not None else ""
    return {
        "message_id": run.message_id or "",
        "result_sha256": _sha256(result.encode("utf-8")),
    }

def _oracle(
    box: Mailbox, cas: LocalCas,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool, list[str]]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    integrity = True
    for row in box.list_messages(recipient="oracle"):
        try:
            envelope = Envelope.from_body(row.body)
            if envelope.artifact is None:
                integrity = False
                errors.append(f"oracle reply {row.id} has no artifact")
                continue
            content = cas.resolve(envelope.artifact, "oracle")
            records.append(decode_record(content))
        except Exception as exc:  # preserve invalid evidence, do not hide it
            integrity = False
            errors.append(f"oracle reply {row.id}: {type(exc).__name__}: {exc}")
    messages = [
        {key: getattr(row, key) for key in (
            "id", "recipient", "sender", "status", "revision", "fence", "attempt"
        )}
        for row in box.list_messages()
    ]
    return messages, records, integrity, errors


def _finish_observation(
    *, cell_id: str, arm: str, scenario: str, seed: int, expected_steps: int,
    adapters: list[Any], events: list[dict[str, Any]], messages: list[dict[str, Any]],
    oracle_records: list[dict[str, Any]], artifact_integrity: bool,
    recovery_delay_ms: int, handoff_latency_ms: int,
    committed_results: list[dict[str, Any]], ack_events: list[dict[str, Any]],
    stale_events: list[dict[str, Any]], errors: list[str], control: str | None = None,
) -> dict[str, Any]:
    observation = {
        "cell_id": cell_id, "arm": arm, "scenario": scenario, "seed": seed,
        "control": control, "expected_steps": expected_steps,
        "adapter_attempts": sum(len(adapter.calls) for adapter in adapters),
        "transcript_observations": [
            path for adapter in adapters for path in adapter.transcript_observations
        ],
        "events": events, "messages": messages, "oracle_records": oracle_records,
        "last_record": oracle_records[-1] if oracle_records else None,
        "artifact_integrity": artifact_integrity,
        "recovery_delay_ms": recovery_delay_ms,
        "handoff_latency_ms": handoff_latency_ms,
        "committed_results": committed_results, "ack_events": ack_events,
        "stale_events": stale_events, "errors": errors,
    }
    return analyze_observation(observation)


def _run_durable(root: Path, scenario: str, seed: int) -> dict[str, Any]:
    clock = Clock()
    box, cas = _environment(root, clock)
    db = root / "mansio.db"
    direction = (
        scenario.removeprefix("direction_")
        if scenario in {"direction_ab", "direction_ba"} else "single"
    )
    first_recipient = "beta" if direction == "ba" else "alpha"
    second_recipient = "alpha" if direction == "ba" else "beta"
    first_kind = "session" if direction == "ba" else "cli"
    second_kind = "cli" if direction == "ba" else "session"
    task_id = f"{scenario}-{seed}"
    _, initial_ref = _publish_initial(cas, task_id, seed)
    _enqueue(box, first_recipient, task_id, initial_ref)
    events: list[dict[str, Any]] = []
    ack_events: list[dict[str, Any]] = []
    stale_events: list[dict[str, Any]] = []
    committed_results: list[dict[str, Any]] = []
    errors: list[str] = []
    adapters: list[Any] = []
    workers: list[Any] = []
    expected_steps = 2 if direction in {"ab", "ba"} else 1
    recovery_delay = 0
    start = clock()

    def poll(
        worker: Any, adapter: Any, name: str, *, commit_box: Mailbox | None = None
    ) -> Any:
        adapters.append(adapter)
        commit_box = commit_box or box
        try:
            run = worker.poll_once()
        except SimulatedCrash as exc:
            events.append({"event": "crash", "worker": name, "stage": str(exc)})
            return None
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            return None
        event = _run_event(name, run)
        events.append(event)
        if run.status == "acked":
            ack_events.append({"message_id": run.message_id, "status": "acked"})
            committed_results.append(_committed_result(commit_box, run))
        if run.status == "stale":
            stale_events.append({"message_id": run.message_id, "status": "stale"})
        if run.status in {"runtime_error", "invalid_output", "invalid_envelope", "artifact_error", "hop_limit"}:
            errors.append(f"{name}: {run.status}: {run.detail}")
        return run

    try:
        if scenario in {"direction_ab", "direction_ba"}:
            first, first_adapter = _make_worker(
                first_recipient, first_kind, box, cas, db, clock, direction,
                adapter_kwargs={"on_invoke": lambda _request: clock.advance(5)},
            )
            second, second_adapter = _make_worker(
                second_recipient, second_kind, box, cas, db, clock, direction,
                adapter_kwargs={"on_invoke": lambda _request: clock.advance(5)},
            )
            workers.extend((first, second))
            poll(first, first_adapter, "first")
            poll(second, second_adapter, "second")
        elif scenario == "double_launch":
            started = threading.Event()
            release = threading.Event()
            thread_errors: list[str] = []

            def block(_request: Any) -> None:
                started.set()
                if not release.wait(5):
                    raise RuntimeError("double-launch synchronization timed out")

            first_adapter = make_adapter(
                "cli", direction="single", on_invoke=block
            )

            def launch_first() -> None:
                first_box = Mailbox(db, clock=clock, max_attempts=5)
                first = None
                try:
                    first = AgentWorker(
                        "alpha", first_box, first_adapter, db_path=db, cas=cas,
                        clock=clock, lease_ms=LEASE_MS, max_hop=8,
                    )
                    poll(first, first_adapter, "first", commit_box=first_box)
                except BaseException as exc:
                    thread_errors.append(f"{type(exc).__name__}: {exc}")
                finally:
                    if first is not None:
                        first.close()
                    first_box.close()

            thread = threading.Thread(target=launch_first)
            thread.start()
            if not started.wait(5):
                raise RuntimeError(
                    "first launch did not reach adapter: "
                    + "; ".join([*thread_errors, *errors])
                )
            second_box = Mailbox(db, clock=clock, max_attempts=5)
            second, second_adapter = _make_worker(
                "alpha", "session", second_box, cas, db, clock, "single",
            )
            workers.append(second)
            poll(second, second_adapter, "second", commit_box=second_box)
            second_box.close()
            release.set()
            thread.join(5)
            if thread.is_alive():
                errors.append("first launch did not finish")
            errors.extend(thread_errors)
        elif scenario == "graceful_release":
            first, first_adapter = _make_worker(
                "alpha", "cli", box, cas, db, clock, "single",
                release_at_claim=True,
            )
            workers.append(first)
            poll(first, first_adapter, "first")
            first.close()
            workers.remove(first)
            second, second_adapter = _make_worker(
                "alpha", "session", box, cas, db, clock, "single",
            )
            workers.append(second)
            poll(second, second_adapter, "successor")
        elif scenario in {"lease_expiry", "crash_after_effect"}:
            stage = "claimed" if scenario == "lease_expiry" else "after_invoke"
            first, first_adapter = _make_worker(
                "alpha", "cli", box, cas, db, clock, "single",
                crash_stages={stage},
            )
            workers.append(first)
            poll(first, first_adapter, "first")
            first.close()
            workers.remove(first)
            clock.advance(LEASE_MS + 1)
            recovery_delay = LEASE_MS + 1
            second, second_adapter = _make_worker(
                "alpha", "session", box, cas, db, clock, "single",
            )
            workers.append(second)
            poll(second, second_adapter, "successor")
        elif scenario == "stale_resume":
            successor_holder: dict[str, Any] = {}
            successor_runs: list[Any] = []

            def takeover(_request: Any) -> None:
                clock.advance(LEASE_MS + 1)
                successor_runs.append(successor_holder["worker"].poll_once())

            first, first_adapter = _make_worker(
                "alpha", "cli", box, cas, db, clock, "single",
                adapter_kwargs={"on_invoke": takeover},
            )
            second, second_adapter = _make_worker(
                "alpha", "session", box, cas, db, clock, "single",
            )
            successor_holder["worker"] = second
            workers.extend((first, second))
            poll(first, first_adapter, "stale-original")
            adapters.append(second_adapter)
            for run in successor_runs:
                event = _run_event("successor", run)
                events.append(event)
                if run.status == "acked":
                    ack_events.append({"message_id": run.message_id, "status": "acked"})
                    committed_results.append(_committed_result(box, run))
                if run.status == "stale":
                    stale_events.append({"message_id": run.message_id, "status": "stale"})
            recovery_delay = LEASE_MS + 1
        else:
            raise ValueError(scenario)
    finally:
        for worker in reversed(workers):
            try:
                worker.close()
            except Exception as exc:
                errors.append(f"close: {type(exc).__name__}: {exc}")
        messages, oracle_records, integrity, oracle_errors = _oracle(box, cas)
        errors.extend(oracle_errors)
        box.close()

    return _finish_observation(
        cell_id=f"durable:{scenario}:{seed}", arm="durable", scenario=scenario,
        seed=seed, expected_steps=expected_steps, adapters=adapters, events=events,
        messages=messages, oracle_records=oracle_records,
        artifact_integrity=integrity and not oracle_errors,
        recovery_delay_ms=recovery_delay, handoff_latency_ms=clock() - start,
        committed_results=committed_results, ack_events=ack_events,
        stale_events=stale_events, errors=errors,
    )


class ManualRelay:
    """Matched snapshot relay with no claim, lease, fence, or durable journal."""

    def __init__(self, root: Path, cas: LocalCas, clock: Clock) -> None:
        self.root = root
        self.cas = cas
        self.clock = clock
        self.committed_results: list[dict[str, Any]] = []
        self.ack_events: list[dict[str, Any]] = []
        self.stale_events: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.oracle_records: list[dict[str, Any]] = []
        self.copy_count = 0

    def copy_snapshot(self, record: dict[str, Any], label: str) -> Path:
        self.copy_count += 1
        path = self.root / f"snapshot-{self.copy_count}-{label}.json"
        path.write_bytes(canonical_bytes(record))
        return path

    def turn(
        self, adapter: Any, *, task_id: str, message_id: str, recipient: str,
        sender: str, ref: Any, direction: str, commit: bool = True,
    ) -> tuple[dict[str, Any], Any, Any] | None:
        content = self.cas.resolve(ref, recipient)
        record = decode_record(content)
        request = TurnRequest(
            message_id=message_id, sender=sender, recipient=recipient,
            text="continue", artifact=ref, artifact_content=content, hop=0,
            revises=None, retracts=False, fence=1, revision=1,
        )
        result = adapter.invoke(request, SafePoint.IDLE)
        if not commit:
            self.events.append({"event": "external-effect", "worker": adapter.kind})
            raise SimulatedCrash("after_external_effect")
        updated = decode_record(result.artifact.content)
        readers = sorted({x for x in (result.reply_to, sender) if x and x != recipient})
        output_ref = self.cas.publish(
            result.artifact.content, media_type=result.artifact.media_type,
            producer=recipient, task=task_id, base_revision=str(request.revision),
            readers=readers,
        )
        self.copy_snapshot(updated, message_id)
        self.committed_results.append({
            "message_id": message_id, "result_sha256": _sha256(result.artifact.content),
        })
        self.ack_events.append({"message_id": message_id, "status": "acked"})
        self.events.append({
            "event": "manual-commit", "worker": adapter.kind, "message_id": message_id,
            "reply_to": result.reply_to,
        })
        try:
            self.cas.resolve(output_ref, result.reply_to or sender)
        except Exception as exc:
            self.errors.append(f"manual artifact: {type(exc).__name__}: {exc}")
        if result.reply_to == "oracle":
            self.oracle_records.append(decode_record(self.cas.resolve(output_ref, "oracle")))
        return updated, output_ref, result


def _manual_oracle(relay: ManualRelay) -> tuple[list[dict[str, Any]], bool, list[str]]:
    return relay.oracle_records, not relay.errors, relay.errors


def _run_manual(root: Path, scenario: str, seed: int) -> dict[str, Any]:
    clock = Clock()
    _box, cas = _environment(root, clock)
    direction = (
        scenario.removeprefix("direction_")
        if scenario in {"direction_ab", "direction_ba"} else "single"
    )
    first_recipient = "beta" if direction == "ba" else "alpha"
    second_recipient = "alpha" if direction == "ba" else "beta"
    first_kind = "session" if direction == "ba" else "cli"
    second_kind = "cli" if direction == "ba" else "session"
    task_id = f"manual-{scenario}-{seed}"
    record, ref = _publish_initial(cas, task_id, seed)
    relay = ManualRelay(root, cas, clock)
    relay.copy_snapshot(record, "initial")
    adapters: list[Any] = []
    start = clock()
    recovery_delay = 0
    expected_steps = 2 if direction in {"ab", "ba"} else 1

    def adapter(kind: str) -> Any:
        value = make_adapter(kind, direction=direction)
        adapters.append(value)
        return value

    def do_turn(
        kind: str, recipient: str, sender: str, message_id: str, current_ref: Any,
        *, commit: bool = True,
    ) -> tuple[dict[str, Any], Any, Any] | None:
        value = adapter(kind)
        try:
            outcome = relay.turn(
                value, task_id=task_id, message_id=message_id, recipient=recipient,
                sender=sender, ref=current_ref, direction=direction, commit=commit,
            )
        except SimulatedCrash as exc:
            relay.events.append({"event": "crash", "stage": str(exc)})
            return None
        except Exception as exc:
            relay.errors.append(f"manual {kind}: {type(exc).__name__}: {exc}")
            return None
        if outcome is not None:
            updated, output_ref, result = outcome
            return outcome
        return None

    try:
        if scenario in {"direction_ab", "direction_ba"}:
            first_message = task_id
            first = do_turn(first_kind, first_recipient, "operator", first_message, ref)
            if first is not None:
                updated, next_ref, result = first
                second_message = f"{task_id}-step-1"
                do_turn(second_kind, result.reply_to, first_recipient, second_message, next_ref)
        elif scenario == "double_launch":
            # Both launches receive the same one copied snapshot and no fence.
            first = do_turn("cli", "alpha", "operator", task_id, ref)
            do_turn("session", "alpha", "operator", task_id, ref)
            if first is not None:
                pass
        elif scenario in {"graceful_release", "lease_expiry"}:
            relay.events.append({"event": scenario})
            if scenario == "lease_expiry":
                clock.advance(LEASE_MS + 1)
                recovery_delay = LEASE_MS + 1
            do_turn("session", "alpha", "operator", task_id, ref)
        elif scenario == "crash_after_effect":
            do_turn("cli", "alpha", "operator", task_id, ref, commit=False)
            clock.advance(LEASE_MS + 1)
            recovery_delay = LEASE_MS + 1
            do_turn("session", "alpha", "operator", task_id, ref)
        elif scenario == "stale_resume":
            do_turn("session", "alpha", "operator", task_id, ref)
            # The old worker resumes without a fence and commits its stale result.
            clock.advance(LEASE_MS + 1)
            do_turn("cli", "alpha", "operator", task_id, ref)
            recovery_delay = LEASE_MS + 1
        else:
            raise ValueError(scenario)
    finally:
        _box.close()

    oracle_records, integrity, errors = _manual_oracle(relay)
    messages = [
        {"id": row["message_id"], "recipient": "oracle", "sender": "manual",
         "status": "pending", "revision": 1, "fence": 1, "attempt": 1}
        for row in relay.ack_events
    ]
    return _finish_observation(
        cell_id=f"manual:{scenario}:{seed}", arm="manual", scenario=scenario,
        seed=seed, expected_steps=expected_steps, adapters=adapters, events=relay.events,
        messages=messages, oracle_records=oracle_records,
        artifact_integrity=integrity and not errors, recovery_delay_ms=recovery_delay,
        handoff_latency_ms=clock() - start, committed_results=relay.committed_results,
        ack_events=relay.ack_events, stale_events=relay.stale_events, errors=errors,
    )


def run_matrix(work_root: Path) -> dict[str, Any]:
    work_root.mkdir(parents=True, exist_ok=True)
    cells: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix=".n1-offline-", dir=work_root) as temporary:
        base = Path(temporary)
        for arm in ("durable", "manual"):
            for scenario in SCENARIOS:
                for seed in SEEDS:
                    root = base / f"{arm}-{scenario}-{seed}"
                    root.mkdir()
                    if arm == "durable":
                        cells.append(_run_durable(root, scenario, seed))
                    else:
                        cells.append(_run_manual(root, scenario, seed))
        for control in ("transcript_control", "missing_state_mutant"):
            for seed in SEEDS:
                root = base / f"control-{control}-{seed}"
                root.mkdir()
                # Build the control explicitly rather than silently changing a
                # completed normal cell's label.
                if control == "transcript_control":
                    cells.append(_run_transcript_control(
                        root, seed, inject_transcript=True, require_transcript=True
                    ))
                else:
                    cells.append(_run_transcript_control(
                        root, seed, inject_transcript=False, require_transcript=True
                    ))
    return {
        "schema_version": 1, "host": "x1-offline", "formal": False,
        "seeds": list(SEEDS), "scenarios": list(SCENARIOS), "git_head": _git_head(),
        "source_pins": _source_pins(), "cells": cells,
    }


def _run_transcript_control(
    root: Path, seed: int, *, inject_transcript: bool, require_transcript: bool
) -> dict[str, Any]:
    """Positive transcript control and its missing-channel failure mutant."""
    clock = Clock()
    box, cas = _environment(root, clock)
    db = root / "mansio.db"
    task_id = f"control-{inject_transcript}-{seed}"
    _, ref = _publish_initial(cas, task_id, seed)
    _enqueue(box, "alpha", task_id, ref)
    first, first_adapter = _make_worker(
        "alpha", "cli", box, cas, db, clock, "ab",
        adapter_kwargs={"inject_transcript": inject_transcript},
    )
    second, second_adapter = _make_worker(
        "beta", "session", box, cas, db, clock, "ab",
        adapter_kwargs={"require_transcript": require_transcript},
    )
    events: list[dict[str, Any]] = []
    ack_events: list[dict[str, Any]] = []
    committed: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        for worker, adapter, name in (
            (first, first_adapter, "first"), (second, second_adapter, "second")
        ):
            try:
                run = worker.poll_once()
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
                continue
            events.append(_run_event(name, run))
            if run.status != "acked":
                errors.append(f"{name}: {run.status}: {run.detail}")
            if run.status == "acked":
                ack_events.append({"message_id": run.message_id, "status": "acked"})
                committed.append(_committed_result(box, run))
    finally:
        first.close()
        second.close()
        messages, records, integrity, oracle_errors = _oracle(box, cas)
        errors.extend(oracle_errors)
        box.close()
    control = "transcript_control" if inject_transcript else "missing_state_mutant"
    return _finish_observation(
        cell_id=f"control:{control}:{seed}", arm="durable", scenario="direction_ab",
        seed=seed, expected_steps=2, adapters=[first_adapter, second_adapter],
        events=events, messages=messages, oracle_records=records,
        artifact_integrity=integrity and not oracle_errors, recovery_delay_ms=0,
        handoff_latency_ms=clock() - 1_000, committed_results=committed,
        ack_events=ack_events, stale_events=[], errors=errors, control=control,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-root", type=Path, default=HERE / "results")
    parser.add_argument("--output", type=Path, default=HERE / "results" / "offline-raw.json")
    args = parser.parse_args(argv)
    raw = run_matrix(args.work_root)
    args.output.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.output} with {len(raw['cells'])} cells")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
