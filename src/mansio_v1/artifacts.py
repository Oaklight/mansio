"""Minimal artifact reference contract for Mansio v1.

A reference is a small immutable JSON object that names content by SHA-256
digest and byte size, describes its media type and URI, records the producer
and the task/base revision it was produced from, and never carries content
bytes.

The contract keeps publication and consumption separate:

* Publication (:func:`publish_reference`, :meth:`LocalCas.publish`) hashes
  real content and constructs a validated :class:`ArtifactRef`. Callers never
  supply a digest or size claim that is trusted.
* Consumption (:func:`verify_content`, :meth:`LocalCas.resolve`,
  :meth:`ArtifactRef.from_dict`) parses a reference and checks content
  against the reference's digest and size. Missing content and tampered
  content raise distinct errors.

``LocalCas`` is an optional minimal local filesystem store: one directory,
write-once objects, atomic publication via hard links, no remote fetch, no
GC, and no server. Anything that implements the reference contract can
replace it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ARTIFACT_SCHEMA_VERSION = 1
"""The only artifact reference schema version accepted."""

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
_MEDIA_TYPE_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+\Z")
_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s\x00-\x1f\x7f]+\Z")
_CAS_URI_PREFIX = "cas://sha256/"

_MAX_MEDIA_TYPE_CHARS = 127
_MAX_URI_CHARS = 2048
_MAX_PRODUCER_CHARS = 128
_MAX_TASK_CHARS = 256
_MAX_BASE_REVISION_CHARS = 128

_REF_FIELDS = frozenset(
    {
        "schema_version",
        "digest",
        "size",
        "media_type",
        "uri",
        "producer",
        "task",
        "base_revision",
    }
)


class ArtifactError(Exception):
    """Base error for artifact contract operations."""


class ArtifactContractError(ArtifactError, ValueError):
    """An artifact reference or metadata value violates the contract."""


class ArtifactNotFoundError(ArtifactError):
    """Referenced content is not available to the consumer."""


class ArtifactIntegrityError(ArtifactError):
    """Content does not match the reference's digest or size."""

    def __init__(
        self,
        message: str,
        *,
        expected_digest: str,
        actual_digest: str,
        expected_size: int,
        actual_size: int,
    ) -> None:
        super().__init__(message)
        self.expected_digest = expected_digest
        self.actual_digest = actual_digest
        self.expected_size = expected_size
        self.actual_size = actual_size


def _require_bytes(content: object) -> bytes:
    if not isinstance(content, (bytes, bytearray, memoryview)):
        raise TypeError("artifact content must be bytes-like")
    return bytes(content)


def compute_digest(content: bytes | bytearray | memoryview) -> str:
    """Return ``sha256:<64 lowercase hex>`` for *content*."""
    raw = _require_bytes(content)
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _validate_digest(value: object) -> str:
    if not isinstance(value, str) or _DIGEST_RE.match(value) is None:
        raise ArtifactContractError(
            "'digest' must be 'sha256:' followed by 64 lowercase hex digits"
        )
    return value


def _validate_size(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ArtifactContractError("'size' must be a non-negative integer")
    return value


def _validate_media_type(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) > _MAX_MEDIA_TYPE_CHARS
        or _MEDIA_TYPE_RE.match(value) is None
    ):
        raise ArtifactContractError("'media_type' must be a bare 'type/subtype' media type")
    return value


def _validate_uri(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) > _MAX_URI_CHARS
        or _URI_RE.match(value) is None
    ):
        raise ArtifactContractError(
            f"'uri' must be an absolute URI without whitespace or control characters "
            f"(at most {_MAX_URI_CHARS} characters)"
        )
    return value


def _validate_label(value: object, field: str, max_chars: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > max_chars
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise ArtifactContractError(
            f"'{field}' must be a non-empty string of at most {max_chars} characters "
            "without control characters"
        )
    return value


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """Immutable reference to one artifact; contains no artifact bytes."""

    digest: str
    size: int
    media_type: str
    uri: str
    producer: str
    task: str
    base_revision: str
    schema_version: int = ARTIFACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or self.schema_version != ARTIFACT_SCHEMA_VERSION
        ):
            raise ArtifactContractError(
                f"'schema_version' must be {ARTIFACT_SCHEMA_VERSION}"
            )
        _validate_digest(self.digest)
        _validate_size(self.size)
        _validate_media_type(self.media_type)
        _validate_uri(self.uri)
        _validate_label(self.producer, "producer", _MAX_PRODUCER_CHARS)
        _validate_label(self.task, "task", _MAX_TASK_CHARS)
        _validate_label(self.base_revision, "base_revision", _MAX_BASE_REVISION_CHARS)

    def to_dict(self) -> dict[str, Any]:
        """Return the wire representation; all fields are always present."""
        return {
            "schema_version": self.schema_version,
            "digest": self.digest,
            "size": self.size,
            "media_type": self.media_type,
            "uri": self.uri,
            "producer": self.producer,
            "task": self.task,
            "base_revision": self.base_revision,
        }

    def to_json(self) -> str:
        """Return canonical compact JSON with sorted keys."""
        return json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    def key(self) -> str:
        """Return the SHA-256 hex key of the canonical reference JSON."""
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, value: object) -> ArtifactRef:
        """Parse and validate a JSON object carrying a reference.

        Raises:
            ArtifactContractError: For non-objects, non-string keys, unknown or
                missing fields, or invalid field values.
        """
        if not isinstance(value, Mapping):
            raise ArtifactContractError("artifact reference must be a JSON object")
        keys = set(value)
        if any(not isinstance(key, str) for key in keys):
            raise ArtifactContractError("artifact reference field names must be strings")
        unknown = sorted(keys - _REF_FIELDS)
        if unknown:
            raise ArtifactContractError(
                f"artifact reference has unknown field(s): {', '.join(unknown)}"
            )
        missing = sorted(_REF_FIELDS - keys)
        if missing:
            raise ArtifactContractError(
                f"artifact reference is missing field(s): {', '.join(missing)}"
            )
        return cls(**{name: value[name] for name in _REF_FIELDS})

    @classmethod
    def from_json(cls, text: str) -> ArtifactRef:
        """Parse and validate canonical or non-canonical reference JSON."""
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ArtifactContractError("artifact reference is not valid JSON") from exc
        return cls.from_dict(data)


