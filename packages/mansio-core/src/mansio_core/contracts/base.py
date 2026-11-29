"""Serializer base shared by every wire result."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, ClassVar

from mansio_core.types import ACLEntry, ChannelMeta, ClaimResult, Message, UserPresence


def _wire_value(value: Any) -> Any:
    """Convert a nested value to its JSON form."""
    # Imported here: `sse` imports `ContractError` from `errors`, which imports
    # this module, so a module-level import would close the cycle.
    from mansio_core.contracts.sse import message_to_dict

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
        return data
    if isinstance(value, ChannelMeta):
        return {
            "name": value.name,
            "owner": value.owner,
            "visibility": value.visibility,
            "created_at": value.created_at,
        }
    if isinstance(value, UserPresence):
        return {
            "user_id": value.user_id,
            "status": value.status,
            "last_seen": value.last_seen,
            "metadata": value.metadata,
        }
    if isinstance(value, ACLEntry):
        return {
            "channel": value.channel,
            "user_id": value.user_id,
            "permission": value.permission,
            "granted_at": value.granted_at,
            "granted_by": value.granted_by,
        }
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
