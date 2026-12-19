"""Typed runtime message envelope for Mansio v1 workers.

The mailbox stores an opaque body string.  Workers use this small, versioned
JSON object as that body so control fields (hop count, causal revision,
artifact reference) are typed and validated instead of parsed from free text.
Free text lives only in ``text`` and carries no authority.

Unknown fields, missing fields, wrong types, out-of-range hop counts, and
oversized payloads are rejected.  The envelope is a wire convention owned by
the runtime layer; it does not change the mailbox schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping

from mansio_v1.artifacts import ArtifactContractError, ArtifactRef

ENVELOPE_SCHEMA_VERSION = 1
MAX_TEXT_CHARS = 16_384
MAX_HOP = 64
_MAX_REVISES_CHARS = 256

_ENVELOPE_FIELDS = frozenset(
    {"schema_version", "text", "artifact", "hop", "revises", "retracts"}
)


class EnvelopeError(ValueError):
    """The message body is not a valid runtime envelope."""


def _require_str(value: object, field: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise EnvelopeError(f"'{field}' must be a string")
    if not allow_empty and not value:
        raise EnvelopeError(f"'{field}' must be non-empty")
    if len(value) > MAX_TEXT_CHARS and field == "text":
        raise EnvelopeError(f"'text' exceeds {MAX_TEXT_CHARS} characters")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise EnvelopeError(f"'{field}' must not contain control characters")
    return value


@dataclass(frozen=True, slots=True)
class Envelope:
    """One runtime message body with validated control fields."""

    text: str
    artifact: ArtifactRef | None = None
    hop: int = 0
    revises: str | None = None
    retracts: bool = False
    schema_version: int = ENVELOPE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or self.schema_version != ENVELOPE_SCHEMA_VERSION
        ):
            raise EnvelopeError(
                f"'schema_version' must be {ENVELOPE_SCHEMA_VERSION}"
            )
        if not isinstance(self.text, str):
            raise EnvelopeError("'text' must be a string")
        if len(self.text) > MAX_TEXT_CHARS:
            raise EnvelopeError(f"'text' exceeds {MAX_TEXT_CHARS} characters")
        if self.artifact is not None and not isinstance(self.artifact, ArtifactRef):
            raise EnvelopeError("'artifact' must be an ArtifactRef or None")
        if isinstance(self.hop, bool) or not isinstance(self.hop, int):
            raise EnvelopeError("'hop' must be an integer")
        if not 0 <= self.hop < MAX_HOP:
            raise EnvelopeError(f"'hop' must be in [0, {MAX_HOP})")
        if self.revises is not None:
            _require_str(self.revises, "revises", allow_empty=False)
            if len(self.revises) > _MAX_REVISES_CHARS:
                raise EnvelopeError(
                    f"'revises' exceeds {_MAX_REVISES_CHARS} characters"
                )
        if not isinstance(self.retracts, bool):
            raise EnvelopeError("'retracts' must be a boolean")
        if self.retracts and self.revises is None:
            raise EnvelopeError("a retraction requires 'revises'")
        if self.retracts and not self.text:
            raise EnvelopeError("a retraction requires non-empty 'text'")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "text": self.text,
            "artifact": self.artifact.to_dict() if self.artifact is not None else None,
            "hop": self.hop,
            "revises": self.revises,
            "retracts": self.retracts,
        }

    def to_body(self) -> str:
        return json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    def next_hop(self) -> int:
        if self.hop + 1 >= MAX_HOP:
            raise EnvelopeError("hop limit reached")
        return self.hop + 1

    @classmethod
    def from_dict(cls, value: object) -> Envelope:
        if not isinstance(value, Mapping):
            raise EnvelopeError("runtime envelope must be a JSON object")
        keys = set(value)
        if any(not isinstance(key, str) for key in keys):
            raise EnvelopeError("runtime envelope field names must be strings")
        unknown = sorted(keys - _ENVELOPE_FIELDS)
        if unknown:
            raise EnvelopeError(
                "runtime envelope has unknown field(s): " + ", ".join(unknown)
            )
        missing = sorted(_ENVELOPE_FIELDS - keys)
        if missing:
            raise EnvelopeError(
                "runtime envelope is missing field(s): " + ", ".join(missing)
            )
        raw_artifact = value["artifact"]
        if raw_artifact is None:
            artifact: ArtifactRef | None = None
        else:
            try:
                artifact = ArtifactRef.from_dict(raw_artifact)
            except ArtifactContractError as exc:
                raise EnvelopeError(f"invalid 'artifact': {exc}") from exc
        text = value["text"]
        if not isinstance(text, str):
            raise EnvelopeError("'text' must be a string")
        return cls(
            text=text,
            artifact=artifact,
            hop=value["hop"],  # type: ignore[arg-type]
            revises=value["revises"],  # type: ignore[arg-type]
            retracts=value["retracts"],  # type: ignore[arg-type]
            schema_version=value["schema_version"],  # type: ignore[arg-type]
        )

    @classmethod
    def from_body(cls, body: str) -> Envelope:
        try:
            data = json.loads(body)
        except (TypeError, ValueError) as exc:
            raise EnvelopeError("runtime envelope is not valid JSON") from exc
        return cls.from_dict(data)


__all__ = [
    "ENVELOPE_SCHEMA_VERSION",
    "MAX_HOP",
    "MAX_TEXT_CHARS",
    "Envelope",
    "EnvelopeError",
]
