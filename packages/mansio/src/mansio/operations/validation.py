"""Validation rules shared by every wire adapter.

Channel naming and control-message metadata are validated here because
authorization and token-store prefix registration already do; an adapter only
maps a failure to a status.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from mansio_core.types import TAG_KINDS, TAG_SCHEMA_VERSION

from mansio.authz import DM_NAME_EXPECTED, DM_PREFIX, dm_channel_error
from mansio.operations import OperationError

if TYPE_CHECKING:
    from mansio.token_store import TokenStore

# Channel naming rules:
# - User channels: 3-64 chars, must contain a letter, start with [a-z],
#   end with [a-z0-9], no consecutive special chars
# - System/auto channels (_system:, dm:, notebook:, memory:, broadcast:)
#   are exempt from user rules — validated separately
# User channels: no colons (reserved for system prefixes), Unicode letters OK
# End anchor [^\W_] = letters/digits (no trailing underscore)
_USER_CHANNEL_RE = re.compile(r"^(?=[^\W\d_])[\w.-]{1,63}[^\W_]\Z")
_NO_CONSECUTIVE_SPECIALS = re.compile(r"[._-]{2}")
_RESERVED_PREFIXES = ("_system:", "dm:", "notebook:", "memory:", "broadcast:")
# Reserved names carry generated segments: a directed DM is
# ``dm:<64>:<64>:<64>`` (197 chars) and a session cursor channel is longer
# still.  The generic system limit is therefore 200, not 128.
_SYSTEM_CHANNEL_RE = re.compile(r"^[\w_][\w:.-]{1,198}[\w]\Z")

# Additional fields required by a known control kind. TAG_KINDS remains the
# single source for the kind vocabulary; kinds absent here have no extra
# required field.
KIND_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "review": ("reviewer", "verdict"),
    "decision": ("verdict",),
    "resource.request": ("job_id", "status"),
    "resource.result": ("job_id", "status"),
}

# Resource messages are an envelope, not free-form metadata: unlike the other
# control kinds they cannot opt out of the v1 schema by omitting
# ``schema_version``.
_RESOURCE_KINDS = frozenset({"resource.request", "resource.result"})
_RESOURCE_STATUSES: dict[str, frozenset[str]] = {
    "resource.request": frozenset({"requested", "cancel"}),
    "resource.result": frozenset({"running", "succeeded", "failed", "cancelled"}),
}
_RESOURCE_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
RESOURCE_JSON_MAX_BYTES = 8192


def _validate_resource_status(kind: str, status: object) -> None:
    """Validate *status* against the enum for the resource *kind*."""
    allowed = _RESOURCE_STATUSES[kind]
    if status not in allowed:
        allowed_text = ", ".join(sorted(allowed))
        raise OperationError(
            "bad_request",
            f"metadata.kind='{kind}' requires 'metadata.status' to be one of: {allowed_text}",
        )


def _validate_result_value(result: object) -> None:
    """Validate an inline ``metadata.result`` value."""
    if not isinstance(result, dict):
        raise OperationError("bad_request", "'metadata.result' must be a JSON object")
    try:
        encoded_result = json.dumps(result, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OperationError("bad_request", "'metadata.result' must be JSON-serializable") from exc
    if len(encoded_result) > RESOURCE_JSON_MAX_BYTES:
        raise OperationError(
            "bad_request",
            f"'metadata.result' exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit",
        )


def _validate_result_ref_value(result_ref: object) -> None:
    """Validate a ``metadata.result_ref`` value."""
    if not isinstance(result_ref, str) or not result_ref.strip():
        raise OperationError("bad_request", "'metadata.result_ref' must be a non-empty string")
    if len(result_ref.encode("utf-8")) > RESOURCE_JSON_MAX_BYTES:
        raise OperationError(
            "bad_request",
            f"'metadata.result_ref' exceeds the {RESOURCE_JSON_MAX_BYTES}-byte limit",
        )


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

    if status not in _RESOURCE_TERMINAL_STATUSES:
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


def _validate_resource_fields(kind: str, metadata: dict) -> None:
    """Validate the resource-specific status and result fields.

    ``validate_control_metadata`` has already checked ``schema_version``,
    ``job_id``, and ``status``. This function owns the per-kind status
    vocabulary and the result rule that the generic control layer deliberately
    leaves to the owning kind.

    Args:
        kind: ``resource.request`` or ``resource.result``.
        metadata: The validated control metadata mapping.

    Raises:
        OperationError: If ``status`` is not valid for the kind, or the result
            fields violate their type, size, or presence rule.
    """
    status = metadata.get("status")
    _validate_resource_status(kind, status)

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


def validate_control_metadata(metadata: dict | None) -> None:
    """Validate schema opt-in and required fields for a known control kind.

    Metadata without ``schema_version`` stays accepted as legacy free-form for
    ordinary control kinds; the ``resource.request`` and ``resource.result``
    envelope kinds are the exception and always require ``schema_version``.
    Unknown ``kind`` values and free-form metadata are unaffected.
    Required values must be non-empty strings. Unknown keys are preserved for
    forward compatibility; the resource status vocabulary and result rule are
    validated by :func:`_validate_resource_fields`.

    Args:
        metadata: The publish metadata mapping, or ``None``.

    Raises:
        OperationError: If metadata is not an object, a present
            ``schema_version`` is invalid, a resource kind omits
            ``schema_version``, an opted-in control kind lacks a required
            non-empty string field, or a resource envelope violates its
            status/result rule.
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
        if kind in _RESOURCE_KINDS:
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

    if kind in _RESOURCE_KINDS:
        _validate_resource_fields(kind, metadata)


def validate_channel_name(channel: str, token_store: TokenStore | None = None) -> None:
    """Raise ``OperationError`` unless *channel* is a valid name.

    The message text is the one the HTTP API has always returned; the
    adapter owns the status mapping.
    """
    if invalid_dm_name(channel):
        raise OperationError("bad_request", DM_NAME_EXPECTED)

    is_reserved = any(channel.startswith(p) for p in _RESERVED_PREFIXES)

    if is_reserved:
        if not _SYSTEM_CHANNEL_RE.match(channel):
            raise OperationError("bad_request", "Invalid system channel name")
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

    # Plain user channel — no colons
    if len(channel) < 3 or not _USER_CHANNEL_RE.match(channel):
        raise OperationError(
            "bad_request",
            "Channel name must be 3-64 chars, start with letter, end with letter/digit, "
            "lowercase, no colons (use registered prefixes for namespaced channels)",
        )
    if not any(c.isalpha() for c in channel):
        raise OperationError("bad_request", "Channel name must contain at least one letter")
    if channel != channel.lower():
        raise OperationError("bad_request", "Channel name must be lowercase")
    if _NO_CONSECUTIVE_SPECIALS.search(channel):
        raise OperationError(
            "bad_request", "Channel name cannot contain consecutive special characters"
        )
