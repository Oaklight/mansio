"""Validation rules shared by every wire adapter.

Channel naming and control-message metadata are validated here because
authorization and token-store prefix registration already do; an adapter only
maps a failure to a status.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from mansio_core.contracts import (
    RESOURCE_JOB_ID_MAX_CHARS,
    RESOURCE_JOB_ID_RE,
    RESOURCE_JSON_MAX_BYTES,
    RESOURCE_KINDS,
    RESOURCE_REQUEST_MSG_ID_RE,
    RESOURCE_STATUSES,
    RESOURCE_TERMINAL_STATUSES,
    RESOURCE_VALUES,
)
from mansio_core.types import (
    TAG_KINDS,
    TAG_SCHEMA_VERSION,
    is_valid_project_namespace_name,
    is_valid_stream_name,
    is_valid_user_id,
    split_namespace_stream,
)

from mansio.authz import (
    DM_NAME_EXPECTED,
    DM_PREFIX,
    dm_channel_error,
    dm_participants,
    dm_target_session,
)
from mansio.operations import OperationError

if TYPE_CHECKING:
    from mansio.principal import Principal
    from mansio.token_store import TokenStore

# Channel naming rules:
# - Policy streams: ``<namespace>/<stream>``; the namespace is a project
#   name, ``self:<user>`` or ``tenant:<account>``, and the stream segment is
#   lowercase letters, digits, ``.``, ``_`` and ``-``.
# - System/structural namespaces (_system:, dm:, broadcast:) are exempt from
#   the user rules and validated separately.
_RESERVED_PREFIXES = ("_system:", "dm:", "broadcast:")
# Reserved names carry generated segments: a directed DM is
# ``dm:<64>:<64>:<64>`` (197 chars), so the generic system limit is 200.
_SYSTEM_CHANNEL_RE = re.compile(r"^[\w_][\w:.-]{1,198}[\w]\Z")

# Additional fields required by a known control kind. TAG_KINDS remains the
# single source for the kind vocabulary; kinds absent here have no extra
# required field.
KIND_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "review": ("reviewer", "verdict"),
    "decision": ("verdict",),
    "resource.request": ("job_id", "status", "requester", "resource"),
    "resource.result": ("job_id", "status", "requester", "resource"),
}

# Resource messages are an envelope, not free-form metadata: unlike the other
# control kinds they cannot opt out of the v1 schema by omitting
# ``schema_version``.  Their vocabulary and limits are shared with the client
# builder through ``mansio_core.contracts`` so the two cannot drift.


def _has_value(metadata: dict, field: str) -> bool:
    """True when *field* is present in *metadata* with a non-null value."""
    return metadata.get(field) is not None


def _validate_json_object(field: str, value: object) -> None:
    """Validate an inline JSON metadata *value* under *field*."""
    if not isinstance(value, dict):
        raise OperationError("bad_request", f"'metadata.{field}' must be a JSON object")
    try:
        encoded_result = json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OperationError(
            "bad_request", f"'metadata.{field}' must be JSON-serializable"
        ) from exc
    if len(encoded_result) > RESOURCE_JSON_MAX_BYTES:
        raise OperationError(
            "bad_request",
            f"'metadata.{field}' exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit",
        )


def _validate_bounded_string(field: str, value: object) -> None:
    """Validate a non-empty bounded metadata string under *field*."""
    if not isinstance(value, str) or not value.strip():
        raise OperationError("bad_request", f"'metadata.{field}' must be a non-empty string")
    if len(value.encode("utf-8")) > RESOURCE_JSON_MAX_BYTES:
        raise OperationError(
            "bad_request",
            f"'metadata.{field}' exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit",
        )


def _validate_non_negative_int(field: str, value: object) -> None:
    """Validate a non-negative integer metadata field."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise OperationError("bad_request", f"'metadata.{field}' must be a non-negative integer")


