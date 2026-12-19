"""Mansio v1 minimal core package (under development)."""

from mansio_v1.artifacts import (
    ARTIFACT_DB_SCHEMA_VERSION,
    ARTIFACT_SCHEMA_VERSION,
    ArtifactContractError,
    ArtifactError,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactRef,
    ArtifactSchemaError,
    ArtifactSchemaMismatchError,
    ArtifactSchemaVersionError,
    ArtifactUnauthorizedError,
    GcReport,
    LocalCas,
    compute_digest,
    publish_reference,
    verify_content,
)
from mansio_v1.db import connect, secure_database_files

__all__ = [
    "ARTIFACT_DB_SCHEMA_VERSION",
    "ARTIFACT_SCHEMA_VERSION",
    "ArtifactContractError",
    "ArtifactError",
    "ArtifactIntegrityError",
    "ArtifactNotFoundError",
    "ArtifactRef",
    "ArtifactSchemaError",
    "ArtifactSchemaMismatchError",
    "ArtifactSchemaVersionError",
    "ArtifactUnauthorizedError",
    "GcReport",
    "LocalCas",
    "compute_digest",
    "connect",
    "publish_reference",
    "secure_database_files",
    "verify_content",
]

# PR #594 owns mansio_v1.mailbox. Re-export Mailbox at the package top level
# whenever that submodule is present so the combined tree supports
# ``from mansio_v1 import Mailbox, ArtifactRef, LocalCas``.
try:
    from mansio_v1.mailbox import Mailbox as Mailbox
except ModuleNotFoundError as exc:
    if exc.name != "mansio_v1.mailbox":
        raise
else:
    __all__.append("Mailbox")