def publish_reference(
    content: bytes | bytearray | memoryview,
    *,
    media_type: str,
    uri: str,
    producer: str,
    task: str,
    base_revision: str,
) -> ArtifactRef:
    """Build a reference for *content* on the producer side.

    The digest and size are always computed from *content*.
    """
    raw = _require_bytes(content)
    return ArtifactRef(
        digest=compute_digest(raw),
        size=len(raw),
        media_type=media_type,
        uri=uri,
        producer=producer,
        task=task,
        base_revision=base_revision,
    )


def verify_content(ref: ArtifactRef, content: bytes | bytearray | memoryview) -> None:
    """Check *content* against *ref*'s digest and size on the consumer side.

    Raises:
        ArtifactIntegrityError: If size or digest differs from *ref*.
    """
    if not isinstance(ref, ArtifactRef):
        raise TypeError("ref must be an ArtifactRef")
    raw = _require_bytes(content)
    actual_digest = compute_digest(raw)
    if len(raw) != ref.size or actual_digest != ref.digest:
        raise ArtifactIntegrityError(
            "artifact content does not match reference "
            f"(expected {ref.digest}, {ref.size} bytes; "
            f"got {actual_digest}, {len(raw)} bytes)",
            expected_digest=ref.digest,
            actual_digest=actual_digest,
            expected_size=ref.size,
            actual_size=len(raw),
        )


def _fsync_directory(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class LocalCas:
    """Minimal local content-addressed store for ``cas://sha256/<hex>`` URIs.

    Objects are write-once and digest-named under ``<root>/objects/sha256/``.
    Publication stages a temp file, fsyncs it, sets mode 0444, then hard-links
    it into place, so concurrent publishers converge on one complete object.
    No remote fetch, catalog, access control, or garbage collection exists.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)

    @staticmethod
    def uri_for(digest: str) -> str:
        """Return the canonical CAS URI for *digest*."""
        _validate_digest(digest)
        return _CAS_URI_PREFIX + digest.removeprefix("sha256:")

    def object_path(self, digest: str) -> Path:
        """Return the object path for a valid digest."""
        _validate_digest(digest)
        hexdigest = digest.removeprefix("sha256:")
        return self.root / "objects" / "sha256" / hexdigest[:2] / hexdigest

    def publish(
        self,
        content: bytes | bytearray | memoryview,
        *,
        media_type: str,
        producer: str,
        task: str,
        base_revision: str,
    ) -> ArtifactRef:
        """Store *content* and return its reference.

        Raises:
            ArtifactIntegrityError: If an existing object for the same digest
                does not match the expected size and digest.
        """
        raw = _require_bytes(content)
        digest = compute_digest(raw)
        ref = ArtifactRef(
            digest=digest,
            size=len(raw),
            media_type=media_type,
            uri=self.uri_for(digest),
            producer=producer,
            task=task,
            base_revision=base_revision,
        )
        path = self.object_path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._verify_file(path, ref)
            return ref
        except ArtifactNotFoundError:
            pass

        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o444)
            try:
                os.link(tmp_path, path)
            except FileExistsError:
                pass
            self._verify_file(path, ref)
            _fsync_directory(path.parent)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
        return ref

    def resolve(self, ref: ArtifactRef) -> bytes:
        """Read and verify content for *ref* from this store.

        Raises:
            ArtifactContractError: If *ref* is not a CAS reference for its own
                digest.
            ArtifactNotFoundError: If the object is absent.
            ArtifactIntegrityError: If the stored bytes do not match *ref*.
        """
        if not isinstance(ref, ArtifactRef):
            raise TypeError("ref must be an ArtifactRef")
        if ref.uri != self.uri_for(ref.digest):
            raise ArtifactContractError(
                "reference URI does not match its digest for this CAS"
            )
        path = self.object_path(ref.digest)
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(
                f"artifact object not found: {ref.digest}"
            ) from exc
        verify_content(ref, raw)
        return raw

    def _verify_file(self, path: Path, ref: ArtifactRef) -> None:
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(
                f"artifact object not found: {ref.digest}"
            ) from exc
        verify_content(ref, raw)
