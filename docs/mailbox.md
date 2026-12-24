# Mailbox core (SQLite WAL)

Status: **foundation only, pending P0 review**. This is the minimal
database-first core for Mansio v1 gate 2 (coordination). It is one module,
stdlib only, with no server, no HTTP API, no central writer queue, and no
background worker.

## Model

The SQLite database file is the only source of truth and the only
coordination point. Every state transition opens one `BEGIN IMMEDIATE`
transaction on the caller's own connection. WAL mode lets readers proceed
while writers serialize through SQLite, including across processes that share
the file. `synchronous=FULL` is set for durability.

One message row in `mailbox_messages` has:

- identity and content: `id`, `recipient`, `sender`, `body`, timestamps in
  integer milliseconds from an injectable clock;
- status: `pending`, `claimed`, `acked`, or `dead`;
- `revision`: increments on every mutation, starting at 1;
- `attempt`: number of claims issued;
- `fence`: increments on every claim, `release`, and `supersede`;
- claim lease: `claim_owner`, `claimed_at_ms`, `lease_until_ms`;
- terminal fields: `acked_at_ms`, `result`.

State machine:

```
pending --claim--> claimed --ack--> acked
          ^          |
          +--release-+  (live claim; revision and fence advance)
          |
          +--expiry--+  (attempt < max_attempts)
                     |
                     +--expiry--> dead  (attempt >= max_attempts)
```

While claimed, `supersede` returns the message to `pending` with a new body,
an advanced revision and fence, and `attempt` reset to zero. `acked` and
`dead` are terminal.

`attempt` counts claims and `release` preserves it, so a release spends one
claim of the `max_attempts` budget: releases alone never dead-letter a
message, but after `max_attempts - 1` releases the next claim is the final
attempt, and if its lease expires the row moves to `dead`.

## Schema ownership and version

- All tables are namespaced: `mailbox_meta` and `mailbox_messages` (plus
  `idx_mailbox_messages_inbox`).
- The mailbox schema version lives in `mailbox_meta` under key
  `schema_version` (`MAILBOX_SCHEMA_VERSION = 1`).
- The module **never reads or writes `PRAGMA user_version`**. That header
  field belongs to the database file as a whole and may be owned by another
  v1 component; a mailbox open must not downgrade or clobber it.
- Initialization runs in one `BEGIN IMMEDIATE` transaction:
  - fresh file: creates the namespaced tables and writes `schema_version=1`;
  - existing mailbox schema: validates the version and required columns,
    then uses it without writing;
  - different `schema_version`: raises `SchemaVersionError` and leaves the
    stored version untouched;
  - `mailbox_messages` without `mailbox_meta`, missing metadata row/columns,
    or missing message columns: raises `SchemaMismatch` and does not overwrite
    or adopt the tables.
- Schema migration is not implemented yet; a future version must add an
  explicit migration path instead of rewriting on open.
