"""Build and publish ``resource.*`` envelopes.

The server is the authority for resource-envelope validation
(``mansio.operations.validation``).  This module mirrors the documented field
names and construction rules so a caller can build a valid envelope before it
reaches the wire.  It never imports the server package: only ``mansio_core``
types are used.

A request is published through :meth:`MansioClient.resource_request` (channel)
or :meth:`MansioClient.resource_request_dm` (direct message).  A manager builds
and publishes a result through :meth:`MansioClient.resource_manager`; the
terminal publisher stores the highest published attempt per ``(requester,
job_id)`` per manager instance and replies to the request's directed DM when it
carried a ``reply_to`` echo.  The request methods default an omitted
``params``/``params_ref`` to ``params={}``.

The guard is deliberately per-manager-instance, not process-wide or durable:
callers must keep a single publisher per job.  A second manager instance,
another process, or a restart is outside the guard, and the hub remains the
authority for cross-process terminal ownership.

The shared vocabulary and limits live in ``mansio_core.contracts.resources``
so the builder and the server validator cannot drift.

The server binds a ``USER`` caller's ``requester`` to that user.  A manager
publishing a result for a different requester must therefore use a privileged
token (for example a supertoken); the builder mirrors the field names but does
not bypass that identity rule.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from mansio_core.contracts import (
    MAX_METADATA_BYTES,
    REQUEST_STATUSES,
    RESOURCE_CORRELATION_MAX_CHARS,
    RESOURCE_JOB_ID_MAX_CHARS,
    RESOURCE_JOB_ID_RE,
    RESOURCE_JSON_MAX_BYTES,
    RESOURCE_MSG_TYPE,
    RESOURCE_REQUEST_MSG_ID_RE,
    RESOURCE_TERMINAL_STATUSES,
    RESOURCE_VALUES,
    RESULT_STATUSES,
)
from mansio_core.types import Message, is_valid_session_id, is_valid_user_id

if TYPE_CHECKING:
    from mansio_client._state import ClientState

# Kept as module-level aliases for callers that imported them from here.
TERMINAL_STATUSES = RESOURCE_TERMINAL_STATUSES
CORRELATION_MAX_CHARS = RESOURCE_CORRELATION_MAX_CHARS

_RESOURCE_KIND_REQUEST = "resource.request"
_RESOURCE_KIND_RESULT = "resource.result"
_REQUEST_MSG_ID_RE = RESOURCE_REQUEST_MSG_ID_RE


class ResourceEnvelopeError(ValueError):
    """Raised when a resource envelope cannot be built client-side."""


class ResourceWaitTimeout(TimeoutError):
    """Raised when no matching terminal result arrives before *timeout*."""

    def __init__(
        self,
        *,
        request_msg_id: str,
        requester: str,
        timeout: float,
        job_id: str | None = None,
    ) -> None:
        target = (
            f"job_id={job_id!r}" if job_id is not None else f"request_msg_id={request_msg_id!r}"
        )
        super().__init__(
            f"no terminal resource.result for {target} (requester={requester!r}) "
            f"within {timeout:g}s"
        )
        self.request_msg_id = request_msg_id
        self.requester = requester
        self.timeout = timeout
        self.job_id = job_id


def _non_empty_string(field: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResourceEnvelopeError(f"{field} must be a non-empty string")
    return value


def _bounded_string(field: str, value: object) -> str:
    text = _non_empty_string(field, value)
    if len(text.encode("utf-8")) > RESOURCE_JSON_MAX_BYTES:
        raise ResourceEnvelopeError(f"{field} exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit")
    return text


def _job_id(value: object) -> str:
    text = _non_empty_string("job_id", value)
    if RESOURCE_JOB_ID_RE.fullmatch(text) is None:
        raise ResourceEnvelopeError(
            f"job_id must be 1-{RESOURCE_JOB_ID_MAX_CHARS} characters of [A-Za-z0-9._-]"
        )
    return text


def _check_total_metadata_size(metadata: dict) -> None:
    """Reject metadata over the server's serialized parse cap."""
    try:
        encoded = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ResourceEnvelopeError("metadata must be JSON-serializable") from exc
    if len(encoded) > MAX_METADATA_BYTES:
        raise ResourceEnvelopeError(f"metadata exceeds the {MAX_METADATA_BYTES}-byte wire limit")


