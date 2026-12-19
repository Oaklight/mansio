"""Channel listing, creation, deletion, and registry lookup contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mansio_core.contracts.base import WireResult
from mansio_core.types import ChannelMeta, RetentionPolicy


@dataclass(frozen=True, slots=True)
class ChannelsRequest:
    """Query parameters of ``GET /v1/channels``."""

    detail: bool = False
    include_system: bool = False


@dataclass(frozen=True, slots=True)
class ChannelsResult(WireResult):
    """Response of ``GET /v1/channels``.

    ``channels`` is a list of names when ``detail`` is false and a list of
    channel detail objects when it is true.
    """

    channels: list[Any]


@dataclass(frozen=True, slots=True)
class ChannelCreateRequest:
    """Body of ``POST /v1/channels``."""

    name: str
    owner: str | None = None
    visibility: str = "public"
    type: str = "log"
    retention: RetentionPolicy | None = None


@dataclass(frozen=True, slots=True)
class ChannelResult(WireResult):
    """Response carrying one channel's metadata."""

    channel: ChannelMeta


@dataclass(frozen=True, slots=True)
class DeleteChannelResult(WireResult):
    """Response of ``DELETE /v1/channels/<channel>``."""

    deleted: int
    channel: str


@dataclass(frozen=True, slots=True)
class RegistryLookupRequest:
    """Query parameters of ``GET /v1/registry/lookup``."""

    user_id: str


@dataclass(frozen=True, slots=True)
class RegistryLookupResult(WireResult):
    """Response of ``GET /v1/registry/lookup``."""

    found: bool
    user_id: str