- Coordination with the artifact contract (PR #585): that module defines
  `ARTIFACT_SCHEMA_VERSION` for JSON references and owns the shared package
  scaffold (`pyproject.toml`, `src/mansio_v1/__init__.py`, `.gitignore`).
  This branch adds only `mailbox.py`, its tests, `tests/conftest.py`, docs,
  and the README link. The two branches are not cross-merged; both can merge
  into `main` in either order without textual or schema conflicts.

## File permissions

- A file-backed database is created exclusively (`O_CREAT | O_EXCL`) with
  mode `0600`, and the database plus any existing `-wal` / `-shm` sidecars
  are set to `0600` before connect and after schema initialization.
- Existing permissive files are tightened on open. SQLite creates WAL
  sidecars with the database file's mode, so they inherit `0600`.
- `:memory:` databases skip all file permission handling.
- Parent directories are not chmod-ed; callers choose the directory.

## API

| Operation | Transaction behavior |
| --- | --- |
| `enqueue(recipient, body, *, sender="", message_id=None)` | Inserts a `pending` row at revision 1. Replaying the same id and content returns the stored row unchanged; reusing an id with different content raises `IdConflict`. |
| `claim(recipient, owner, *, lease_ms)` | Recovers expired claims for the recipient (two set-based `UPDATE`s), then leases the oldest pending message (fence + 1, attempt + 1, revision + 1) or returns `None`. |
| `claim_specific(message_id, recipient, owner, *, lease_ms)` | Same transaction/recovery rules as `claim`, but claims one named row only when it belongs to `recipient` and is `pending`; otherwise returns `None` without changing attempts/fences. |
| `renew(claim, *, lease_ms)` | Extends a live lease, revision + 1, returns an updated `Claim`. |
| `ack(claim, *, result=None)` | Requires the exact owner, fence, revision, and an unexpired lease. Moves to `acked`, revision + 1. Replaying the ack from the claim that committed it is idempotent. |
| `release(claim)` | Requires the exact owner, fence, revision, and an unexpired lease. Returns the row to `pending`, clears claim fields, advances revision and fence, and preserves the attempt count. A released receipt cannot later ACK. |
| `ack_with_messages(claim, *, result=None, next_messages=())` | One `BEGIN IMMEDIATE` transaction: validates the claim as `ack` does, inserts deterministic `OutgoingMessage` successors, and moves the claim to `acked`. Conflicting ids/bodies roll back the whole transaction; replay with the same successors is idempotent. |
| `fenced_transaction(claim)` | Context manager yielding the connection inside `BEGIN IMMEDIATE` after validating the live claim, revalidating before COMMIT. Caller-owned namespaced tables can commit atomically with the claim check; callbacks must not call `Mailbox` methods, and callback-issued transaction control (`COMMIT`, `ROLLBACK`, savepoints) is denied with `MailboxError`. |
| `supersede(id, body, *, expected_revision)` | Requires the current revision. Rejects terminal states. Advances revision and fence, clears the claim, reopens as `pending`. |
| `recover_expired(*, recipient=None)` | Requeues or dead-letters all expired claims; returns counts. |
| `get(id)`, `list_messages(*, recipient=None, status=None)` | Read-only lookups ordered by insertion. |
| `peek_pending(recipient, *, limit=64, after_rowid=0)` | Read-only (no write lock): up to `limit` `PendingRef(rowid, id, body)` of pending messages in FIFO order; resume with the last `rowid`. A snapshot only: claim with `claim_specific`, which re-validates under the write lock. |
| `acked_ids(ids)` | Read-only primary-key lookups: the subset of `ids` in status `acked` (terminal, so a hit stays true). Cost does not grow with acked history. |
| `has_expired_claims(*, recipient=None)` | Read-only check whether any lease is expired, so callers can skip the recovery write transaction on idle polls. |

`OutgoingMessage(recipient, body, message_id, sender="")` is the typed input for
`ack_with_messages`; `message_id` is required and deterministic so replay never
duplicates a successor.

Errors: `NotFound`, `InvalidTransition`, `RevisionConflict`, `StaleFence`
(with `reason` `lease_expired` or `fenced`), `IdConflict`, `SchemaError`,
`SchemaVersionError`, and `SchemaMismatch`.

## Fencing and revisions

- A claim receipt is valid only while `now < lease_until_ms` and while the
  row still has the same owner and fence. After expiry, takeover, or
  supersession, `ack` and `renew` raise `StaleFence`.
- `revision` adds optimistic concurrency on top of fencing. `renew` advances
  revision, so an `ack` built from the pre-renew receipt raises
  `RevisionConflict`. `supersede` requires `expected_revision`.
- `ack` checks idempotent replay before lease expiry so a retried ack of an
  already committed claim succeeds even after the original deadline.
- `release` advances fence and revision, so the old receipt fails
  `ack`/`renew` with `StaleFence` even though the row is pending again.
- `fenced_transaction` validates before the callback and again before COMMIT,
  so a lease expiry during the callback rolls back the caller's writes.
  Callback-issued transaction-control statements (`COMMIT`, `ROLLBACK`,
  savepoints) are denied by the SQLite authorizer and raise `MailboxError`;
  the outer transaction rolls back any callback writes.

## Crash recovery

`claim` recovers expired claims lazily for its recipient in the same write
transaction, so no daemon is required. `recover_expired` performs the same
scan explicitly. Recovery clears the claim, increments revision, and either
returns the row to `pending` (attempts remain) or marks it `dead` once
`attempt >= max_attempts` (default 3).

After a crash between claim and ack:

1. the claimed row survives the restart;
2. once the lease expires, the next claim requeues it and issues a higher
   fence and attempt;
3. the crashed worker's ack, if it reappears, fails with `StaleFence`;
4. the new worker's ack commits exactly once.

## Concurrency

- No Python-level lock or writer thread is used. Each `Mailbox` owns one
  SQLite connection and must be used by one thread at a time.
- Multiple `Mailbox` instances over one database file, in threads or
  processes, serialize writes through SQLite's `BEGIN IMMEDIATE`.
- `busy_timeout_ms` (10 s default) bounds the total wait for the write lock.
  Rather than relying on SQLite's default busy-handler backoff (1, 2, 5, 10,
  ..., 100 ms sleeps), `_begin_immediate` retries a locked `BEGIN IMMEDIATE`
  with a short, jittered 0.5-2 ms delay in a monotonic-time loop. Other
  `OperationalError` values propagate unchanged. A zero budget fails
  immediately. This is a bounded retry policy, not a strict fairness
  guarantee: it reduces convoying so contending workers can acquire the lock
  between short write transactions. The connection sets
  `PRAGMA busy_timeout = 0` after the WAL switch, which remains unchanged in
  `_connect`; WAL readers do not block on the writer lock.