def _correlation(value: object) -> str:
    text = _non_empty_string("correlation", value)
    if len(text) > CORRELATION_MAX_CHARS:
        raise ResourceEnvelopeError(
            f"correlation exceeds the {CORRELATION_MAX_CHARS}-character limit"
        )
    return text


def _json_object(field: str, value: object) -> dict:
    if not isinstance(value, dict):
        raise ResourceEnvelopeError(f"{field} must be a JSON object")
    try:
        encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ResourceEnvelopeError(f"{field} must be JSON-serializable") from exc
    if len(encoded) > RESOURCE_JSON_MAX_BYTES:
        raise ResourceEnvelopeError(f"{field} exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit")
    return value


def _user_id(field: str, value: object) -> str:
    text = _non_empty_string(field, value)
    if not is_valid_user_id(text):
        raise ResourceEnvelopeError(f"{field} must be a valid user id")
    return text


def _resource(value: object) -> str:
    text = _non_empty_string("resource", value)
    if text not in RESOURCE_VALUES:
        allowed = ", ".join(RESOURCE_VALUES)
        raise ResourceEnvelopeError(f"resource must be one of: {allowed}")
    return text


def _status(value: object, allowed: tuple[str, ...]) -> str:
    text = _non_empty_string("status", value)
    if text not in allowed:
        allowed_text = ", ".join(allowed)
        raise ResourceEnvelopeError(f"status must be one of: {allowed_text}")
    return text


