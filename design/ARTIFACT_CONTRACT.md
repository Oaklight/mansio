# Minimal artifact reference contract (v1)

Status: minimal implementation for MIGRATION.md gate 4. No server routes, no
remote object store, no CLI/MCP integration.

This is a reduction of the research prototype at `c9dd1f1` (3414 lines) to one
small stdlib module plus an optional local CAS.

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
- **Consumption** (`verify_content`, `LocalCas.resolve`, `ArtifactRef.from_dict`)
  parses a reference and checks content against it. Tampered or truncated
  content raises `ArtifactIntegrityError`; absent content raises
  `ArtifactNotFoundError`; malformed or edited reference shapes raise
  `ArtifactContractError`.

## Optional local CAS

`LocalCas` stores objects at `<root>/objects/sha256/<aa>/<64hex>` for
`cas://sha256/<64hex>` URIs. Publication stages to a temp file in the object
directory, fsyncs, sets mode `0444`, and hard-links into place. Concurrent
publishers of the same content converge on one object; an existing object is
verified and never overwritten, so a tampered object raises instead of being
silently repaired. `resolve()` requires the reference URI to equal the CAS URI
for its digest, reads the object, and verifies digest and size.

No catalog, access control, garbage collection, remote fetch, or locking
beyond atomic filesystem operations is included.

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

## Non-goals

Server-side metadata validation, message integration, access policy,
workspace/Git locators, streaming leases, GC, signatures, and remote stores are
deferred until this contract is reviewed and needed by integration/E2E work.