def _validate_job_id(metadata: dict) -> None:
    """Validate the ``metadata.job_id`` charset and length."""
    job_id = metadata.get("job_id")
    if not isinstance(job_id, str) or RESOURCE_JOB_ID_RE.fullmatch(job_id) is None:
        raise OperationError(
            "bad_request",
            f"'metadata.job_id' must be 1-{RESOURCE_JOB_ID_MAX_CHARS} characters of [A-Za-z0-9._-]",
        )


def _validate_resource_status(kind: str, status: object) -> None:
    """Validate *status* against the enum for the resource *kind*."""
    allowed = RESOURCE_STATUSES[kind]
    if status not in allowed:
        allowed_text = ", ".join(sorted(allowed))
        raise OperationError(
            "bad_request",
            f"metadata.kind='{kind}' requires 'metadata.status' to be one of: {allowed_text}",
        )


def _validate_result_value(result: object) -> None:
    """Validate an inline ``metadata.result`` value."""
    _validate_json_object("result", result)


def _validate_result_ref_value(result_ref: object) -> None:
    """Validate a ``metadata.result_ref`` value."""
    _validate_bounded_string("result_ref", result_ref)


def _validate_result_presence(
    kind: str, status: object, has_result: bool, has_result_ref: bool
) -> None:
    """Validate the result presence rule for the kind and status."""
    if has_result and has_result_ref:
        raise OperationError(
            "bad_request",
            "'metadata.result' and 'metadata.result_ref' are mutually exclusive",
        )

    if kind == "resource.request":
        if has_result or has_result_ref:
            raise OperationError(
                "bad_request",
                "metadata.kind='resource.request' forbids "
                "'metadata.result' and 'metadata.result_ref'",
            )
        return

    if status not in RESOURCE_TERMINAL_STATUSES:
        if has_result or has_result_ref:
            raise OperationError(
                "bad_request",
                f"metadata.status='{status}' forbids 'metadata.result' and 'metadata.result_ref'",
            )
        return

    if status == "succeeded" and not (has_result or has_result_ref):
        raise OperationError(
            "bad_request",
            "metadata.status='succeeded' requires exactly one of "
            "'metadata.result' or 'metadata.result_ref'",
        )


def _validate_resource_enum(metadata: dict) -> str:
    """Validate and return the ``metadata.resource`` enum value."""
    resource = metadata.get("resource")
    if not isinstance(resource, str) or resource not in RESOURCE_VALUES:
        allowed = ", ".join(sorted(RESOURCE_VALUES))
        raise OperationError("bad_request", f"'metadata.resource' must be one of: {allowed}")
    return resource


def _validate_requester(
    kind: str, metadata: dict, principal: Principal | None, sender: str | None
) -> str:
    """Validate ``metadata.requester`` and bind it to the authenticated caller."""
    requester = metadata.get("requester")
    if not isinstance(requester, str) or not is_valid_user_id(requester):
        raise OperationError("bad_request", "'metadata.requester' must be a valid user id")
    if principal is not None and not principal.is_privileged and requester != principal.user_id:
        raise OperationError(
            "forbidden",
            f"Token bound to '{principal.user_id}', cannot set requester '{requester}'",
        )
    if kind == "resource.request" and requester != sender:
        raise OperationError(
            "bad_request", "'metadata.requester' must equal the sender on a request"
        )
    return requester


def _validate_request_msg_id(kind: str, metadata: dict) -> None:
    """Validate ``metadata.request_msg_id`` (result-only, UUID-shaped)."""
    request_msg_id = metadata.get("request_msg_id")
    if kind == "resource.request":
        if request_msg_id is not None:
            raise OperationError("bad_request", "'metadata.request_msg_id' is result-only")
        return
    if (
        not isinstance(request_msg_id, str)
        or RESOURCE_REQUEST_MSG_ID_RE.fullmatch(request_msg_id) is None
    ):
        raise OperationError(
            "bad_request",
            "'metadata.request_msg_id' must be the UUID of the resource request",
        )