def _non_negative_int(field: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResourceEnvelopeError(f"{field} must be a non-negative integer")
    return value


def _request_msg_id(value: object) -> str:
    text = _non_empty_string("request_msg_id", value)
    if _REQUEST_MSG_ID_RE.fullmatch(text) is None:
        raise ResourceEnvelopeError("request_msg_id must be a message UUID")
    return text


def _directed_dm(sender: str, recipient: str, session_id: str) -> str:
    sender = _user_id("sender", sender)
    recipient = _user_id("recipient", recipient)
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        raise ResourceEnvelopeError("session_id must be a valid session id")
    return f"dm:{sender}:{recipient}:{session_id}"


def _parse_directed_dm(channel: object) -> tuple[str, str, str] | None:
    if not isinstance(channel, str):
        return None
    parts = channel.split(":")
    if len(parts) != 4 or parts[0] != "dm":
        return None
    _, first, second, session = parts
    if not is_valid_user_id(first) or not is_valid_user_id(second):
        return None
    if not is_valid_session_id(session):
        return None
    return first, second, session


def _check_reply_session(reply_channel: str, *, user_id: str, session_id: str | None) -> None:
    """Reject a directed reply channel scoped to another requester session."""
    parsed = _parse_directed_dm(reply_channel)
    if parsed is None:
        return
    _first, second, target_session = parsed
    if second == user_id and session_id != target_session:
        raise ResourceEnvelopeError(
            "directed reply channel is scoped to a different requester session"
        )


def _checked_reply_to(
    reply_to: object | None,
    *,
    kind: str,
    sender: str,
    requester: str,
    status: str,
) -> str | None:
    if reply_to is None:
        if kind == _RESOURCE_KIND_REQUEST and status == "requested":
            raise ResourceEnvelopeError("a requested resource requires reply_to")
        return None
    parsed = _parse_directed_dm(reply_to)
    if parsed is None:
        raise ResourceEnvelopeError("reply_to must be a directed DM channel")
    first, second, _session = parsed
    if kind == _RESOURCE_KIND_REQUEST:
        if second != sender:
            raise ResourceEnvelopeError("reply_to must target the sender on a request")
    elif first != sender or second != requester:
        raise ResourceEnvelopeError("reply_to echo must be the hub-to-requester DM")
    return str(reply_to)


def build_request(
    *,
    job_id: object,
    requester: object,
    resource: object,
    status: object = "requested",
    reply_to: object | None = None,
    params: dict | None = None,
    params_ref: object | None = None,
    correlation: object | None = None,
) -> dict:
    """Build a ``resource.request`` metadata mapping.

    Args:
        job_id: Requester-generated idempotency key.
        requester: Requesting user id; the mixin uses the client's own id.
        resource: ``tool``, ``board``, or ``hpc``.
        status: ``requested`` (default) or ``cancel``.
        reply_to: Directed DM the result should go to. Required for
            ``requested``; optional for ``cancel``.
        params: Inline JSON object (exactly one of *params*/*params_ref*
            when ``status=requested``).
        params_ref: Opaque reference for large parameters.
        correlation: Optional workflow/batch id.

    Returns:
        The request metadata mapping.

    Raises:
        ResourceEnvelopeError: If a field is missing or violates its type,
            size, status, or participant rule.
    """
    requester_text = _user_id("requester", requester)
    status_text = _status(status, REQUEST_STATUSES)
    metadata: dict = {
        "kind": _RESOURCE_KIND_REQUEST,
        "schema_version": 1,
        "job_id": _job_id(job_id),
        "requester": requester_text,
        "resource": _resource(resource),
        "status": status_text,
    }

    if status_text == "requested":
        if (params is None) == (params_ref is None):
            raise ResourceEnvelopeError(
                "requested requests require exactly one of params or params_ref"
            )
        if params is not None:
            metadata["params"] = _json_object("params", params)
        else:
            metadata["params_ref"] = _bounded_string("params_ref", params_ref)
    elif params is not None or params_ref is not None:
        raise ResourceEnvelopeError("cancel requests forbid params and params_ref")

    checked_reply_to = _checked_reply_to(
        reply_to,
        kind=_RESOURCE_KIND_REQUEST,
        sender=requester_text,
        requester=requester_text,
        status=status_text,
    )
    if checked_reply_to is not None:
        metadata["reply_to"] = checked_reply_to
    if correlation is not None:
        metadata["correlation"] = _correlation(correlation)
    _check_total_metadata_size(metadata)
    return metadata


def _add_attempt_fields(
    metadata: dict,
    *,
    status: str,
    resource: str,
    attempt: object | None,
    manager_job_id: object | None,
) -> None:
    has_attempt = attempt is not None
    has_manager = manager_job_id is not None
    if has_attempt != has_manager:
        raise ResourceEnvelopeError("attempt and manager_job_id must travel together")
    if has_attempt:
        metadata["attempt"] = _non_negative_int("attempt", attempt)
        metadata["manager_job_id"] = _bounded_string("manager_job_id", manager_job_id)
    if status == "running" and not has_attempt:
        raise ResourceEnvelopeError("a running result requires attempt and manager_job_id")
    if resource == "hpc" and not has_attempt:
        raise ResourceEnvelopeError("an hpc result requires attempt and manager_job_id")


def _add_result_fields(
    metadata: dict,
    *,
    status: str,
    result: dict | None,
    result_ref: object | None,
) -> None:
    if result is not None and result_ref is not None:
        raise ResourceEnvelopeError("result and result_ref are mutually exclusive")
    if status == "running" and (result is not None or result_ref is not None):
        raise ResourceEnvelopeError("a running result forbids result and result_ref")
    if status == "succeeded" and result is None and result_ref is None:
        raise ResourceEnvelopeError("a succeeded result requires result or result_ref")
    if result is not None:
        metadata["result"] = _json_object("result", result)
    if result_ref is not None:
        metadata["result_ref"] = _bounded_string("result_ref", result_ref)


def _add_progress_fields(
    metadata: dict,
    *,
    status: str,
    progress_done: object | None,
    progress_total: object | None,
    progress_unit: object | None,
) -> None:
    values = (progress_done, progress_total, progress_unit)
    has_progress = any(value is not None for value in values)
    if has_progress and status != "running":
        raise ResourceEnvelopeError("progress fields are only allowed on a running result")
    if progress_done is not None:
        metadata["progress_done"] = _non_negative_int("progress_done", progress_done)
    if progress_total is not None:
        metadata["progress_total"] = _non_negative_int("progress_total", progress_total)
    if progress_unit is not None:
        metadata["progress_unit"] = _bounded_string("progress_unit", progress_unit)


def _add_error_field(metadata: dict, *, status: str, error: object | None) -> None:
    if error is None:
        return
    if status != "failed":
        raise ResourceEnvelopeError("error is only allowed on a failed result")
    metadata["error"] = _bounded_string("error", error)


def build_result(
    *,
    job_id: object,
    requester: object,
    resource: object,
    request_msg_id: object,
    status: object,
    sender: object | None = None,
    result: dict | None = None,
    result_ref: object | None = None,
    attempt: object | None = None,
    manager_job_id: object | None = None,
    reply_to: object | None = None,
    correlation: object | None = None,
    progress_done: object | None = None,
    progress_total: object | None = None,
    progress_unit: object | None = None,
    error: object | None = None,
) -> dict:
    """Build a ``resource.result`` metadata mapping.

    Args:
        job_id: The request's idempotency key.
        requester: The original requester's user id.
        resource: ``tool``, ``board``, or ``hpc``.
        request_msg_id: UUID of the ``resource.request`` message.
        status: ``running``, ``succeeded``, ``failed``, or ``cancelled``.
        sender: Publishing user id, used to validate a ``reply_to`` echo.
        result: Inline JSON object for a terminal result.
        result_ref: Opaque reference for a terminal result.
        attempt: Job attempt; travels with *manager_job_id*.
        manager_job_id: Job-store id; travels with *attempt*.
        reply_to: Optional echo of the directed result DM.
        correlation: Optional workflow/batch id.
        progress_done: Non-negative progress counter.
        progress_total: Non-negative progress total.
        progress_unit: Non-empty progress unit.
        error: Human-readable failure for ``status=failed``.

    Returns:
        The result metadata mapping.

    Raises:
        ResourceEnvelopeError: If a field is missing or violates its type,
            size, status, presence, or participant rule.
    """
    requester_text = _user_id("requester", requester)
    status_text = _status(status, RESULT_STATUSES)
    resource_text = _resource(resource)
    metadata: dict = {
        "kind": _RESOURCE_KIND_RESULT,
        "schema_version": 1,
        "job_id": _job_id(job_id),
        "requester": requester_text,
        "resource": resource_text,
        "status": status_text,
        "request_msg_id": _request_msg_id(request_msg_id),
    }
    _add_attempt_fields(
        metadata,
        status=status_text,
        resource=resource_text,
        attempt=attempt,
        manager_job_id=manager_job_id,
    )
    _add_result_fields(metadata, status=status_text, result=result, result_ref=result_ref)
    _add_progress_fields(
        metadata,
        status=status_text,
        progress_done=progress_done,
        progress_total=progress_total,
        progress_unit=progress_unit,
    )
    _add_error_field(metadata, status=status_text, error=error)
    if reply_to is not None:
        if sender is None:
            raise ResourceEnvelopeError("sender is required when reply_to is set")
        metadata["reply_to"] = _checked_reply_to(
            reply_to,
            kind=_RESOURCE_KIND_RESULT,
            sender=_user_id("sender", sender),
            requester=requester_text,
            status=status_text,
        )
    if correlation is not None:
        metadata["correlation"] = _correlation(correlation)
    _check_total_metadata_size(metadata)
    return metadata


def validate_result(metadata: object, *, sender: object | None = None) -> dict:
    """Validate an incoming ``resource.result`` mapping and return it unchanged.

    This reuses the builder rules, which mirror the server validator, so a
    waited result cannot carry an envelope the server would have rejected.
    Unknown keys are preserved by the caller.
    """
    if not isinstance(metadata, dict):
        raise ResourceEnvelopeError("resource.result metadata must be a JSON object")
    if metadata.get("kind") != _RESOURCE_KIND_RESULT:
        raise ResourceEnvelopeError("metadata.kind must be 'resource.result'")
    if metadata.get("schema_version") != 1:
        raise ResourceEnvelopeError("resource.result requires schema_version=1")
    if metadata.get("params") is not None or metadata.get("params_ref") is not None:
        raise ResourceEnvelopeError("resource.result forbids params and params_ref")
    build_result(
        job_id=metadata.get("job_id"),
        requester=metadata.get("requester"),
        resource=metadata.get("resource"),
        request_msg_id=metadata.get("request_msg_id"),
        status=metadata.get("status"),
        sender=sender,
        result=cast("dict | None", metadata.get("result")),
        result_ref=metadata.get("result_ref"),
        attempt=metadata.get("attempt"),
        manager_job_id=metadata.get("manager_job_id"),
        reply_to=metadata.get("reply_to"),
        correlation=metadata.get("correlation"),
        progress_done=metadata.get("progress_done"),
        progress_total=metadata.get("progress_total"),
        progress_unit=metadata.get("progress_unit"),
        error=metadata.get("error"),
    )
    return metadata


def _terminal_result_metadata(
    message: Message,
    *,
    reply_channel: str,
    request_id: str,
    requester: str,
    job_id: str | None,
    sender: str | None,
) -> dict | None:
    """Return the matching terminal result metadata, else ``None``."""
    metadata = message.metadata
    if not isinstance(metadata, dict):
        return None
    if message.channel != reply_channel:
        return None
    if metadata.get("kind") != _RESOURCE_KIND_RESULT:
        return None
    if metadata.get("request_msg_id") != request_id:
        return None
    if metadata.get("requester") != requester:
        return None
    if job_id is not None and metadata.get("job_id") != job_id:
        return None
    if sender is not None and message.sender != sender:
        return None
    if metadata.get("status") not in TERMINAL_STATUSES:
        return None
    return metadata


def _finite_number(field: str, value: object, *, allow_zero: bool) -> float:
    """Return a finite number, enforcing the requested zero boundary."""
    kind = "non-negative" if allow_zero else "positive"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a {kind} finite number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field} must be a {kind} finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a {kind} finite number")
    if number < 0 or (not allow_zero and number == 0):
        raise ValueError(f"{field} must be a {kind} finite number")
    return number


