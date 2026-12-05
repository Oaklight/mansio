# State Plane Design (cursors) and Record Plane Search/TTL

Status: proposal (design-only; no code). Task T4 P2a, branch `docs/state-plane`
from master `c9e99d8`.

**Verification legend.** Statements about current code cite files read in this
worktree at `c9e99d8`. Anything marked **[unverified]** is an assumption or a
file I did not read. Not read at all: the NATS and Maildir backends beyond a
grep for `compact`, `HttpTransport.query`, the HTTP routes for presence, and
the MCP layer. The exchange/state/record plane summary is taken from the task
text and `design/ACCOUNT_OWNERSHIP.md`, not from a separate source document
**[unverified]**.

## 1. Current state (verified)

### 1.1 Cursors are messages in a system channel

- `packages/mansio-client/src/mansio_client/cursors.py`, `CursorMixin`:
  - `_cursor_channel` is `_system:cursors:<user>`, or
    `_system:cursors:<user>:<session>` when `_session_id` is set.
  - `_save_cursors` reads the stored snapshot (`_fetch_cursors`), merges it
    with local cursors (`_merge_cursors`: larger message id wins per channel),
    and publishes the merged JSON as a `cursor_snapshot` message when the
    merge differs from what is stored.
  - `_fetch_cursors` reads the session channel, then fills gaps from the
    user-level channel (`setdefault`), so the first session after the
    session-scoped upgrade resumes the old position.
  - `_restore_cursors` lets transport errors propagate (a client with no
    position would replay history).
  - Unreadable snapshots are logged and treated as empty.
- `packages/mansio/src/mansio/system_policy.py`, `system_channel_policy`:
  after every publish (`bus.py:220`, via `Bus._compaction_policy`), if the
  backend is `Compactable` and the channel starts with `_system:cursors:`,
  it calls `backend.compact(channel, max_messages=1)`. If the backend is not
  `Compactable`, cursor channels grow without bound. Which backends implement
  `Compactable` was only grep-confirmed for NATS and Maildir; SQLite and
  Memory not checked **[unverified]**.
- `packages/mansio/src/mansio/authz.py:237-261`: a scoped user may reach only
  its own `_system:cursors:<user>` channels, including the session-suffixed
  ones (read as "own cursor channels" in the helper docstring at line 251).
- `check_unread` (same client file) skips `_system:` channels and uses the
  in-memory `_cursors`; it never advances them.

Consequences that drive this design:

1. A cursor write is a full message publish: id allocation, `messages` row,
   compaction pass, watch fan-out. A "state" write has exchange-plane cost.
