"""Minimal artifact reference contract and local CAS for Mansio v1.

A reference is a small immutable JSON object that names content by SHA-256
digest and byte size, describes its media type and URI, records the producer
and the task/base revision it was produced from, and never carries content
bytes.

Publication (:func:`publish_reference`, :meth:`LocalCas.publish`) hashes real
content and constructs a validated :class:`ArtifactRef`; callers never supply
a trusted digest or size claim. Consumption (:func:`verify_content`,
:meth:`ArtifactRef.from_dict`, :meth:`LocalCas.resolve`) parses a reference and
checks content against its digest and size. Missing and tampered content raise
distinct errors.

``LocalCas`` is an optional minimal local store: write-once digest-named
objects under one directory, plus a small SQLite catalog for publication,
access, lease, and garbage-collection lifecycle state. The catalog uses the
shared v1 database init/schema manager in :mod:`mansio_v1.db`, so it can share
one database file with the mailbox core in PR #587. There is no remote fetch,
server, or background worker.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mansio_v1.db import connect, secure_database_files

ARTIFACT_SCHEMA_VERSION = 1
"""The only artifact reference schema version accepted."""

ARTIFACT_DB_SCHEMA_VERSION = 1
"""Schema version of the local CAS catalog tables."""

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
_MEDIA_TYPE_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+\Z")
_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s\x00-\x1f\x7f]+\Z")
_CAS_URI_PREFIX = "cas://sha256/"
_CAS_DIRECTORY_MODE = 0o700
_OBJECT_FILE_MODE = 0o400
_STAGING_FILE_MODE = 0o600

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

_ARTIFACT_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE artifact_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE artifact_refs (
        ref_key TEXT PRIMARY KEY,
        digest TEXT NOT NULL,
        size INTEGER NOT NULL,
        media_type TEXT NOT NULL,
        uri TEXT NOT NULL,
        producer TEXT NOT NULL,
        task TEXT NOT NULL,
        base_revision TEXT NOT NULL,
        ref_json TEXT NOT NULL,
        readers_json TEXT NOT NULL,
        published_at_ms INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_artifact_refs_digest ON artifact_refs(digest)",
    """
    CREATE TABLE artifact_leases (
        lease_id TEXT PRIMARY KEY,
        ref_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        holder TEXT NOT NULL,
        expires_at_ms INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_artifact_leases_digest ON artifact_leases(digest)",
    "CREATE INDEX idx_artifact_leases_expires ON artifact_leases(expires_at_ms)",
)

_REQUIRED_REF_COLUMNS = frozenset(
    {
        "ref_key",
        "digest",
        "size",
        "media_type",
        "uri",
        "producer",
        "task",
        "base_revision",
        "ref_json",
        "readers_json",
        "published_at_ms",
    }
)
_REQUIRED_LEASE_COLUMNS = frozenset(
    {"lease_id", "ref_key", "digest", "holder", "expires_at_ms"}
)

class ArtifactError(Exception):
    """Base error for artifact contract operations."""


class ArtifactSchemaError(ArtifactError):
    """The SQLite catalog schema cannot be used safely."""


class ArtifactSchemaVersionError(ArtifactSchemaError):
    """The catalog schema version is not the version this code supports."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"unsupported artifact schema version: expected {expected}, actual {actual}"
        )


class ArtifactSchemaMismatchError(ArtifactSchemaError):
    """The catalog tables or metadata are missing or structurally invalid."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"artifact schema mismatch: {reason}")


class ArtifactContractError(ArtifactError, ValueError):
    """An artifact reference or metadata value violates the contract."""


class ArtifactNotFoundError(ArtifactError):
    """Referenced content is not published or is not available."""


class ArtifactUnauthorizedError(ArtifactError):
    """The caller is not allowed to perform this artifact operation."""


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