def _wait_options(
    *,
    reply_channel: object,
    requester: object,
    job_id: object,
    expected_sender: object,
    after: object,
    timeout: object,
    poll_interval: object,
    limit: object,
    user_id: str,
    session_id: str | None,
) -> tuple[str, str | None, str | None, float, float, int]:
    """Validate and normalize the options shared by wait and its wrappers."""
    requester_text = _user_id("requester", user_id if requester is None else requester)
    if not isinstance(reply_channel, str) or not reply_channel.strip():
        raise ResourceEnvelopeError("reply_channel must be a non-empty string")
    timeout_value = _finite_number("timeout", timeout, allow_zero=True)
    poll_interval_value = _finite_number("poll_interval", poll_interval, allow_zero=False)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive integer")
    if after is not None and (not isinstance(after, str) or not after.strip()):
        raise ValueError("after must be a non-empty string or None")
    job_key = _job_id(job_id) if job_id is not None else None
    sender_filter = (
        _user_id("expected_sender", expected_sender) if expected_sender is not None else None
    )
    _check_reply_session(reply_channel, user_id=user_id, session_id=session_id)
    return (
        requester_text,
        job_key,
        sender_filter,
        timeout_value,
        poll_interval_value,
        limit,
    )


def _latest_message_id(client: ClientState, channel: str) -> str | None:
    """Return the current newest message id without advancing any cursor."""
    messages = client.channel_read(channel, limit=1, order="newest")
    return messages[0].id if messages else None


