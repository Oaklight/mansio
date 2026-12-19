# Minimal artifact reference contract (v1)

Status: minimal implementation for MIGRATION.md gate 4. No server routes, no
remote object store, no CLI/MCP integration.

This is a reduction of the research prototype at `c9dd1f1` (3414 lines) to one
small stdlib module plus an optional local CAS backed by a minimal SQLite
catalog.

## Reference schema

One immutable JSON object; artifact bytes never appear in it.

```json
{
  "schema_version": 1,
  "digest": "sha256:<64 lowercase hex>",
  "size": 123,
  "media_type": "text/plain",
  "uri": "https://example.invalid/artifacts/report.txt",
  "producer": "agent-1",
  "task": "task-1",
  "base_revision": "rev-1"
}
```

All fields are required. Unknown fields are rejected. `size` is a non-negative
integer. `media_type` is a bare `type/subtype` token. `uri` is an absolute URI
without whitespace or control characters; the contract treats it as a locator
and trusts only `digest` and `size` for content integrity. `producer`, `task`,
and `base_revision` are non-empty bounded strings without control characters.

`ArtifactRef` is a frozen dataclass. `to_json()` is compact, sorted-key JSON;
`key()` is SHA-256 of that text. Any field change produces a different key.

## Publication vs consumption

- **Publication** (`publish_reference`, `LocalCas.publish`) hashes actual
  content and derives `digest` and `size`; callers cannot supply trusted
  claims.
- **Consumption** (`verify_content`, `ArtifactRef.from_dict`) parses a
  reference and checks content against it. Tampered or truncated content raises
  `ArtifactIntegrityError`; absent content raises `ArtifactNotFoundError`;
  malformed or edited reference shapes raise `ArtifactContractError`.

## Optional local CAS: access and lifecycle

`LocalCas` stores objects at `<root>/objects/sha256/<aa>/<64hex>` for
`cas://sha256/<64hex>` URIs and reference/lease records in a SQLite catalog
(`<root>/artifacts.db` by default, or an explicit `db_path`).

Access semantics:

- A published reference is bound to its canonical `ref_key`. `resolve(ref,
  caller)` looks up that key and authorizes against the stored record, so
  editing `producer`, `task`, `uri`, or other fields produces a different key
  and is rejected as not published.
- The producer always may resolve; optional `readers` passed at publish may
  resolve. Any other caller raises `ArtifactUnauthorizedError`.
- Only the producer may `unpublish`; readers and outsiders are denied.
- Republishing the same reference with the same readers is idempotent.
  Republishing it with different readers raises `ArtifactContractError`.
- Readers are stored only in the catalog, not in the reference contract.
- `caller` is a trusted-caller-layer identity (for example an authenticated
  server/adapter-supplied id), not an in-process authentication token. The OS
  permission boundary below is what prevents another local user from reading
  object bytes directly.

Lifecycle semantics:

- `publish` stores the object first, durably, then inserts the catalog record
  in the same SQLite write transaction used to serialize with GC.
- `unpublish` removes only the catalog record. Object bytes remain for `gc`.
- `resolve` inserts a short-lived lease before reading and removes it in
  `finally`. A lease protects the object from GC while being read; leases left
  by a crashed process expire (`lease_ms`, default 60 s) and are cleared by GC.
- `gc(grace_ms=...)` deletes expired leases, then removes unreferenced objects
  and stale staging files older than the grace window. Objects referenced by
  any catalog record or protected by any active lease are kept (leased objects
  reported in `skipped_leased`). Directory entries are fsynced after removal.

Least-privilege filesystem permissions and crash fsync durability:

- CAS-owned directories (`<root>`, `<root>/objects`, `<root>/objects/sha256`,
  each shard directory, and `<root>/tmp`) are created and tightened to `0700`.
  SQLite catalog files and WAL/SHM sidecars are `0600`.
- Staging files are created owner-only (`0600`) under `<root>/tmp/` and set
  to `0400` before fsync and hard-linking; final objects are `0400`.
  Existing permissive CAS directories, shard directories, and object files
  are tightened on open/access. Thus group/other users cannot read object
  bytes directly on the local filesystem to bypass the catalog ACL.
- Staging fsyncs the file descriptor before hard-linking into the object path.
  The object directory is fsynced after the link; the temp file is then
  removed and the temp directory fsynced.