def _default_clock_ms() -> int:
    return time.time_ns() // 1_000_000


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
    """Fsync a directory entry; failures propagate to the caller."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_directory(
    path: Path, *, mode: int = _CAS_DIRECTORY_MODE, tighten: bool = False
) -> None:
    """Create *path* and missing parents privately, fsyncing created entries.

    Newly created directories are forced to *mode* regardless of umask. When
    *tighten* is true, an already existing *path* is also chmod-ed to *mode*
    (used for CAS-owned directories only, never arbitrary parent directories).
    """
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory, mode)
            created = True
        except FileExistsError:
            created = False
        os.chmod(directory, mode)
        if created:
            _fsync_directory(directory.parent)
    if tighten and path.exists():
        os.chmod(path, mode)


def _tighten_file_mode(path: Path, mode: int) -> None:
    if stat.S_IMODE(path.stat().st_mode) != mode:
        os.chmod(path, mode)


def _normalize_readers(readers: Iterable[str]) -> tuple[str, ...]:
    if isinstance(readers, (str, bytes)):
        raise ArtifactContractError("'readers' must be an iterable of user ids, not a string")
    normalized: set[str] = set()
    try:
        iterator = iter(readers)
    except TypeError as exc:
        raise ArtifactContractError("'readers' must be an iterable of user ids") from exc
    for reader in iterator:
        _validate_label(reader, "readers", _MAX_PRODUCER_CHARS)
        normalized.add(reader)
    return tuple(sorted(normalized))


def _require_caller(caller: object) -> str:
    return _validate_label(caller, "caller", _MAX_PRODUCER_CHARS)


def _mtime_ms(path: Path) -> int:
    return path.stat().st_mtime_ns // 1_000_000


@dataclass(frozen=True, slots=True)
class GcReport:
    """Counts from one :meth:`LocalCas.gc` pass."""

    removed_objects: int = 0
    removed_temp_files: int = 0
    skipped_leased: int = 0


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _read_artifact_schema_version(conn: sqlite3.Connection) -> int:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(artifact_meta)")}
    if not {"key", "value"} <= columns:
        raise ArtifactSchemaMismatchError("artifact_meta has unexpected columns")
    row = conn.execute(
        "SELECT value FROM artifact_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        raise ArtifactSchemaMismatchError("artifact_meta is missing schema_version")
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        raise ArtifactSchemaMismatchError(
            f"invalid artifact schema_version {row['value']!r}"
        ) from None


def _validate_artifact_tables(conn: sqlite3.Connection) -> None:
    ref_columns = {row[1] for row in conn.execute("PRAGMA table_info(artifact_refs)")}
    missing_refs = _REQUIRED_REF_COLUMNS - ref_columns
    if missing_refs:
        raise ArtifactSchemaMismatchError(
            "artifact_refs is missing columns: " + ", ".join(sorted(missing_refs))
        )
    lease_columns = {row[1] for row in conn.execute("PRAGMA table_info(artifact_leases)")}
    missing_leases = _REQUIRED_LEASE_COLUMNS - lease_columns
    if missing_leases:
        raise ArtifactSchemaMismatchError(
            "artifact_leases is missing columns: " + ", ".join(sorted(missing_leases))
        )


class LocalCas:
    """Minimal local content-addressed store with access and lifecycle state.

    Objects are write-once and digest-named under ``<root>/objects/sha256/``.
    Publication stages a temp file under ``<root>/tmp/``, fsyncs it, sets mode
    0444, hard-links it into place, and fsyncs the object directory before the
    SQLite catalog transaction commits the reference. Concurrent publishers
    converge on one complete object; an existing object is verified and never
    overwritten.

    The SQLite catalog (``<root>/artifacts.db`` by default, or an explicit
    ``db_path`` that can be shared with the mailbox database) records who may
    publish, read, unpublish, and garbage-collect each reference. Callers must
    present an identity: the producer owns the reference, and optional
    ``readers`` may resolve it.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        db_path: str | os.PathLike[str] | None = None,
        clock: Any | None = None,
        lease_ms: int = 60_000,
    ) -> None:
        if isinstance(lease_ms, bool) or not isinstance(lease_ms, int) or lease_ms <= 0:
            raise ValueError("lease_ms must be a positive integer")
        self.root = Path(root)
        self.objects_dir = self.root / "objects" / "sha256"
        self.tmp_dir = self.root / "tmp"
        self.db_path = Path(db_path) if db_path is not None else self.root / "artifacts.db"
        if str(self.db_path) == ":memory:":
            raise ValueError("LocalCas requires a file-backed catalog database")
        self._clock = clock or _default_clock_ms
        self.lease_ms = lease_ms

        _ensure_directory(self.db_path.parent)
        conn = connect(self.db_path)
        try:
            self._init_schema(conn)
        finally:
            conn.close()
        secure_database_files(self.db_path)
        _fsync_directory(self.db_path.parent)
        _ensure_directory(self.root, tighten=True)
        _ensure_directory(self.root / "objects", tighten=True)
        _ensure_directory(self.objects_dir, tighten=True)
        for directory in (self.root, self.root / "objects", self.objects_dir):
            os.chmod(directory, _CAS_DIRECTORY_MODE)
        _ensure_directory(self.tmp_dir, tighten=True)
        if self.objects_dir.is_dir():
            for shard in self.objects_dir.iterdir():
                if shard.is_dir() and not shard.is_symlink():
                    os.chmod(shard, _CAS_DIRECTORY_MODE)

    @staticmethod
    def uri_for(digest: str) -> str:
        """Return the canonical CAS URI for *digest*."""
        _validate_digest(digest)
        return _CAS_URI_PREFIX + digest.removeprefix("sha256:")

    def object_path(self, digest: str) -> Path:
        """Return the object path for a valid digest."""
        _validate_digest(digest)
        hexdigest = digest.removeprefix("sha256:")
        return self.objects_dir / hexdigest[:2] / hexdigest

    def _now(self) -> int:
        now = self._clock()
        if not isinstance(now, int) or isinstance(now, bool):
            raise TypeError("clock must return int milliseconds")
        return now

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _tx(self, conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        """Create or validate the namespaced artifact schema atomically.

        Never reads or writes ``PRAGMA user_version``: that header belongs to
        the whole database file and may be owned by another v1 component. The
        catalog version lives in ``artifact_meta`` under ``schema_version``.
        Existing artifact tables without valid metadata are rejected instead
        of being adopted, downgraded, or overwritten.
        """
        with self._tx(conn):
            has_meta = _table_exists(conn, "artifact_meta")
            has_refs = _table_exists(conn, "artifact_refs")
            has_leases = _table_exists(conn, "artifact_leases")
            if has_meta:
                version = _read_artifact_schema_version(conn)
                if version != ARTIFACT_DB_SCHEMA_VERSION:
                    raise ArtifactSchemaVersionError(
                        ARTIFACT_DB_SCHEMA_VERSION, version
                    )
                if not has_refs or not has_leases:
                    raise ArtifactSchemaMismatchError(
                        "artifact_meta exists but catalog tables are missing"
                    )
                _validate_artifact_tables(conn)
                return
            if has_refs or has_leases:
                raise ArtifactSchemaMismatchError(
                    "artifact tables exist without artifact_meta"
                )
            for statement in _ARTIFACT_SCHEMA_DDL:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO artifact_meta (key, value) VALUES ('schema_version', ?)",
                (str(ARTIFACT_DB_SCHEMA_VERSION),),
            )

    # -- object storage --------------------------------------------------

    def _verify_object(self, ref: ArtifactRef) -> None:
        path = self.object_path(ref.digest)
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(
                f"artifact object not found: {ref.digest}"
            ) from exc
        _tighten_file_mode(path, _OBJECT_FILE_MODE)
        verify_content(ref, raw)

    def _store_object(self, ref: ArtifactRef, raw: bytes) -> None:
        path = self.object_path(ref.digest)
        parent = path.parent
        _ensure_directory(parent, tighten=True)
        try:
            self._verify_object(ref)
            return
        except ArtifactNotFoundError:
            pass

        fd, tmp_name = tempfile.mkstemp(dir=self.tmp_dir, prefix="stage-")
        tmp_path = Path(tmp_name)
        primary_error: BaseException | None = None
        try:
            try:
                with os.fdopen(fd, "wb") as handle:
                    os.fchmod(handle.fileno(), _STAGING_FILE_MODE)
                    handle.write(raw)
                    handle.flush()
                    os.fchmod(handle.fileno(), _OBJECT_FILE_MODE)
                    os.fsync(handle.fileno())
            except BaseException as exc:
                primary_error = exc
                raise
            try:
                os.link(tmp_path, path)
            except FileExistsError:
                pass
            self._verify_object(ref)
            _fsync_directory(parent)
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                    _fsync_directory(self.tmp_dir)
                except OSError:
                    if primary_error is None:
                        raise

    # -- publication / consumption / lifecycle ---------------------------

    def publish(
        self,
        content: bytes | bytearray | memoryview,
        *,
        media_type: str,
        producer: str,
        task: str,
        base_revision: str,
        readers: Iterable[str] = (),
    ) -> ArtifactRef:
        """Store *content* and record the reference and its access list.

        Publishing the same reference with the same access list is idempotent.
        Publishing it with different readers raises ``ArtifactContractError``.
        """
        raw = _require_bytes(content)
        reader_tuple = _normalize_readers(readers)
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
        ref_json = ref.to_json()
        readers_json = json.dumps(list(reader_tuple), separators=(",", ":"))
        with self._connection() as conn:
            with self._tx(conn):
                existing = conn.execute(
                    "SELECT ref_json, readers_json FROM artifact_refs WHERE ref_key = ?",
                    (ref.key(),),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["ref_json"] != ref_json
                        or existing["readers_json"] != readers_json
                    ):
                        raise ArtifactContractError(
                            "artifact reference is already published with different "
                            "access or metadata"
                        )
                    self._verify_object(ref)
                    return ref
                self._store_object(ref, raw)
                conn.execute(
                    "INSERT INTO artifact_refs ("
                    "ref_key, digest, size, media_type, uri, producer, task, "
                    "base_revision, ref_json, readers_json, published_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ref.key(),
                        ref.digest,
                        ref.size,
                        ref.media_type,
                        ref.uri,
                        ref.producer,
                        ref.task,
                        ref.base_revision,
                        ref_json,
                        readers_json,
                        self._now(),
                    ),
                )
        return ref

    def _check_access(self, row: sqlite3.Row, caller: str, ref: ArtifactRef) -> None:
        if row["ref_json"] != ref.to_json():
            raise ArtifactContractError("catalog record does not match the reference")
        readers = json.loads(row["readers_json"])
        if caller != row["producer"] and caller not in readers:
            raise ArtifactUnauthorizedError(
                f"caller {caller!r} is not allowed to read artifact {ref.digest}"
            )

    def resolve(self, ref: ArtifactRef, caller: str, *, lease_ms: int | None = None) -> bytes:
        """Authorize *caller*, read and verify content, and return its bytes.

        A short-lived catalog lease protects the object from garbage collection
        while it is being read. Leases left by a crashed process expire after
        ``lease_ms``.
        """
        if not isinstance(ref, ArtifactRef):
            raise TypeError("ref must be an ArtifactRef")
        caller = _require_caller(caller)
        duration = self.lease_ms if lease_ms is None else lease_ms
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            raise ValueError("lease_ms must be a positive integer")
        if ref.uri != self.uri_for(ref.digest):
            raise ArtifactContractError(
                "reference URI does not match its digest for this CAS"
            )
        lease_id = uuid.uuid4().hex
        with self._connection() as conn:
            with self._tx(conn):
                row = conn.execute(
                    "SELECT * FROM artifact_refs WHERE ref_key = ?", (ref.key(),)
                ).fetchone()
                if row is None:
                    raise ArtifactNotFoundError(
                        f"artifact reference is not published: {ref.key()}"
                    )
                self._check_access(row, caller, ref)
                conn.execute(
                    "INSERT INTO artifact_leases "
                    "(lease_id, ref_key, digest, holder, expires_at_ms) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (lease_id, ref.key(), row["digest"], caller, self._now() + duration),
                )
        try:
            path = self.object_path(ref.digest)
            try:
                raw = path.read_bytes()
            except FileNotFoundError as exc:
                raise ArtifactNotFoundError(
                    f"artifact object not found: {ref.digest}"
                ) from exc
            _tighten_file_mode(path, _OBJECT_FILE_MODE)
            verify_content(ref, raw)
            return raw
        finally:
            with self._connection() as conn:
                with self._tx(conn):
                    conn.execute(
                        "DELETE FROM artifact_leases WHERE lease_id = ?", (lease_id,)
                    )

    def unpublish(self, ref: ArtifactRef, caller: str) -> None:
        """Remove the reference from the catalog; only its producer may do this.

        Object bytes stay on disk until :meth:`gc` reclaims unreferenced
        objects, so active reader leases remain protected.
        """
        if not isinstance(ref, ArtifactRef):
            raise TypeError("ref must be an ArtifactRef")
        caller = _require_caller(caller)
        with self._connection() as conn:
            with self._tx(conn):
                row = conn.execute(
                    "SELECT ref_json, producer FROM artifact_refs WHERE ref_key = ?",
                    (ref.key(),),
                ).fetchone()
                if row is None:
                    raise ArtifactNotFoundError(
                        f"artifact reference is not published: {ref.key()}"
                    )
                if row["ref_json"] != ref.to_json():
                    raise ArtifactContractError("catalog record does not match the reference")
                if caller != row["producer"]:
                    raise ArtifactUnauthorizedError(
                        f"caller {caller!r} cannot unpublish artifact {ref.key()}"
                    )
                conn.execute(
                    "DELETE FROM artifact_refs WHERE ref_key = ?", (ref.key(),)
                )

    def gc(self, *, grace_ms: int = 0) -> GcReport:
        """Reclaim unreferenced objects and stale staging files.

        Expired leases are dropped first. Objects still referenced by any
        catalog record or protected by an active lease are kept. Staging files
        are removed only when their modification time is older than ``grace_ms``.
        """
        if isinstance(grace_ms, bool) or not isinstance(grace_ms, int) or grace_ms < 0:
            raise ValueError("grace_ms must be a non-negative integer")
        removed_objects = 0
        removed_temp = 0
        skipped_leased = 0
        with self._connection() as conn:
            with self._tx(conn):
                now = self._now()
                conn.execute(
                    "DELETE FROM artifact_leases WHERE expires_at_ms <= ?", (now,)
                )
                leased = {
                    row["digest"]
                    for row in conn.execute("SELECT DISTINCT digest FROM artifact_leases")
                }
                reachable = {
                    row["digest"]
                    for row in conn.execute("SELECT DISTINCT digest FROM artifact_refs")
                }
                cutoff_ms = now - grace_ms
                changed_dirs: set[Path] = set()
                if self.objects_dir.is_dir():
                    for prefix_dir in sorted(self.objects_dir.iterdir()):
                        if not prefix_dir.is_dir():
                            continue
                        for path in sorted(prefix_dir.iterdir()):
                            if not path.is_file():
                                continue
                            name = path.name
                            if len(name) != 64 or any(
                                char not in "0123456789abcdef" for char in name
                            ):
                                continue
                            digest = "sha256:" + name
                            if digest in reachable:
                                continue
                            if digest in leased:
                                skipped_leased += 1
                                continue
                            if _mtime_ms(path) > cutoff_ms:
                                continue
                            path.unlink()
                            changed_dirs.add(prefix_dir)
                            removed_objects += 1
                for directory in sorted(changed_dirs):
                    _fsync_directory(directory)

                if self.tmp_dir.is_dir():
                    tmp_changed = False
                    for path in sorted(self.tmp_dir.iterdir()):
                        if not path.is_file() or not path.name.startswith("stage-"):
                            continue
                        if _mtime_ms(path) > cutoff_ms:
                            continue
                        path.unlink()
                        tmp_changed = True
                        removed_temp += 1
                    if tmp_changed:
                        _fsync_directory(self.tmp_dir)
        return GcReport(
            removed_objects=removed_objects,
            removed_temp_files=removed_temp,
            skipped_leased=skipped_leased,
        )