def _validate_reply_to(
    kind: str, status: object, metadata: dict, sender: str | None, requester: str
) -> None:
    """Validate the directed-DM ``metadata.reply_to`` participant rule."""
    reply_to = metadata.get("reply_to")
    if kind == "resource.request" and status == "requested" and reply_to is None:
        raise OperationError(
            "bad_request", "metadata.status='requested' requires 'metadata.reply_to'"
        )
    if reply_to is None:
        return
    parts = dm_participants(reply_to) if isinstance(reply_to, str) else None
    if parts is None or dm_target_session(reply_to) is None:
        raise OperationError("bad_request", "'metadata.reply_to' must be a directed DM channel")
    if kind == "resource.request":
        if parts[1] != sender:
            raise OperationError(
                "bad_request", "'metadata.reply_to' must target the sender on a request"
            )
        return
    if parts[0] != sender or parts[1] != requester:
        raise OperationError(
            "bad_request", "'metadata.reply_to' echo must be the hub-to-requester DM"
        )


def _validate_attempt_fields(kind: str, status: object, resource: str, metadata: dict) -> None:
    """Validate the ``attempt`` / ``manager_job_id`` pairing rule."""
    has_attempt = _has_value(metadata, "attempt")
    has_manager = _has_value(metadata, "manager_job_id")
    if kind == "resource.request":
        if has_attempt or has_manager:
            raise OperationError(
                "bad_request",
                "metadata.kind='resource.request' forbids 'metadata.attempt' and "
                "'metadata.manager_job_id'",
            )
        return
    if has_attempt != has_manager:
        raise OperationError(
            "bad_request",
            "'metadata.attempt' and 'metadata.manager_job_id' must be present together",
        )
    if has_attempt:
        _validate_non_negative_int("attempt", metadata["attempt"])
        _validate_bounded_string("manager_job_id", metadata["manager_job_id"])
    if status == "running" and not has_attempt:
        raise OperationError(
            "bad_request",
            "metadata.status='running' requires 'metadata.attempt' and 'metadata.manager_job_id'",
        )
    if resource == "hpc" and not has_attempt:
        raise OperationError(
            "bad_request",
            "a resource='hpc' result requires 'metadata.attempt' and 'metadata.manager_job_id'",
        )


def _validate_params_fields(kind: str, status: object, metadata: dict) -> None:
    """Validate the ``params`` / ``params_ref`` XOR and size rules."""
    has_params = _has_value(metadata, "params")
    has_ref = _has_value(metadata, "params_ref")
    if kind == "resource.result":
        if has_params or has_ref:
            raise OperationError(
                "bad_request",
                "metadata.kind='resource.result' forbids 'metadata.params' and "
                "'metadata.params_ref'",
            )
        return
    if status == "cancel":
        if has_params or has_ref:
            raise OperationError(
                "bad_request",
                "metadata.status='cancel' forbids 'metadata.params' and 'metadata.params_ref'",
            )
        return
    if has_params == has_ref:
        raise OperationError(
            "bad_request",
            "metadata.status='requested' requires exactly one of 'metadata.params' "
            "or 'metadata.params_ref'",
        )
    if has_params:
        _validate_json_object("params", metadata["params"])
    else:
        _validate_bounded_string("params_ref", metadata["params_ref"])


def _validate_progress_and_error(kind: str, status: object, metadata: dict) -> None:
    """Validate ``progress_*`` and ``error`` presence, types, and sizes."""
    progress_fields = ("progress_done", "progress_total", "progress_unit")
    has_progress = any(_has_value(metadata, field) for field in progress_fields)
    if kind == "resource.request":
        if has_progress:
            raise OperationError(
                "bad_request", "metadata.kind='resource.request' forbids progress fields"
            )
        if _has_value(metadata, "error"):
            raise OperationError(
                "bad_request", "metadata.kind='resource.request' forbids 'metadata.error'"
            )
        return
    if has_progress and status != "running":
        raise OperationError(
            "bad_request", "progress fields are only allowed on metadata.status='running'"
        )
    for field in ("progress_done", "progress_total"):
        if _has_value(metadata, field):
            _validate_non_negative_int(field, metadata[field])
    if _has_value(metadata, "progress_unit"):
        _validate_bounded_string("progress_unit", metadata["progress_unit"])
    if _has_value(metadata, "error"):
        if status != "failed":
            raise OperationError(
                "bad_request", "'metadata.error' is only allowed on metadata.status='failed'"
            )
        _validate_bounded_string("error", metadata["error"])


