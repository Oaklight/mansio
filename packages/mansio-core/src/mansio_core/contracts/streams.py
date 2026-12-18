"""Stream registry listing contracts for ``GET /v1/streams``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mansio_core.contracts.base import WireResult
from mansio_core.types import RetentionPolicy


@dataclass(frozen=True, slots=True)
class StreamsRequest:
    """Query parameters of ``GET /v1/streams``."""

    namespace: str | None = None
    type: str | None = None


@dataclass(frozen=True, slots=True)
class StreamInfo:
    """One namespace-bound stream in the registry listing."""

    name: str
    namespace: str
    stream: str
    type: str
    delivery: str
    access: str
    visibility: str
    owner: str
    retention: RetentionPolicy | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the wire document, omitting unset retention."""
        data: dict[str, Any] = {
            "name": self.name,
            "namespace": self.namespace,
            "stream": self.stream,
            "type": self.type,
            "delivery": self.delivery,
            "access": self.access,
            "visibility": self.visibility,
            "owner": self.owner,
        }
        if self.retention is not None:
            data["retention"] = self.retention.to_dict()
        return data


@dataclass(frozen=True, slots=True)
class StreamsResult(WireResult):
    """Response of ``GET /v1/streams``."""

    streams: list[StreamInfo]