- Opening a fresh database concurrently is safe: the WAL switch reads the
  current mode first and retries a short lock wait, and schema initialization
  is serialized by `BEGIN IMMEDIATE` with metadata validation.

## Non-goals and limits

- Local SQLite file only; no cross-host lease, transport, or authentication.
- No HTTP server, CLI, scheduler, or runtime adapter; wake/notification is a
  later layer and is not delivery proof.
- No batch coalescing, broadcasts, causal budgets, rate limits, retention,
  or dead-letter inspection API beyond `list_messages(status="dead")`.
- No schema migration engine; unsupported mailbox versions fail loudly.
- Correctness assumes the injected clock does not move backwards.
- Throughput is bounded by SQLite's single writer while a write transaction
  is open; transactions here only touch one row plus expired-claim recovery.

## Tests

```bash
python3 -m pytest tests -q
```

The suite covers the state machine, revisions, fencing, lease boundaries,
dead-lettering, crash recovery across separate connections, the additive L1
APIs (`claim_specific`, `release`, `ack_with_messages`, `fenced_transaction`,
including rollback/race/expiry cases), schema-version
preservation (foreign tables and `PRAGMA user_version`), rejection of
unsupported or malformed schemas, owner-only database/WAL permissions,
tightening of existing loose files, in-memory mode, concurrent fresh-database
initialization, threaded races (identical claims, enqueue versus claim,
stale versus current ack, ack versus supersede, duplicate id enqueue),
synchronized eager-drain single-flight, concurrent in-flight claims with FIFO
order, lease renewal versus concurrent takeover, expired-claim head retry and
bounded dead-lettering, and write-lock retry with a fake clock (short bounded
backoff, budget exhaustion, non-lock error propagation, zero budget). Race
tests use a barrier and one connection per thread with a fixed or atomic
clock; no sleeps decide outcomes.

`tests/conftest.py` adds `src/` to `sys.path` so the suite runs without a
root `pyproject.toml`; the shared package scaffold is owned by PR #585.
