"""Minimal Mansio-backed multi-process swarm coordination adapter.

This module deliberately lives outside ``src/mansio_v1``.  It composes public
``Mailbox``, ``Envelope``, and ``LocalCas`` APIs without adding core contracts:

* dependency-gated claims use ``list_messages`` + ``claim_specific``;
* handler outcomes publish one LocalCas artifact and atomically ACK the claim
  while enqueuing reports, mailbox messages, and decomposed subtasks via
  ``ack_with_messages``;
* all operations append a shared JSONL event stream with the fields required
  by the background-swarm experiment.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.envelope import MAX_HOP, Envelope, EnvelopeError
from mansio_v1.mailbox import Claim, Mailbox, Message, OutgoingMessage, StaleFence

from .handlers import (
    HandlerOutcome,
    MessageDraft,
    Subtask,
    SwarmHandler,
    SwarmRequest,
)
from .protocol import (
    PROTOCOL,
    ProtocolError,
    append_event,
    build_swarm_text,
    event_record,
    outgoing_message_id,
    parse_swarm_text,
    report_message_id,
    task_message_id,
)


@dataclass(frozen=True, slots=True)
class WorkerTurn:
    status: str
    message_id: str | None = None
    task_id: str | None = None
    kind: str | None = None
    fence: int | None = None
    revision: int | None = None
    artifact_digest: str | None = None
    report_message_id: str | None = None
    outgoing_message_ids: tuple[str, ...] = ()
    detail: str | None = None
    outcome: str | None = None


class SwarmWorker:
    """One agent process/connection over a shared mailbox and CAS."""

    def __init__(
        self,
        agent_id: str,
        db_path: str | os.PathLike[str],
        cas_root: str | os.PathLike[str],
        handler: SwarmHandler,
        *,
        collector_id: str = "collector",
        team: Iterable[str] = (),
        events_path: str | os.PathLike[str] | None = None,
        lease_ms: int = 60_000,
        mode: str = "static",
        board_id: str | None = None,
        cas_db_path: str | os.PathLike[str] | None = None,
    ) -> None:
        if not agent_id:
            raise ValueError("agent_id must be non-empty")
        if not collector_id:
            raise ValueError("collector_id must be non-empty")
        self.agent_id = agent_id
        self.collector_id = collector_id
        self.team = tuple(
            dict.fromkeys(
                [agent_id, collector_id, *(str(member) for member in team if member)]
            )
        )
        self.events_path = events_path
        self.lease_ms = lease_ms
        self.mode = mode
        self.board_id = board_id
        self.owner = f"{agent_id}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.handler = handler
        self.mailbox = Mailbox(db_path)
        try:
            self.cas = LocalCas(cas_root, db_path=cas_db_path)
        except BaseException:
            self.mailbox.close()
            raise

    def close(self) -> None:
        self.mailbox.close()

    def __enter__(self) -> "SwarmWorker":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- events ---------------------------------------------------------

    def _event(self, op: str, **fields: Any) -> None:
        fields.setdefault("agent_id", self.agent_id)
        fields.setdefault("owner", self.owner)
        append_event(self.events_path, event_record(op, **fields))

    # -- message parsing and dependency checks -------------------------

    @staticmethod
    def _parse_message(
        message: Message,
    ) -> tuple[Envelope | None, dict[str, Any] | None, str | None]:
        try:
            envelope = Envelope.from_body(message.body)
        except (EnvelopeError, TypeError, ValueError) as exc:
            return None, None, f"invalid envelope: {exc}"
        try:
            meta = parse_swarm_text(envelope.text)
        except ProtocolError as exc:
            return envelope, None, f"invalid swarm payload: {exc}"
        return envelope, meta, None

    def _message_index(self) -> tuple[dict[str, Message], dict[str, Message]]:
        by_task: dict[str, Message] = {}
        by_message_id: dict[str, Message] = {}
        for message in self.mailbox.list_messages():
            by_message_id[message.id] = message
            envelope, meta, error = self._parse_message(message)
            if error is None and meta is not None and envelope is not None:
                if meta["kind"] == "task":
                    by_task[meta["task_id"]] = message
        return by_task, by_message_id

    @staticmethod
    def _dependencies_satisfied(
        dependencies: Iterable[str],
        by_task: dict[str, Message],
        by_message_id: dict[str, Message],
    ) -> bool:
        for dependency in dependencies:
            message = by_task.get(dependency) or by_message_id.get(dependency)
            if message is None or message.status != "acked":
                return False
        return True

    def _dependency_results(self, dependencies: Iterable[str]) -> list[dict[str, Any]]:
        by_task, by_message_id = self._message_index()
        results: list[dict[str, Any]] = []
        for dependency in dependencies:
            message = by_task.get(dependency) or by_message_id.get(dependency)
            item: dict[str, Any] = {
                "dependency": dependency,
                "message_id": message.id if message is not None else None,
                "task_id": None,
                "result": None,
                "report_text": None,
                "artifact": None,
                "artifact_content": None,
                "artifact_error": None,
            }
            if message is None:
                item["artifact_error"] = "dependency message not found"
                results.append(item)
                continue
            if message.result:
                try:
                    parsed_result = json.loads(message.result)
                    if isinstance(parsed_result, dict):
                        item["result"] = parsed_result
                        item["report_text"] = parsed_result.get("report_text")
                        item["task_id"] = parsed_result.get("task_id")
                        item["artifact"] = parsed_result.get("artifact")
                except ValueError:
                    item["artifact_error"] = "dependency result is not JSON"
            artifact_data = item.get("artifact")
            if isinstance(artifact_data, dict):
                try:
                    ref = ArtifactRef.from_dict(artifact_data)
                    content = self.cas.resolve(ref, self.agent_id)
                    item["artifact_content"] = content
                except Exception as exc:  # noqa: BLE001 - surfaced in request/event
                    item["artifact_error"] = f"{type(exc).__name__}: {exc}"
            results.append(item)
        return results

    # -- claim / process -------------------------------------------------

    def poll_once(self) -> WorkerTurn:
        """Claim and process one dependency-ready pending message, if any."""
        claim_recipients = [self.agent_id]
        if self.board_id and self.board_id not in claim_recipients:
            claim_recipients.append(self.board_id)
        recovered_rows = []
        try:
            for recipient in claim_recipients:
                recovered_rows.append(
                    (recipient, self.mailbox.recover_expired(recipient=recipient))
                )
        except Exception as exc:  # noqa: BLE001
            self._event(
                "error",
                recipient=self.agent_id,
                outcome="recover_error",
                detail=f"{type(exc).__name__}: {exc}",
            )
        for recipient, recovered in recovered_rows:
            if recovered.requeued or recovered.dead:
                self._event(
                    "release",
                    recipient=recipient,
                    outcome="expired_recovered",
                    requeued=recovered.requeued,
                    dead=recovered.dead,
                )
        by_task, by_message_id = self._message_index()
        candidates = [
            message
            for message in self.mailbox.list_messages(status="pending")
            if message.recipient in claim_recipients
        ]
        for candidate in candidates:
            envelope, meta, error = self._parse_message(candidate)
            dependencies: list[str] = []
            if error is None and meta is not None:
                dependencies = list(meta["dependencies"])
                if not self._dependencies_satisfied(
                    dependencies, by_task, by_message_id
                ):
                    continue
            try:
                claim = self.mailbox.claim_specific(
                    candidate.id,
                    candidate.recipient,
                    self.owner,
                    lease_ms=self.lease_ms,
                )
            except Exception as exc:  # noqa: BLE001
                self._event(
                    "error",
                    message_id=candidate.id,
                    outcome="claim_error",
                    detail=f"{type(exc).__name__}: {exc}",
                )
                continue
            if claim is None:
                continue
            fields: dict[str, Any] = {
                "message_id": claim.message_id,
                "recipient": claim.recipient,
                "fence": claim.fence,
                "revision": claim.revision,
                "attempt": claim.attempt,
                "lease_until_ms": claim.lease_until_ms,
                "outcome": "claimed",
            }
            if meta is not None:
                fields.update(
                    {
                        "task_id": meta["task_id"],
                        "parent_task_id": meta["parent_task_id"],
                        "dependencies": list(meta["dependencies"]),
                    }
                )
            self._event("claim", **fields)
            return self._process_claim(claim, envelope, meta, error)
        return WorkerTurn(status="idle")

    def _fail_claim(
        self,
        claim: Claim,
        *,
        status: str,
        detail: str,
        meta: dict[str, Any] | None = None,
        start: float | None = None,
        release: bool = True,
    ) -> WorkerTurn:
        wall_ms = int((time.monotonic() - start) * 1000) if start is not None else None
        self._event(
            "error",
            message_id=claim.message_id,
            task_id=meta["task_id"] if meta else None,
            parent_task_id=meta["parent_task_id"] if meta else None,
            dependencies=list(meta["dependencies"]) if meta else [],
            fence=claim.fence,
            revision=claim.revision,
            attempt=claim.attempt,
            lease_until_ms=claim.lease_until_ms,
            recipient=claim.recipient,
            wall_ms=wall_ms,
            outcome=status,
            detail=detail,
        )
        if release:
            try:
                self.mailbox.release(claim)
                self._event(
                    "release",
                    message_id=claim.message_id,
                    task_id=meta["task_id"] if meta else None,
                    parent_task_id=meta["parent_task_id"] if meta else None,
                    dependencies=list(meta["dependencies"]) if meta else [],
                    fence=claim.fence,
                    revision=claim.revision,
                    attempt=claim.attempt,
                    recipient=claim.recipient,
                    wall_ms=wall_ms,
                    outcome="released_after_error",
                )
            except Exception as exc:  # noqa: BLE001
                self._event(
                    "error",
                    message_id=claim.message_id,
                    outcome="release_error",
                    detail=f"{type(exc).__name__}: {exc}",
                )
        return WorkerTurn(
            status=status,
            message_id=claim.message_id,
            task_id=meta["task_id"] if meta else None,
            kind=meta["kind"] if meta else None,
            fence=claim.fence,
            revision=claim.revision,
            detail=detail,
        )

    def _process_claim(
        self,
        claim: Claim,
        envelope: Envelope | None,
        meta: dict[str, Any] | None,
        error: str | None,
    ) -> WorkerTurn:
        start = time.monotonic()
        if error is not None or envelope is None or meta is None:
            return self._fail_claim(
                claim,
                status="error",
                detail=error or "unparseable message",
                start=start,
            )

        artifact_content: bytes | None = None
        if envelope.artifact is not None:
            try:
                artifact_content = self.cas.resolve(envelope.artifact, self.agent_id)
            except Exception as exc:  # noqa: BLE001
                return self._fail_claim(
                    claim,
                    status="error",
                    detail=f"input artifact resolve failed: {type(exc).__name__}: {exc}",
                    meta=meta,
                    start=start,
                )

        dependency_results = self._dependency_results(meta["dependencies"])
        request = SwarmRequest(
            message_id=claim.message_id,
            kind=meta["kind"],
            task_id=meta["task_id"],
            parent_task_id=meta["parent_task_id"],
            dependencies=tuple(meta["dependencies"]),
            objective=meta["objective"],
            payload=dict(meta["payload"]),
            depth=int(meta["depth"]),
            sender=claim.sender,
            recipient=claim.recipient,
            agent_id=self.agent_id,
            mode=meta.get("mode", self.mode),
            artifact_digest=(
                envelope.artifact.digest if envelope.artifact is not None else None
            ),
            artifact_content=artifact_content,
            dependency_results=tuple(dependency_results),
            envelope_hop=envelope.hop,
        )
        try:
            outcome = self.handler(request)
            if not isinstance(outcome, HandlerOutcome):
                raise TypeError(
                    "handler must return HandlerOutcome, "
                    f"got {type(outcome).__name__}"
                )
        except Exception as exc:  # noqa: BLE001
            return self._fail_claim(
                claim,
                status="error",
                detail=f"handler failed: {type(exc).__name__}: {exc}",
                meta=meta,
                start=start,
            )

        measured_wall_ms = int((time.monotonic() - start) * 1000)
        wall_ms = outcome.wall_ms if outcome.wall_ms is not None else measured_wall_ms
        if (
            outcome.model is not None
            or outcome.tokens is not None
            or outcome.cost_usd is not None
        ):
            self._event(
                "model_call",
                message_id=claim.message_id,
                task_id=meta["task_id"],
                parent_task_id=meta["parent_task_id"],
                dependencies=list(meta["dependencies"]),
                fence=claim.fence,
                revision=claim.revision,
                attempt=claim.attempt,
                lease_until_ms=claim.lease_until_ms,
                recipient=claim.recipient,
                model=outcome.model,
                tokens=outcome.tokens,
                cost_usd=outcome.cost_usd,
                wall_ms=wall_ms,
                outcome=outcome.outcome,
            )

        try:
            renewed = self.mailbox.renew(claim, lease_ms=self.lease_ms)
        except StaleFence as exc:
            self._event(
                "stale_fence",
                message_id=claim.message_id,
                task_id=meta["task_id"],
                parent_task_id=meta["parent_task_id"],
                dependencies=list(meta["dependencies"]),
                fence=claim.fence,
                revision=claim.revision,
                attempt=claim.attempt,
                lease_until_ms=claim.lease_until_ms,
                outcome=exc.reason,
            )
            return WorkerTurn(
                status="stale_fence",
                message_id=claim.message_id,
                task_id=meta["task_id"],
                detail=exc.reason,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail_claim(
                claim,
                status="error",
                detail=f"renew failed: {type(exc).__name__}: {exc}",
                meta=meta,
                start=start,
            )
        self._event(
            "renew",
            message_id=renewed.message_id,
            task_id=meta["task_id"],
            parent_task_id=meta["parent_task_id"],
            dependencies=list(meta["dependencies"]),
            fence=renewed.fence,
            revision=renewed.revision,
            attempt=renewed.attempt,
            lease_until_ms=renewed.lease_until_ms,
            recipient=renewed.recipient,
            wall_ms=wall_ms,
            outcome="renewed",
        )

        artifact_ref: ArtifactRef | None = None
        if outcome.artifact is not None:
            readers = set(self.team)
            readers.add(self.collector_id)
            readers.add(self.agent_id)
            readers.add(claim.sender)
            for subtask in outcome.subtasks:
                readers.add(subtask.recipient)
            for draft in outcome.messages:
                readers.add(draft.recipient)
            try:
                artifact_ref = self.cas.publish(
                    bytes(outcome.artifact),
                    media_type=outcome.artifact_media_type,
                    producer=self.agent_id,
                    task=meta["task_id"],
                    base_revision=claim.message_id,
                    readers=sorted(readers),
                )
            except Exception as exc:  # noqa: BLE001
                return self._fail_claim(
                    renewed,
                    status="error",
                    detail=f"artifact publish failed: {type(exc).__name__}: {exc}",
                    meta=meta,
                    start=start,
                )
            self._event(
                "artifact_publish",
                message_id=renewed.message_id,
                task_id=meta["task_id"],
                parent_task_id=meta["parent_task_id"],
                dependencies=list(meta["dependencies"]),
                fence=renewed.fence,
                revision=renewed.revision,
                attempt=renewed.attempt,
                lease_until_ms=renewed.lease_until_ms,
                artifact_digest=artifact_ref.digest,
                recipient=self.collector_id,
                wall_ms=wall_ms,
                outcome="published",
            )

        try:
            outgoing_records = self._build_outgoing(
                meta, envelope, outcome, artifact_ref, renewed.message_id
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail_claim(
                renewed,
                status="error",
                detail=f"outgoing build failed: {type(exc).__name__}: {exc}",
                meta=meta,
                start=start,
            )

        outgoing_messages = [record["message"] for record in outgoing_records]
        result_obj = {
            "protocol": PROTOCOL,
            "task_id": meta["task_id"],
            "status": outcome.outcome,
            "report_text": outcome.report_text,
            "artifact": artifact_ref.to_dict() if artifact_ref is not None else None,
            "agent_id": self.agent_id,
            "outgoing": [
                {
                    "message_id": record["message"].message_id,
                    "kind": record["kind"],
                    "recipient": record["message"].recipient,
                    "task_id": record["task_id"],
                }
                for record in outgoing_records
            ],
        }
        result_text = json.dumps(
            result_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        try:
            updated = self.mailbox.ack_with_messages(
                renewed, result=result_text, next_messages=outgoing_messages
            )
        except StaleFence as exc:
            self._event(
                "stale_fence",
                message_id=renewed.message_id,
                task_id=meta["task_id"],
                parent_task_id=meta["parent_task_id"],
                dependencies=list(meta["dependencies"]),
                fence=renewed.fence,
                revision=renewed.revision,
                attempt=renewed.attempt,
                lease_until_ms=renewed.lease_until_ms,
                wall_ms=wall_ms,
                outcome=exc.reason,
            )
            return WorkerTurn(
                status="stale_fence",
                message_id=renewed.message_id,
                task_id=meta["task_id"],
                detail=exc.reason,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail_claim(
                renewed,
                status="error",
                detail=f"ack_with_messages failed: {type(exc).__name__}: {exc}",
                meta=meta,
                start=start,
                release=False,
            )

        self._event(
            "ack",
            message_id=renewed.message_id,
            task_id=meta["task_id"],
            parent_task_id=meta["parent_task_id"],
            dependencies=list(meta["dependencies"]),
            fence=updated.fence,
            revision=updated.revision,
            attempt=updated.attempt,
            lease_until_ms=renewed.lease_until_ms,
            artifact_digest=artifact_ref.digest if artifact_ref is not None else None,
            recipient=renewed.recipient,
            model=outcome.model,
            tokens=outcome.tokens,
            cost_usd=outcome.cost_usd,
            wall_ms=wall_ms,
            outcome="acked",
        )
        if outcome.subtasks:
            self._event(
                "task_decompose",
                message_id=renewed.message_id,
                task_id=meta["task_id"],
                parent_task_id=meta["parent_task_id"],
                dependencies=list(meta["dependencies"]),
                fence=updated.fence,
                revision=updated.revision,
                attempt=updated.attempt,
                lease_until_ms=renewed.lease_until_ms,
                wall_ms=wall_ms,
                outcome="decomposed",
                subtasks=[
                    {
                        "task_id": subtask.task_id,
                        "recipient": subtask.recipient,
                        "dependencies": list(subtask.dependencies),
                        "message_id": task_message_id(subtask.task_id),
                    }
                    for subtask in outcome.subtasks
                ],
            )
        for record in outgoing_records:
            outgoing = record["message"]
            fields: dict[str, Any] = {
                "message_id": outgoing.message_id,
                "task_id": record["task_id"],
                "parent_task_id": record["parent_task_id"],
                "dependencies": list(record["dependencies"]),
                "fence": updated.fence,
                "revision": updated.revision,
                "attempt": updated.attempt,
                "lease_until_ms": renewed.lease_until_ms,
                "recipient": outgoing.recipient,
                "wall_ms": wall_ms,
                "outcome": "enqueued",
                "kind": record["kind"],
                "source_message_id": renewed.message_id,
            }
            if record["attach_artifact"] and artifact_ref is not None:
                fields["artifact_digest"] = artifact_ref.digest
            self._event("message_send", **fields)

        report_id = None
        for record in outgoing_records:
            if record["kind"] == "report":
                report_id = record["message"].message_id
                break
        return WorkerTurn(
            status="acked",
            message_id=renewed.message_id,
            task_id=meta["task_id"],
            kind=meta["kind"],
            fence=updated.fence,
            revision=updated.revision,
            artifact_digest=artifact_ref.digest if artifact_ref is not None else None,
            report_message_id=report_id,
            outgoing_message_ids=tuple(
                record["message"].message_id for record in outgoing_records
            ),
            outcome=outcome.outcome,
        )

    def _build_outgoing(
        self,
        meta: dict[str, Any],
        envelope: Envelope,
        outcome: HandlerOutcome,
        artifact_ref: ArtifactRef | None,
        source_message_id: str,
    ) -> list[dict[str, Any]]:
        next_hop = envelope.hop + 1
        if next_hop >= MAX_HOP:
            raise ProtocolError("hop limit reached")
        records: list[dict[str, Any]] = []
        draft_index = 0

        def make_record(
            *,
            kind: str,
            recipient: str,
            task_id: str,
            parent_task_id: str | None,
            dependencies: Iterable[str],
            objective: str,
            payload: dict[str, Any],
            depth: int,
            report_text: str = "",
            attach_artifact: bool = False,
            message_id: str,
        ) -> dict[str, Any]:
            text = build_swarm_text(
                kind=kind,
                task_id=task_id,
                objective=objective,
                parent_task_id=parent_task_id,
                dependencies=dependencies,
                payload=payload,
                depth=depth,
                mode=self.mode,
                report_text=report_text,
                created_by=self.agent_id,
                source_agent=self.agent_id,
            )
            outgoing_envelope = Envelope(
                text=text,
                artifact=artifact_ref if attach_artifact else None,
                hop=next_hop,
            )
            outgoing = OutgoingMessage(
                recipient=recipient,
                body=outgoing_envelope.to_body(),
                message_id=message_id,
                sender=self.agent_id,
            )
            return {
                "kind": kind,
                "message": outgoing,
                "task_id": task_id,
                "parent_task_id": parent_task_id,
                "dependencies": tuple(dependencies),
                "attach_artifact": attach_artifact,
            }

        for subtask in outcome.subtasks:
            if not isinstance(subtask, Subtask):
                raise TypeError("subtask entries must be Subtask")
            msg_id = task_message_id(subtask.task_id)
            records.append(
                make_record(
                    kind="task",
                    recipient=subtask.recipient,
                    task_id=subtask.task_id,
                    parent_task_id=meta["task_id"],
                    dependencies=subtask.dependencies,
                    objective=subtask.objective,
                    payload=subtask.payload,
                    depth=(
                        subtask.depth
                        if subtask.depth is not None
                        else int(meta["depth"]) + 1
                    ),
                    attach_artifact=subtask.attach_artifact
                    and artifact_ref is not None,
                    message_id=msg_id,
                )
            )
        for draft in outcome.messages:
            if not isinstance(draft, MessageDraft):
                raise TypeError("message entries must be MessageDraft")
            task_id = draft.task_id or meta["task_id"]
            text = build_swarm_text(
                kind="message",
                task_id=task_id,
                objective=draft.text,
                parent_task_id=meta["task_id"],
                dependencies=(),
                payload=draft.payload,
                depth=int(meta["depth"]),
                mode=self.mode,
                created_by=self.agent_id,
                source_agent=self.agent_id,
            )
            msg_id = outgoing_message_id(
                source_message_id,
                draft_index,
                draft.recipient,
                "message",
                task_id,
                text,
            )
            draft_index += 1
            records.append(
                make_record(
                    kind="message",
                    recipient=draft.recipient,
                    task_id=task_id,
                    parent_task_id=meta["task_id"],
                    dependencies=(),
                    objective=draft.text,
                    payload=draft.payload,
                    depth=int(meta["depth"]),
                    attach_artifact=draft.attach_artifact
                    and artifact_ref is not None,
                    message_id=msg_id,
                )
            )
        if (
            meta["kind"] == "task"
            and outcome.emit_report
            and (outcome.report_text or artifact_ref is not None)
        ):
            records.append(
                make_record(
                    kind="report",
                    recipient=self.collector_id,
                    task_id=meta["task_id"],
                    parent_task_id=meta["parent_task_id"],
                    dependencies=meta["dependencies"],
                    objective="",
                    payload={},
                    depth=int(meta["depth"]),
                    report_text=outcome.report_text,
                    attach_artifact=artifact_ref is not None,
                    message_id=report_message_id(meta["task_id"]),
                )
            )
        return records


def publish_task(
    mailbox: Mailbox,
    *,
    task_id: str,
    recipient: str,
    objective: str,
    sender: str = "controller",
    parent_task_id: str | None = None,
    dependencies: Iterable[str] = (),
    payload: dict[str, Any] | None = None,
    depth: int = 0,
    mode: str = "static",
    kind: str = "task",
    report_text: str = "",
    created_by: str = "controller",
    events_path: str | os.PathLike[str] | None = None,
) -> Message:
    """Publish one typed Mansio task/message and log an ``enqueue`` event."""
    dep_list = list(dependencies)
    text = build_swarm_text(
        kind=kind,
        task_id=task_id,
        objective=objective,
        parent_task_id=parent_task_id,
        dependencies=dep_list,
        payload=payload,
        depth=depth,
        mode=mode,
        report_text=report_text,
        created_by=created_by,
        source_agent=created_by,
    )
    envelope = Envelope(text=text, hop=0)
    if kind == "task":
        message_id = task_message_id(task_id)
    else:
        message_id = outgoing_message_id(
            f"controller:{task_id}", 0, recipient, kind, task_id, text
        )
    message = mailbox.enqueue(
        recipient,
        envelope.to_body(),
        sender=sender,
        message_id=message_id,
    )
    append_event(
        events_path,
        event_record(
            "enqueue",
            agent_id=sender,
            owner="controller",
            message_id=message.id,
            task_id=task_id,
            parent_task_id=parent_task_id,
            dependencies=dep_list,
            fence=message.fence,
            revision=message.revision,
            attempt=message.attempt,
            recipient=recipient,
            outcome="enqueued",
            kind=kind,
            mode=mode,
        ),
    )
    return message


def collect_reports(
    db_path: str | os.PathLike[str],
    cas_root: str | os.PathLike[str],
    *,
    collector_id: str = "collector",
    caller: str | None = None,
) -> dict[str, Any]:
    """Read report messages and resolve their artifacts through LocalCas."""
    cas = LocalCas(cas_root)
    caller_id = caller or collector_id
    with Mailbox(db_path) as mailbox:
        messages = mailbox.list_messages()
    tasks: dict[str, dict[str, Any]] = {}
    reports: list[dict[str, Any]] = []
    pending_non_report: list[dict[str, Any]] = []
    parse_errors: list[dict[str, Any]] = []
    for message in messages:
        try:
            envelope = Envelope.from_body(message.body)
            meta = parse_swarm_text(envelope.text)
        except (EnvelopeError, ProtocolError) as exc:
            parse_errors.append(
                {"message_id": message.id, "error": f"{type(exc).__name__}: {exc}"}
            )
            continue
        if meta["kind"] == "task":
            parsed_result = None
            if message.result:
                try:
                    value = json.loads(message.result)
                    if isinstance(value, dict):
                        parsed_result = value
                except ValueError:
                    parsed_result = None
            tasks[meta["task_id"]] = {
                "task_id": meta["task_id"],
                "message_id": message.id,
                "recipient": message.recipient,
                "sender": message.sender,
                "status": message.status,
                "parent_task_id": meta["parent_task_id"],
                "dependencies": list(meta["dependencies"]),
                "created_by": meta.get("created_by"),
                "result": parsed_result,
            }
        elif meta["kind"] == "report" and message.recipient == collector_id:
            artifact_info: dict[str, Any] = {
                "artifact_digest": None,
                "artifact_size": None,
                "artifact_content": None,
                "artifact_json": None,
                "artifact_error": None,
            }
            if envelope.artifact is not None:
                artifact_info["artifact_digest"] = envelope.artifact.digest
                artifact_info["artifact_size"] = envelope.artifact.size
                try:
                    content = cas.resolve(envelope.artifact, caller_id)
                except Exception as exc:  # noqa: BLE001
                    artifact_info["artifact_error"] = f"{type(exc).__name__}: {exc}"
                else:
                    try:
                        text_content = content.decode("utf-8")
                    except UnicodeDecodeError:
                        # Valid non-UTF-8 artifacts are resolved and hashed, but
                        # have no text/JSON view; this is not an artifact error.
                        text_content = None
                    artifact_info["artifact_content"] = text_content
                    if text_content is not None:
                        try:
                            parsed_artifact = json.loads(text_content)
                            if isinstance(parsed_artifact, (dict, list)):
                                artifact_info["artifact_json"] = parsed_artifact
                        except ValueError:
                            pass
            reports.append(
                {
                    "message_id": message.id,
                    "recipient": message.recipient,
                    "sender": message.sender,
                    "status": message.status,
                    "task_id": meta["task_id"],
                    "parent_task_id": meta["parent_task_id"],
                    "dependencies": list(meta["dependencies"]),
                    "report_text": meta["report_text"],
                    **artifact_info,
                }
            )
        elif message.status in ("pending", "claimed") and message.recipient != collector_id:
            pending_non_report.append(
                {
                    "message_id": message.id,
                    "recipient": message.recipient,
                    "status": message.status,
                    "kind": meta["kind"],
                    "task_id": meta["task_id"],
                }
            )
    unacked_tasks = sorted(
        task_id for task_id, task in tasks.items() if task["status"] != "acked"
    )
    artifact_errors = [
        {"message_id": report["message_id"], "error": report["artifact_error"]}
        for report in reports
        if report["artifact_error"] is not None
    ]
    return {
        "collector_id": collector_id,
        "report_count": len(reports),
        "reports": reports,
        "task_count": len(tasks),
        "tasks": [tasks[key] for key in sorted(tasks)],
        "unacked_task_ids": unacked_tasks,
        "pending_non_report_messages": pending_non_report,
        "artifact_errors": artifact_errors,
        "parse_errors": parse_errors,
        "ok": not unacked_tasks
        and not pending_non_report
        and not artifact_errors
        and not parse_errors
        and len(reports) > 0,
    }


__all__ = [
    "SwarmWorker",
    "WorkerTurn",
    "collect_reports",
    "publish_task",
]