class ResourceManager:
    """Manager-side result builder and single-publisher guard.

    One manager instance keeps ``(requester, job_id)`` with the highest attempt
    it has published: a higher attempt wins, and an equal or lower attempt is
    ignored, so each attempt produces at most one terminal.  The guard is
    per-manager instance (and thread-safe within it), not process-wide or
    durable; a second manager instance, another process, or a restart is
    outside it.  Callers must keep a single terminal publisher per job; the hub
    remains the authority for cross-process ownership.
    """

    def __init__(self, client: ClientState) -> None:
        self._client = client
        self._terminal_lock = threading.Lock()
        self._sent_terminals: dict[tuple[str, str], int] = {}

    def build_result(
        self,
        *,
        job_id: object,
        requester: object,
        resource: object,
        request_msg_id: object,
        status: object,
        result: dict | None = None,
        result_ref: object | None = None,
        attempt: object | None = None,
        manager_job_id: object | None = None,
        reply_to: object | None = None,
        correlation: object | None = None,
        progress_done: object | None = None,
        progress_total: object | None = None,
        progress_unit: object | None = None,
        error: object | None = None,
    ) -> dict:
        """Build a result with this manager client's user as the sender."""
        return build_result(
            job_id=job_id,
            requester=requester,
            resource=resource,
            request_msg_id=request_msg_id,
            status=status,
            sender=self._client._user_id,
            result=result,
            result_ref=result_ref,
            attempt=attempt,
            manager_job_id=manager_job_id,
            reply_to=reply_to,
            correlation=correlation,
            progress_done=progress_done,
            progress_total=progress_total,
            progress_unit=progress_unit,
            error=error,
        )

    def _destination(self, metadata: Mapping[str, object], channel: str | None) -> str:
        reply_to = metadata.get("reply_to")
        if reply_to is not None:
            if _parse_directed_dm(reply_to) is None:
                raise ResourceEnvelopeError("reply_to must be a directed DM channel")
            return str(reply_to)
        if channel is None:
            raise ResourceEnvelopeError("channel is required when a result has no reply_to echo")
        return channel

    def publish(
        self,
        metadata: Mapping[str, object],
        *,
        channel: str | None = None,
        content: str | None = None,
    ) -> str:
        """Publish one result envelope, preferring its ``reply_to`` DM."""
        destination = self._destination(metadata, channel)
        status = metadata.get("status", "")
        body = content if content is not None else f"resource result {status}"
        return self._client.channel_send(
            destination,
            body,
            msg_type=RESOURCE_MSG_TYPE,
            metadata=dict(metadata),
        )

    def publish_terminal(
        self,
        metadata: Mapping[str, object],
        *,
        channel: str | None = None,
        content: str | None = None,
    ) -> str | None:
        """Publish the highest-attempt terminal once per manager instance.

        Returns ``None`` for an equal or lower attempt than one already
        published.
        """
        status = metadata.get("status")
        if status not in TERMINAL_STATUSES:
            raise ResourceEnvelopeError("publish_terminal requires a terminal status")
        requester = metadata.get("requester")
        job_id = metadata.get("job_id")
        if not isinstance(requester, str) or not isinstance(job_id, str):
            raise ResourceEnvelopeError("result metadata requires requester and job_id")
        raw_attempt = metadata.get("attempt")
        attempt = _non_negative_int("attempt", 0 if raw_attempt is None else raw_attempt)
        key = (requester, job_id)
        with self._terminal_lock:
            previous = self._sent_terminals.get(key)
            if previous is not None and attempt <= previous:
                return None
            message_id = self.publish(metadata, channel=channel, content=content)
            self._sent_terminals[key] = attempt
            return message_id

    def wait_for_result(
        self,
        request_msg_id: object,
        *,
        reply_channel: str,
        requester: str | None = None,
        job_id: str | None = None,
        expected_sender: str | None = None,
        after: str | None = None,
        timeout: float = 30.0,
        poll_interval: float = 0.25,
        limit: int = 100,
    ) -> dict:
        """Wait for the terminal ``resource.result`` matching a request.

        The read uses a local cursor via ``channel_read`` and never advances
        the client's persisted poll cursor, so unrelated messages stay
        available to later reads and polls. Non-matching and non-terminal
        results are ignored; the returned mapping is validated with
        :func:`validate_result`.

        Args:
            request_msg_id: UUID of the published ``resource.request``.
            reply_channel: Channel or DM the result is published to.
            requester: Original requester; defaults to this client's user.
            job_id: Optional extra match guard.
            expected_sender: Optional expected hub sender; results from any
                other sender are ignored.
            after: Optional initial reply cursor. The request-and-wait
                helpers seed this from the reply channel before publishing.
            timeout: Finite seconds to wait; ``0`` performs one poll then
                raises.
            poll_interval: Finite positive seconds between polls.
            limit: Maximum messages fetched per poll.

        Returns:
            The validated terminal ``resource.result`` metadata mapping.

        Raises:
            ValueError: If a numeric control is invalid or non-finite.
            ResourceEnvelopeError: If the reply channel is scoped to another
                session or a matching terminal result has an invalid envelope.
            ResourceWaitTimeout: If no match arrives before *timeout*.
        """
        request_id = _request_msg_id(request_msg_id)
        (
            requester_text,
            job_key,
            sender_filter,
            timeout_value,
            poll_interval_value,
            limit_value,
        ) = _wait_options(
            reply_channel=reply_channel,
            requester=requester,
            job_id=job_id,
            expected_sender=expected_sender,
            after=after,
            timeout=timeout,
            poll_interval=poll_interval,
            limit=limit,
            user_id=self._client._user_id,
            session_id=self._client._session_id,
        )

        deadline = time.monotonic() + timeout_value
        cursor = after
        while True:
            while True:
                messages = self._client.channel_read(
                    reply_channel, limit=limit_value, after=cursor, order="oldest"
                )
                for message in messages:
                    cursor = message.id
                    metadata = _terminal_result_metadata(
                        message,
                        reply_channel=reply_channel,
                        request_id=request_id,
                        requester=requester_text,
                        job_id=job_key,
                        sender=sender_filter,
                    )
                    if metadata is not None:
                        return validate_result(metadata, sender=message.sender)
                if len(messages) < limit_value:
                    break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ResourceWaitTimeout(
                    request_msg_id=request_id,
                    requester=requester_text,
                    timeout=timeout_value,
                    job_id=job_key,
                )
            time.sleep(min(poll_interval_value, remaining))