def _validate_resource_fields(
    kind: str,
    metadata: dict,
    principal: Principal | None,
    sender: str | None,
) -> None:
    """Validate the resource-specific status, identity, and payload fields.

    ``validate_control_metadata`` has already checked ``schema_version`` and
    the required string fields (``job_id``, ``status``, ``requester``,
    ``resource``). This function owns the per-kind status vocabulary, the
    requester identity binding, the ``reply_to`` participant rule, the
    ``attempt``/``manager_job_id`` pairing, the ``params`` XOR, the
    ``progress_*``/``error`` caps, and the result presence rule that the
    generic control layer deliberately leaves to the owning kind.

    Args:
        kind: ``resource.request`` or ``resource.result``.
        metadata: The validated control metadata mapping.
        principal: The authenticated caller, or ``None`` when unavailable.
        sender: The publishing sender, or ``None`` when unavailable.

    Raises:
        OperationError: If ``status`` is not valid for the kind, or any
            resource envelope field violates its type, size, presence, or
            participant rule.
    """
    status = metadata.get("status")
    _validate_resource_status(kind, status)
    _validate_job_id(metadata)
    resource = _validate_resource_enum(metadata)
    requester = _validate_requester(kind, metadata, principal, sender)
    _validate_request_msg_id(kind, metadata)
    _validate_reply_to(kind, status, metadata, sender, requester)
    _validate_attempt_fields(kind, status, resource, metadata)
    _validate_params_fields(kind, status, metadata)
    _validate_progress_and_error(kind, status, metadata)

    has_result = metadata.get("result") is not None
    has_result_ref = metadata.get("result_ref") is not None
    if has_result:
        _validate_result_value(metadata["result"])
    if has_result_ref:
        _validate_result_ref_value(metadata["result_ref"])
    _validate_result_presence(kind, status, has_result, has_result_ref)


def invalid_dm_name(channel: str) -> bool:
    """True if *channel* uses the ``dm:`` prefix but is not a valid DM name.

    Combines the structural rule shared with the authorization predicates
    (``mansio.authz``) with the character rule of the generic system channel
    pattern, so a name accepted here can always be published to later.
    """
    return channel.startswith(DM_PREFIX) and (
        dm_channel_error(channel) is not None or not _SYSTEM_CHANNEL_RE.match(channel)
    )


