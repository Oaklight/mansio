"""The wire-result base and the message object serializer."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, ClassVar

from mansio_core.types import (
    ACLEntry,
    ChannelMeta,
    ClaimResult,
    Message,
    Namespace,
    Subscription,
    UserPresence,
)

_OPTIONAL_MESSAGE_FIELDS = ("parent_id", "thread_id", "intent")


def message_to_dict(message: Message) -> dict[str, Any]:
    """Serialize a message to its wire object.

    ``metadata`` is always present (``null`` when unset); optional string
    fields are omitted when unset, matching the pre-existing wire bodies.
    """
    data: dict[str, Any] = {
        "id": message.id,
        "channel": message.channel,
        "sender": message.sender,
        "msg_type": message.msg_type,
        "payload": message.payload,
        "timestamp": message.timestamp,
        "metadata": message.metadata,
    }
    for field in _OPTIONAL_MESSAGE_FIELDS:
        value = getattr(message, field)
        if value is not None:
            data[field] = value
    return data


def _wire_value(value: Any) -> Any:
    """Convert a nested value to its JSON form."""
    if isinstance(value, WireResult):
        return value.to_dict()
    if isinstance(value, Message):
        return message_to_dict(value)
    if isinstance(value, ClaimResult):
        data: dict[str, Any] = {
            "message": message_to_dict(value.message),
            "status": value.status,
            "claimed_by": value.claimed_by,
            "claimed_at": value.claimed_at,
        }
        if value.lease_until is not None:
            data["lease_until"] = value.lease_until
        if value.acked_at is not None:
            data["acked_at"] = value.acked_at
        return data
    if isinstance(value, ChannelMeta):
        data = {
            "name": value.name,
            "owner": value.owner,
            "visibility": value.visibility,
            "created_at": value.created_at,
            "type": value.type,
            "delivery": value.delivery,
            "access": value.access,
            "namespace": value.namespace,
        }
        if value.retention is not None:
            data["retention"] = value.retention.to_dict()
        return data
    if isinstance(value, Namespace):
        data = {
            "name": value.name,
            "template": value.template,
            "owner": value.owner,
            "account_id": value.account_id,
            "created_at": value.created_at,
            "allowed_types": list(value.allowed_types),
            "default_streams": [stream for stream, _ in value.default_streams],
        }
        if value.retention is not None:
            data["retention"] = value.retention.to_dict()
        return data
    if isinstance(value, Subscription):
        return {
            "id": value.id,
            "user_id": value.user_id,
            "session_id": value.session_id,
            "stream": value.stream,
            "mode": value.mode,
            "filter": value.filter,
            "cursor": value.cursor,
            "created_at": value.created_at,
            "updated_at": value.updated_at,
        }
    if isinstance(value, UserPresence):
        data = {
            "user_id": value.user_id,
            "status": value.status,
            "last_seen": value.last_seen,
            "metadata": value.metadata,
        }
        # A user-level presence row has no session; omitting the key keeps
        # the pre-session wire shape for every existing caller.
        if value.session_id:
            data["session_id"] = value.session_id
        return data
    if isinstance(value, ACLEntry):
        return {
            "channel": value.channel,
            "user_id": value.user_id,
            "permission": value.permission,
            "granted_at": value.granted_at,
            "granted_by": value.granted_by,
        }
    from mansio_core.contracts.streams import StreamInfo

    if isinstance(value, StreamInfo):
        return value.to_dict()
    if isinstance(value, list):
        return [_wire_value(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class WireResult:
    """Base for response documents.

    ``to_dict`` walks the fields in declaration order, which is the wire
    order, and converts nested contract values.  ``_omit_none`` names the
    optional fields that are left out of the document when unset.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset()

    def to_dict(self) -> dict[str, Any]:
        document: dict[str, Any] = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if value is None and item.name in self._omit_none:
                continue
            document[item.name] = _wire_value(value)
        return document