class ResourceMixin:
    """``MansioClient`` methods for resource requests and managers."""

    _resource_manager: ResourceManager | None = None
    _resource_manager_lock = threading.Lock()

    @staticmethod
    def _request_params(status: str, params: dict | None, params_ref: object | None) -> dict | None:
        if status == "requested" and params is None and params_ref is None:
            return {}
        return params

    def _resource_reply_to(
        self: ClientState,
        reply_to: object | None,
        *,
        hub: object | None,
        session_id: str | None,
        required: bool,
    ) -> str | None:
        if reply_to is not None:
            return str(reply_to)
        if not required:
            return None
        if hub is None or session_id is None:
            raise ResourceEnvelopeError(
                "a requested resource needs reply_to, or hub plus the requester's session"
            )
        return _directed_dm(str(hub), self._user_id, session_id)

    def resource_manager(self: ClientState) -> ResourceManager:
        """Return this client's cached resource manager (one per instance)."""
        if self._resource_manager is None:
            with self._resource_manager_lock:
                if self._resource_manager is None:
                    self._resource_manager = ResourceManager(self)
        return self._resource_manager

    def resource_request(
        self: ClientState,
        channel: str,
        *,
        job_id: object,
        resource: object,
        params: dict | None = None,
        params_ref: object | None = None,
        hub: object | None = None,
        session_id: str | None = None,
        reply_to: object | None = None,
        status: object = "requested",
        correlation: object | None = None,
        content: str | None = None,
    ) -> str:
        """Publish a resource request to *channel*.

        *hub* and *session_id* build the default directed ``reply_to``; pass
        *reply_to* explicitly to override it.  A cancel may omit both.
        """
        status_text = _status(status, REQUEST_STATUSES)
        reply = self._resource_reply_to(
            reply_to,
            hub=hub,
            session_id=session_id or self._session_id,
            required=status_text == "requested",
        )
        metadata = build_request(
            job_id=job_id,
            requester=self._user_id,
            resource=resource,
            status=status_text,
            reply_to=reply,
            params=self._request_params(status_text, params, params_ref),
            params_ref=params_ref,
            correlation=correlation,
        )
        body = content if content is not None else f"resource request {job_id}"
        return self.channel_send(channel, body, msg_type=RESOURCE_MSG_TYPE, metadata=metadata)

    def resource_request_and_wait(
        self: ClientState,
        channel: str,
        *,
        job_id: object,
        resource: object,
        params: dict | None = None,
        params_ref: object | None = None,
        hub: object | None = None,
        session_id: str | None = None,
        reply_to: object | None = None,
        correlation: object | None = None,
        content: str | None = None,
        expected_sender: str | None = None,
        timeout: float = 30.0,
        poll_interval: float = 0.25,
        limit: int = 100,
    ) -> dict:
        """Publish a channel request and wait for its terminal result.

        Here ``session_id`` is the requester's own session used to build the
        default directed reply DM; it is not a session of the request channel
        or the manager. If omitted, this client's session is used, and it must
        match the session that will read the reply.

        All arguments are validated and the reply cursor is snapshotted before
        the request is published, so an invalid call sends nothing and only
        messages newer than the snapshot are paged. The read still uses
        ``channel_read`` and never advances the persisted poll cursor.
        """
        if not isinstance(channel, str) or not channel.strip():
            raise ResourceEnvelopeError("channel must be a non-empty string")
        request_session = self._session_id if session_id is None else session_id
        if request_session is not None and not is_valid_session_id(request_session):
            raise ResourceEnvelopeError("session_id must be a valid session id")
        reply_channel = self._resource_reply_to(
            reply_to, hub=hub, session_id=request_session, required=True
        )
        if reply_channel is None:
            raise ResourceEnvelopeError("a requested resource needs a reply channel")
        (
            requester_text,
            job_key,
            sender_filter,
            timeout_value,
            poll_interval_value,
            limit_value,
        ) = _wait_options(
            reply_channel=reply_channel,
            requester=self._user_id,
            job_id=job_id,
            expected_sender=expected_sender,
            after=None,
            timeout=timeout,
            poll_interval=poll_interval,
            limit=limit,
            user_id=self._user_id,
            session_id=self._session_id,
        )
        metadata = build_request(
            job_id=job_key,
            requester=requester_text,
            resource=resource,
            status="requested",
            reply_to=reply_channel,
            params=self._request_params("requested", params, params_ref),
            params_ref=params_ref,
            correlation=correlation,
        )
        reply_cursor = _latest_message_id(self, reply_channel)
        body = content if content is not None else f"resource request {job_key}"
        message_id = self.channel_send(channel, body, msg_type=RESOURCE_MSG_TYPE, metadata=metadata)
        return self.resource_manager().wait_for_result(
            message_id,
            reply_channel=reply_channel,
            requester=requester_text,
            job_id=job_key,
            expected_sender=sender_filter,
            after=reply_cursor,
            timeout=timeout_value,
            poll_interval=poll_interval_value,
            limit=limit_value,
        )

    def resource_request_dm_and_wait(
        self: ClientState,
        to_user: str,
        *,
        job_id: object,
        resource: object,
        params: dict | None = None,
        params_ref: object | None = None,
        session_id: str | None = None,
        reply_to: object | None = None,
        correlation: object | None = None,
        content: str | None = None,
        expected_sender: str | None = None,
        timeout: float = 30.0,
        poll_interval: float = 0.25,
        limit: int = 100,
    ) -> dict:
        """Publish a DM request to *to_user* and wait for its terminal result.

        Here ``session_id`` targets the recipient's session for delivery; it
        is not the requester's reply session. This differs from
        :meth:`resource_request_and_wait`, whose ``session_id`` is the
        requester session used to build the reply DM. The result always reads
        from this client's own directed reply DM.

        All arguments are validated and the reply cursor is snapshotted before
        the request is published, so an invalid call sends nothing and only
        newer messages are paged. The read never advances the persisted poll
        cursor.
        """
        to_user_text = _user_id("to_user", to_user)
        if session_id is not None and not is_valid_session_id(session_id):
            raise ResourceEnvelopeError("session_id must be a valid session id")
        reply_channel = self._resource_reply_to(
            reply_to,
            hub=to_user_text,
            session_id=self._session_id,
            required=True,
        )
        if reply_channel is None:
            raise ResourceEnvelopeError("a requested resource needs a reply channel")
        (
            requester_text,
            job_key,
            sender_filter,
            timeout_value,
            poll_interval_value,
            limit_value,
        ) = _wait_options(
            reply_channel=reply_channel,
            requester=self._user_id,
            job_id=job_id,
            expected_sender=expected_sender,
            after=None,
            timeout=timeout,
            poll_interval=poll_interval,
            limit=limit,
            user_id=self._user_id,
            session_id=self._session_id,
        )
        metadata = build_request(
            job_id=job_key,
            requester=requester_text,
            resource=resource,
            status="requested",
            reply_to=reply_channel,
            params=self._request_params("requested", params, params_ref),
            params_ref=params_ref,
            correlation=correlation,
        )
        reply_cursor = _latest_message_id(self, reply_channel)
        body = content if content is not None else f"resource request {job_key}"
        message_id = self.dm_send(
            to_user_text,
            body,
            session_id=session_id,
            msg_type=RESOURCE_MSG_TYPE,
            metadata=metadata,
        )
        return self.resource_manager().wait_for_result(
            message_id,
            reply_channel=reply_channel,
            requester=requester_text,
            job_id=job_key,
            expected_sender=sender_filter,
            after=reply_cursor,
            timeout=timeout_value,
            poll_interval=poll_interval_value,
            limit=limit_value,
        )

    def resource_request_dm(
        self: ClientState,
        to_user: str,
        *,
        job_id: object,
        resource: object,
        params: dict | None = None,
        params_ref: object | None = None,
        session_id: str | None = None,
        reply_to: object | None = None,
        status: object = "requested",
        correlation: object | None = None,
        content: str | None = None,
    ) -> str:
        """Publish a resource request by DM to *to_user*.

        *session_id* targets a session of *to_user*.  The result replies to
        this client's own session; if this client has no session, pass
        *reply_to* explicitly.
        """
        status_text = _status(status, REQUEST_STATUSES)
        reply = self._resource_reply_to(
            reply_to,
            hub=to_user,
            session_id=self._session_id,
            required=status_text == "requested",
        )
        metadata = build_request(
            job_id=job_id,
            requester=self._user_id,
            resource=resource,
            status=status_text,
            reply_to=reply,
            params=self._request_params(status_text, params, params_ref),
            params_ref=params_ref,
            correlation=correlation,
        )
        body = content if content is not None else f"resource request {job_id}"
        return self.dm_send(
            to_user,
            body,
            session_id=session_id,
            msg_type=RESOURCE_MSG_TYPE,
            metadata=metadata,
        )