2. Cursor reads are `query(channel, limit=1, order="newest")`, so correctness
   depends on compaction having run (the code comments rely on "the server
   keeps only the newest snapshot").
3. The merge is client-side read-modify-write. Two writers of one
   `(user, session)` can race; larger-id-wins makes the race benign but not
   free.
4. Presence already left the message path: `Presenceable` in
   `backend_ports.py:500` with a `user_presence(user_id, session_id,
   last_seen, metadata)` table keyed `(user_id, session_id)`
   (`backends/sqlite.py:67`). It is the template for a cursor store.

### 1.2 Record plane: notebook/memory are channels plus client-side scans

- `packages/mansio-client/src/mansio_client/semantic.py`:
  - `note_write`/`thought_record` publish to `notebook:<user>`;
    `memory_store` to `memory:<user>` with `metadata={"memory_type": ...}`.
  - `note_read` reads the channel and filters by `metadata["tags"]` in the
    client (`_tags_match`).
  - `memory_recall` reads `limit * 5` newest messages and does a
    case-insensitive substring match on the payload in the client
    (`semantic.py:127-132`). Anything older than the newest `limit*5`
    messages is unreachable by recall.
- No retention or TTL for `notebook:`/`memory:` exists; a grep for
  `ttl|expire` in backends and `mansio_core/types.py` found only queue lease
  expiry (`maildir.py:562-600`) **[SQLite/NATS not exhaustively read]**.
- Owner-only access is name-based: `is_private_channel` / `is_channel_member`
  (`authz.py:98`, `can_read` at `authz.py:386`).
- Server `Backend.search` (`backend_ports.py:158`) filters only by `channel`,
  `sender`, `msg_type`, `after`; no payload or tag filter at this commit.
  PR #446 added metadata tag filters to `query` on master before this base
  **[unverified: that tag filters are reachable for `notebook:`/`memory:` and
  which fields are indexed]**; this design must be reconciled with it.

## 2. State plane: a `CursorStore` capability

### 2.1 Interface (backend port)

Follow the optional-Protocol pattern used for presence, `Compactable`, and
`Watchable` in `backend_ports.py`:

```python
@runtime_checkable
class CursorStore(Protocol):
    def get_cursors(self, user_id: str, session_id: str = "") -> dict[str, str]: ...
    def put_cursors(
        self, user_id: str, session_id: str, cursors: dict[str, str]
    ) -> dict[str, str]:
        """Merge (larger id wins per channel) and return the stored map."""
    def delete_cursors(self, user_id: str, session_id: str | None = None) -> int: ...
```

- `put_cursors` does the merge on the server, inside one transaction/lock, so
  the client no longer needs read-modify-write. The merge rule is the existing
  one (`_merge_cursors`: lexicographic max of UUIDv7 ids).
- Key `(user_id, session_id)`, `session_id == ""` the user-level row, exactly
  like `user_presence`.
- Values are `channel -> message_id` only (same shape as the snapshot JSON).

### 2.2 SQLite schema and Memory mirror

SQLite (new table; additive migration, bump `SCHEMA_VERSION` from 4, see
`backends/sqlite.py:53` and the migration helpers around lines 245-314):

```sql
CREATE TABLE IF NOT EXISTS user_cursors (
    user_id    TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    channel    TEXT NOT NULL,
    cursor     TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, session_id, channel)
);
```

One row per channel (not a JSON blob) so `put_cursors` is
`INSERT ... ON CONFLICT DO UPDATE SET cursor = MAX(cursor, excluded.cursor)`
(SQLite's scalar two-argument `max` on text), which makes the merge atomic and
removes the race in 1.1 (3). Whether the existing connection/locking model
tolerates this write rate **[unverified]**.

Memory backend: `dict[tuple[str, str], dict[str, str]]` guarded by the same
lock as `_presence` (`backends/memory.py:569-580`), merging with `max`.

NATS and Maildir: not designed here. They keep the legacy path (below) until a
follow-up decides their storage **[unverified]**; `isinstance(backend,
CursorStore)` decides, the same capability-check style as `Compactable` in
`system_policy.py`.

### 2.3 Endpoint and client

- Endpoints (new, not channels, per the rule "new state needs a table and an
  endpoint, not a channel"): `GET /v1/cursors` and `PUT /v1/cursors`,
  scoped by the caller's principal user and the `X-Mansio-Session` header
  (same scoping as `POST /v1/presence/heartbeat`). A scoped user can only
  address itself, which removes the need for `_system:cursors:*` rules in
  `authz.py` for the new path. Exact route/auth wiring **[unverified]**
  (presence routes not read).
- `Transport` protocol gains `cursors_get()` / `cursors_put(cursors)`;
  `CursorMixin._fetch_cursors`/`_save_cursors` call them when the server
  advertises the capability, else fall back to today's message path.
  Capability discovery mechanism **[unverified]** (candidate: a field on the
  existing server-info response).

### 2.4 Deprecation window and fallback from `_system:cursors:*`

| Phase | Server | Client |
|---|---|---|
| 0 (today) | message-based only | message-based |
| 1 | `CursorStore` + endpoint; `put_cursors` dual-writes a `cursor_snapshot` message to the legacy channel; reads prefer the table, fall back to the legacy snapshot when the table has no row for the key | new client uses endpoint; on 404/501 uses legacy path |
| 2 | stop dual write (flag); legacy channel read-only for fallback import | old clients still read legacy until upgraded |
| 3 | one-shot import of legacy snapshots into `user_cursors` at startup, then `_system:cursors:*` creation rejected; existing channels left in place (no deletion) | legacy path removed |

Compatibility is not a project requirement (see project policy to delete
shims outright), so the window can be one release; phase 1 exists so rollback
is a config flip, not a data migration. Whether to keep phase 1 at all is a
decision for the coordinator. Phase 3 never deletes stored messages; removing
the old channels is an explicit operator action.

First-session upgrade behaviour (user-level fill-in in `_fetch_cursors`) is
preserved: the endpoint read returns session rows with user-level rows as the
`setdefault` fallback, server-side.

### 2.5 Delivery semantics (at-most-once impact)

- Cursors are written after delivery to the caller (`_save_cursors` runs
  after poll), so a crash between delivery and save re-delivers (at-least-once
  at that boundary), while a save before processing completes loses messages
  (at-most-once from the application's view). **The current ordering of
  `channel_poll` versus `_save_cursors` was not read in this pass
  [unverified]; the doc claims only that moving to a table does not change
  the ordering.**
- What changes: (a) save becomes one atomic server-side merge instead of
  read + publish, shrinking the window where two sessions of one user roll
  each other back; (b) a failed save still leaves `_persisted` untouched and
  retries (unchanged client behaviour); (c) failure to reach the endpoint must
  still propagate from `_restore_cursors` (do not silently start at empty).
- The wake watcher (`mansio-agent watch`, `--arm-at-head`) advances cursors on
  first arm; it must use `put_cursors` too, otherwise two writers target two
  stores during the window **[unverified: watcher code not read]**.

### 2.6 Visibility and admin

`user_cursors` is not a channel, so it is never in a listing and
`include_system` is irrelevant. Admin read access (inspect/reset a stuck
cursor) is a new admin operation and out of scope here; the account design's
deprovision step ("presence/cursor cleanup", `ACCOUNT_OWNERSHIP.md`) becomes
`delete_cursors(user_id)`.

## 3. Record plane: owner-scoped search and TTL (notebook/memory)

Goal: `memory_recall` and `note_read` stop depending on a client-side window.

### 3.1 Owner-scoped search

- Add an owner-scoped server search over `notebook:<user>` and
  `memory:<user>`: the owner is taken from the principal, never from a request
  field. Filters: `q` (payload substring first; full-text later), `tags`,
  `memory_type`, `msg_type`, `limit`, `after`.
- Implementation order: (1) reuse the existing query path with the #446 tag
  filters and add a payload `LIKE` filter in SQLite/Memory scoped to a single
  channel (bounded by the per-channel index `idx_channel_id`); (2) FTS5
  virtual table only if (1) measures too slow **[unverified: no benchmark]**.
- `mansio_memory_recall` / `mansio_note_read` keep their names and required
  args (stable-tool constraint); only the implementation changes from "fetch
  `limit*5` then filter" to a server filter, falling back to the current
  client scan when the server lacks the filter.
- Cross-user search over private planes stays impossible by construction
  (owner derived from principal; `is_channel_member` unchanged).

### 3.2 TTL / retention

- Policy lives per record type, not per channel: `memory` (by
  `metadata.memory_type`), `note`, `thought`. Defaults: **no expiry** (do not
  change behaviour silently); opt-in `ttl_seconds` per message
  (`metadata.ttl_seconds`) and an optional per-owner default.
- Enforcement: lazy filter on read (expired rows hidden) plus a periodic
  server sweep that deletes expired rows, run from the existing compaction
  hook point (`system_channel_policy`/`Bus._compaction_policy`) or a separate
  maintenance task **[unverified: which is cleaner]**. Deletion is of the
  owner's own records only and is the one place this design deletes data;
  it requires an explicit TTL set by the owner, never a global default.
- Interaction: shared messages, reviews and decisions are exchange-plane and
  never TTL'd by this mechanism (consistent with `ACCOUNT_OWNERSHIP.md`'s
  "what must never be deleted").

## 4. Acceptance tests

State plane (server, tests in `packages/mansio/tests/`; client in
`packages/mansio-client/tests/`):

1. `CursorStore` conformance, parametrized over SQLite and Memory: put/get
   round trip; larger id wins; smaller id never rolls back; session row
   independent of user-level row; `delete_cursors`.
2. Concurrency: two threads `put_cursors` on one key never lower a cursor.
3. HTTP: `PUT/GET /v1/cursors` scoped to caller; another user's rows
   unreachable; session header selects the session row; no auth rejected.
4. Client: save/restore through the endpoint; first session falls back to the
   user-level row; endpoint failure propagates from `_restore_cursors`;
   server without capability uses the legacy message path.
5. Dual-write phase: legacy `cursor_snapshot` stays consistent; legacy-only
   state imports once; no channel or message deleted.
6. Visibility: `GET /v1/channels?include_system=true` never lists cursor
   state from the new store (it is not a channel); existing
   `test_visibility_matrix.py`/`test_channel_list_privacy.py` stay green.
7. Delivery: poll, crash-before-save, restart redelivers; poll, save, restart
   does not (pins the ordering that 2.5 leaves unverified).

Record plane:

8. Recall finds a memory older than the newest `limit*5` messages.
9. Owner A cannot search owner B's `memory:`/`notebook:` (HTTP 403/empty).
10. TTL: expired record hidden on read and removed by sweep; record without
    TTL is never removed; shared channels untouched.

## 5. Migration order

1. Land the `CursorStore` Protocol, SQLite table + `SCHEMA_VERSION` bump and
   Memory mirror, with conformance tests (no behaviour change).
2. Endpoints + transport methods + capability advertisement.
3. Client switches to the endpoint with legacy fallback and server dual
   write (phase 1).
4. Watcher/other cursor writers move to the endpoint.
5. Stop dual write, import legacy, reject new `_system:cursors:*` creation
   (phases 2-3).
6. Record plane: owner-scoped search (with #446 tag filters), then TTL.

Steps 1-2 are safe to merge independently; step 3 is the first user-visible
change; step 5 is the only one that changes what writes are accepted.

## 6. Open questions

- NATS/Maildir storage for cursors, or declare the legacy path their
  permanent behaviour?
- Is `Compactable` implemented by SQLite/Memory? If so, how large can
  `_system:cursors:*` grow today before phase 1?
- Keep phase 1 dual-write, or switch directly (no compatibility policy)?
- FTS5 versus `LIKE` for record search: needs a measurement.
- Capability discovery mechanism for clients.
- Interaction with the #446 tag filter fields and indexes.
