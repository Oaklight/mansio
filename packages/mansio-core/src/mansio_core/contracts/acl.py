"""Channel ACL read and mutation contracts."""

from __future__ import annotations

from dataclasses import dataclass

from mansio_core.contracts.base import WireResult
from mansio_core.types import ACLEntry


@dataclass(frozen=True, slots=True)
class ACLResult(WireResult):
    """Response of ``GET /v1/channels/<channel>/acl``."""

    acl: list[ACLEntry]


@dataclass(frozen=True, slots=True)
class ACLEntrySpec:
    """One requested ACL entry, before timestamps and grantor are added."""

    user_id: str
    permission: str = "read"


@dataclass(frozen=True, slots=True)
class ACLSetRequest:
    """Body of ``PUT /v1/channels/<channel>/acl``."""

    entries: list[ACLEntrySpec]


@dataclass(frozen=True, slots=True)
class ACLSetResult(WireResult):
    """Response of ``PUT /v1/channels/<channel>/acl``."""

    status: str = "ok"
    count: int = 0


@dataclass(frozen=True, slots=True)
class ACLAddRequest:
    """Body of ``POST /v1/channels/<channel>/acl``."""

    user_id: str
    permission: str = "read"


@dataclass(frozen=True, slots=True)
class ACLAddEntry(WireResult):
    """The entry echoed by ``POST /v1/channels/<channel>/acl``."""

    channel: str
    user_id: str
    permission: str


@dataclass(frozen=True, slots=True)
class ACLAddResult(WireResult):
    """Response of ``POST /v1/channels/<channel>/acl``."""

    status: str = "ok"
    entry: ACLAddEntry | None = None


@dataclass(frozen=True, slots=True)
class ACLRemoveResult(WireResult):
    """Response of ``DELETE /v1/channels/<channel>/acl/<user_id>``."""

    status: str = "ok"