def validate_control_metadata(
    metadata: dict | None,
    *,
    principal: Principal | None = None,
    sender: str | None = None,
) -> None:
    """Validate schema opt-in and required fields for a known control kind.

    Metadata without ``schema_version`` stays accepted as legacy free-form for
    ordinary control kinds; the ``resource.request`` and ``resource.result``
    envelope kinds are the exception and always require ``schema_version``.
    Unknown ``kind`` values and free-form metadata are unaffected.
    Required values must be non-empty strings. Unknown keys are preserved for
    forward compatibility; the resource envelope rules are validated by
    :func:`_validate_resource_fields`.

    Args:
        metadata: The publish metadata mapping, or ``None``.
        principal: The authenticated caller; a ``USER`` binds ``requester``.
        sender: The publishing sender, used by the resource participant rules.

    Raises:
        OperationError: If metadata is not an object, a present
            ``schema_version`` is invalid, a resource kind omits
            ``schema_version``, an opted-in control kind lacks a required
            non-empty string field, a resource requester names another user
            (``forbidden``), or a resource envelope violates any other rule.
    """
    if metadata is None:
        return
    if not isinstance(metadata, dict):
        raise OperationError("bad_request", "metadata must be a JSON object or null")

    raw_kind = metadata.get("kind")
    if not isinstance(raw_kind, str):
        return
    kind = raw_kind.strip()
    if kind not in TAG_KINDS:
        return

    version = metadata.get("schema_version")
    if version is None:
        if kind in RESOURCE_KINDS:
            raise OperationError(
                "bad_request",
                f"metadata.kind='{kind}' requires 'metadata.schema_version'={TAG_SCHEMA_VERSION}",
            )
        # Legacy control messages predate the tag schema.  They stay accepted
        # so older clients and existing producers keep working; a producer
        # opts in to the strict per-kind contract by sending schema_version.
        return
    if isinstance(version, bool) or not isinstance(version, int) or version != TAG_SCHEMA_VERSION:
        raise OperationError(
            "bad_request",
            f"'metadata.schema_version' must be {TAG_SCHEMA_VERSION} for control kind '{kind}'",
        )

    for field in KIND_REQUIRED_FIELDS.get(kind, ()):
        value = metadata.get(field)
        if not isinstance(value, str) or not value.strip():
            raise OperationError(
                "bad_request",
                f"metadata.kind='{kind}' requires a non-empty string 'metadata.{field}'",
            )

    if kind in RESOURCE_KINDS:
        _validate_resource_fields(kind, metadata, principal, sender)


def validate_channel_name(channel: str, token_store: TokenStore | None = None) -> None:
    """Raise ``OperationError`` unless *channel* is a valid name.

    The message text is the one the HTTP API has always returned; the
    adapter owns the status mapping. Policy streams must be
    ``<namespace>/<stream>``; plain names are rejected because there is no
    implicit namespace.
    """
    if invalid_dm_name(channel):
        raise OperationError("bad_request", DM_NAME_EXPECTED)

    is_reserved = any(channel.startswith(p) for p in _RESERVED_PREFIXES)

    if is_reserved:
        if not _SYSTEM_CHANNEL_RE.match(channel):
            raise OperationError("bad_request", "Invalid system channel name")
        return

    parsed = split_namespace_stream(channel)
    if parsed is not None:
        namespace, stream = parsed
        if len(channel) < 3 or len(channel) > 200:
            raise OperationError("bad_request", "Invalid stream name length")
        if not _valid_namespace_name(namespace):
            raise OperationError(
                "bad_request",
                "Namespace must be 'project:<name>', 'self:<user>' or 'tenant:<account>'",
            )
        if not is_valid_stream_name(stream):
            raise OperationError(
                "bad_request",
                "Stream name must be 1-64 chars of lowercase letters, digits, '.', '_' or '-'",
            )
        return

    # Check for custom registered prefix (channel contains colon)
    if ":" in channel:
        prefix = channel.split(":")[0]
        if token_store and token_store.is_registered_prefix(prefix):
            if len(channel) < 3 or len(channel) > 64 or channel != channel.lower():
                raise OperationError("bad_request", "Invalid prefixed channel name")
            return
        raise OperationError(
            "bad_request",
            f"Prefix '{prefix}:' is not registered. Register custom prefixes via admin panel.",
        )

    raise OperationError(
        "bad_request",
        "Channel name must be '<namespace>/<stream>'; plain names are not namespaced",
    )


def _valid_namespace_name(namespace: str) -> bool:
    """Return True for ``project:``, ``self:`` or ``tenant:`` names."""
    if namespace.startswith("project:"):
        return is_valid_project_namespace_name(namespace[len("project:") :])
    if namespace.startswith("self:"):
        return is_valid_user_id(namespace[len("self:") :])
    if namespace.startswith("tenant:"):
        account = namespace[len("tenant:") :]
        return bool(account) and account == account.lower() and ":" not in account
    return False