- Newly created directories are created one at a time with each parent
  fsynced. `_fsync_directory` failures propagate; they are not swallowed.
- Catalog commits use the shared `synchronous=FULL` WAL connection. To avoid
  catalog records pointing at missing bytes, object link/fsync completes before
  the catalog row is committed. A crash after link but before catalog commit
  leaves an orphan object that GC can reclaim.
- Missing or tampered existing objects are detected on publish (never silently
  overwritten) and on resolve.

## Database init/schema coordination with PR #594

PR #594 (mailbox core, originally #587) owns namespaced tables (`mailbox_meta`,
`mailbox_messages`), stores its schema version in `mailbox_meta`, never
reads or writes `PRAGMA user_version`, keeps file-backed databases and WAL
sidecars owner-only (`0600`), and leaves the shared package scaffold
(`pyproject.toml`, `src/mansio_v1/__init__.py`, `.gitignore`) to this PR.

This branch follows the same rules:

- `mansio_v1.db` provides the shared connection helper matching the mailbox
  contract (WAL switch retry on concurrent first opens, `synchronous=FULL`,
  `foreign_keys=ON`, busy timeout) and owner-only `0600` database/WAL/SHM
  permissions, tightening existing loose files on open.
- The artifact catalog owns only namespaced tables (`artifact_meta`,
  `artifact_refs`, `artifact_leases` and their indexes). Its schema version is
  stored in `artifact_meta` under key `schema_version`
  (`ARTIFACT_DB_SCHEMA_VERSION = 1`).
- It never reads or writes `PRAGMA user_version`, so a shared database owned
  by another v1 component keeps its global value and foreign tables.
- Initialization runs in one `BEGIN IMMEDIATE` transaction. A fresh file
  creates the artifact tables and metadata. An existing artifact schema is
  validated (version and required columns). A different version raises
  `ArtifactSchemaVersionError`; artifact tables without `artifact_meta`, or
  malformed metadata, raise `ArtifactSchemaMismatchError` without being
  overwritten or adopted.
- `LocalCas(root, db_path=...)` can share one database file with the mailbox;
  each component creates only its own tables and preserves the other's data.
  The shared `src/mansio_v1/__init__.py` exports the artifact API and
  re-exports `Mailbox` at package top level whenever `mansio_v1.mailbox` is
  present (PR #594 owns that submodule; this branch does not copy or edit it).
  Combined tree: `from mansio_v1 import Mailbox, ArtifactRef, LocalCas`
  works; submodule import `from mansio_v1.mailbox import Mailbox` always
  works. Artifact-only trees omit `Mailbox` and raise `ImportError` for it.
  Tests in `tests/test_public_imports.py` pin both the simulated combined
  contract and the real combined submodule when present.

## Tests

```bash
pytest
```

- `tests/test_artifact_contract.py`: schema validation, immutability,
  canonical key stability, producer-side digest derivation, consumer-side
  tamper detection for content and reference fields.
- `tests/test_local_cas.py`: roundtrip, missing object, same-size and truncated
  tamper, URI/digest mismatch, concurrent same-content publication, concurrent
  publish/resolve, concurrent distinct-content publication.
- `tests/test_artifact_lifecycle.py`: owner/reader/outsider access, forged
  reference rejection, access-conflict publish, unpublish authorization,
  republish, GC reachability/grace/shared digest, active and expired lease
  protection, stale staging cleanup, fsync failure before/after link (no
  catalog entry, no partial object, GC reclaims orphan), reopen durability,
  owner-only directory/object/database permission assertions under umask 0,
  and tightening of existing permissive CAS permissions.
- `tests/test_public_imports.py`: top-level artifact exports, top-level
  `Mailbox` re-export contract (simulated submodule and real `mansio_v1.mailbox`
  when present), absence contract in an artifact-only tree.
- `tests/test_db_schema.py`: connection pragmas and `0600` permissions,
  shared mailbox+artifacts database coexistence with preserved foreign tables
  and `PRAGMA user_version`, future artifact schema rejection without
  clobbering, malformed/unmeta'd table rejection, concurrent first
  open/publish.

## Non-goals

Server-side metadata validation, message integration, remote stores,
cryptographic auth/signatures, encryption, streaming leases/renewal, and
multi-part manifests remain deferred until integration/E2E work.
