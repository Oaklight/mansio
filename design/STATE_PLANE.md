# State Plane Design (cursors) and Record Plane Search/TTL

Status: proposal (design-only; no code). Written against master `c9e99d8`.

**Verification legend.** Statements about current code cite files read in this
worktree at `c9e99d8`. Anything marked **[unverified]** is an assumption or a
file I did not read. Not read: the NATS and Maildir backends beyond a grep for
`compact`, the HTTP routes for presence, and the MCP layer. The
exchange/state/record plane summary is taken from `design/ACCOUNT_OWNERSHIP.md`,
not from a separate source document **[unverified]**.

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
  - `channel_poll` (`client.py:493-500`) sets `_cursors[channel]` to the
    last returned message id and calls `_save_cursors()` **before** returning
    the messages; its docstring says the position is written to the server
    before returning. `_save_cursors` swallows exceptions (logs, leaves
    `_persisted` stale).
  - `_restore_cursors` lets transport errors propagate (a client with no
    position would replay history).
  - Unreadable snapshots are logged and treated as empty.
- `packages/mansio/src/mansio/system_policy.py`, `system_channel_policy`:
  after every publish (`bus.py:220`, via `Bus._compaction_policy`), if the
  backend is `Compactable` and the channel starts with `_system:cursors:`,
  it calls `backend.compact(channel, max_messages=1)`. SQLite
  (`backends/sqlite.py:328`, `compact` at 1234) and Memory
  (`backends/memory.py:41`, `compact` at 470) implement `Compactable`, so
  cursor channels stay at one message there; growth is unbounded only on a
  backend that is not `Compactable`. NATS and Maildir were only
  grep-confirmed to define `compact` **[unverified: behaviour]**.
- `packages/mansio/src/mansio/authz.py:241-273`: a scoped user may reach only
  its own `_system:cursors:<user>` channels, including the session-suffixed
  ones (read as "own cursor channels" in the helper docstring).
- `check_unread` (same client file) skips `_system:` channels and uses the
  in-memory `_cursors`; it never advances them.

Consequences that drive this design:

1. A cursor write is a full message publish: id allocation, `messages` row,
   compaction pass, watch fan-out. A "state" write has exchange-plane cost.
2. Cursor reads are `query(channel, limit=1, order="newest")`, so correctness
   depends on compaction having run (the code comments rely on "the server
   keeps only the newest snapshot").
3. The merge is client-side read-modify-write. Two writers of one
   `(user, session)` can race. Larger-id-wins (message ids are UUIDv7 from
   `Bus._uuid7`, `bus.py:37,183`, with a time-sortable synthetic fallback
   before Python 3.14) keeps the race benign only when both writers advance the
   **same channel**: ids from different channels are ordered by time, which is
   meaningful per channel but says nothing across channels. The merge is
   per channel, which is why it is safe.
4. Presence already has its own table: the client's `_announce` calls
   `heartbeat` (#443) instead of publishing to `_system:agents`; that channel
   is retired (scoped reads and writes are denied in `authz.py`), so the
   presence table is the only roster. `Presenceable` in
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
  (`is_private_channel` at `authz.py:98`, `is_channel_member` at `authz.py:115`,
  `can_read` at `authz.py:404`).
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
        """Merge (larger id wins per channel) and return the merged map."""
    def delete_cursors(self, user_id: str, session_id: str | None = None) -> int: ...
```

- `put_cursors` does the merge on the server, inside one transaction/lock, so
  the client no longer needs read-modify-write. The merge rule is the existing
  one (`_merge_cursors`: lexicographic max of UUIDv7 ids).
- Key `(user_id, session_id)`, `session_id == ""` the user-level row, exactly
  like `user_presence`.
- Values are `channel -> message_id` only (same shape as the snapshot JSON).
- `put_cursors` returns the merged map for the whole `(user, session)`;
  the client adopts it as `_cursors`/`_persisted`, exactly as `_save_cursors`
  adopts `merged` today (so a position another session advanced is picked up).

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
  endpoint, not a channel"): `GET /v1/cursors` and `PUT /v1/cursors` (the
  PUT response body is the merged map),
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

### 2.4 Deprecation window and coexistence with `_system:cursors:*`

> **Status:** phases 1-3 are implemented. The coexistence rules below describe
> phases 1-2; from phase 3 a table backend reads and writes the table only
> (legacy snapshots are imported once at startup, see the table), and the
> legacy channels are closed to scoped writers.

Granularity: the key is `(user, session)`; **rows are per channel**, so every
merge below is per channel, never "table wins for the whole key".

Coexistence rule (chosen: merge both stores per channel, max on read):

- **Read** (new server/new client): for the caller's `(user, session)`,
  take the per-channel max of the table rows and the legacy
  `_system:cursors:<user>[:<session>]` snapshot, then apply the existing
  user-level fill-in (`setdefault`) for session reads. A channel present only
  in the legacy snapshot is therefore kept, and an advance an old client wrote
  to the legacy channel is visible to a new client even when the table already
  has rows for that key.
- **Write** (new client): `put_cursors` merges into the table and returns the
  merged map; during phase 1 the server also publishes a `cursor_snapshot`
  to the legacy channel containing that **post-merge map**, not the incoming
  one, so an old client reading only the legacy channel sees every channel the
  new side knows, and compaction keeps one message.
- **Old client** keeps its current path (read-modify-write on the legacy
  channel) and needs no change.

| Phase | Server | Client |
|---|---|---|
| 0 (today) | message-based only | message-based |
| 1 (implemented, #478/#480) | `CursorStore` + endpoint; per-channel max-on-read across both stores; unconditional dual write of the post-merge map (superseded by phase 2) | new client uses the endpoint; on 404/405/501 uses the legacy path |
| 2 (implemented) | `legacy_cursor_mirror` setting (CLI `--legacy-cursor-mirror`, env `MANSIO_LEGACY_CURSOR_MIRROR`, live-editable), **default off**: with a table, writes no longer publish the legacy snapshot; on = rollback mirror for old clients. Backends without a table still write legacy (only store); legacy still merged on read | old clients still work until upgraded, but miss advances made by new clients |
| 3 (implemented) | `import_legacy_cursors` folds every `_system:cursors:<user>[:<session>]` snapshot into `user_cursors` once at server start (per-channel max, idempotent, never lowers a position); reads use the table only; scoped writes to the legacy channels are refused (403) on a backend with a table. Existing channels and messages stay; the server's own `legacy_cursor_mirror` publish is unaffected. Backends without a table keep legacy as their only store (read, write, no import) | unchanged: falls back to the legacy path only when the endpoint answers 404/405/501 (a server without the capability) |

Rollback. Phase 2 -> phase 1 is a config flip (`legacy_cursor_mirror` on).
Phase 3 is a code change, so rolling back from it means deploying the phase-2
build: the import never deletes anything and the table keeps every imported
position, so the older build reads both stores again and nothing is lost.
Advances an old client tried to write to a legacy channel while phase 3 was
running were refused, so there is nothing to reconcile. Turn
`legacy_cursor_mirror` on before the rollback to keep legacy snapshots current
for clients that read only the channel. Phase 3 never deletes stored messages;
removing old channels is an explicit operator action.

### 2.5 Delivery semantics (at-most-once impact)

Current ordering (verified, `client.py:493-500`): `channel_poll` queries
messages after the stored cursor, advances `_cursors[channel]` to the last
message id, calls `_save_cursors()`, and only then returns the messages.
`_save_cursors` catches and logs any failure.

- Boundary today: **at-most-once with respect to caller processing.** Once the
  save has completed, a crash before the caller handles the messages loses them
  (the next poll starts after the saved cursor).
- If the save itself fails (swallowed), the messages are still returned but
  the position is not persisted; the next poll or `close()` retries. A crash
  after such a failed save redelivers them, so that case is at-least-once.
- A crash **inside** the publish that carries the cursor (after the query,
  before the write is durable) leaves the stored cursor unchanged: redelivery.

What the table changes and does not change:

- The ordering stays save-before-return; the design preserves it. `put_cursors`
  replaces "read, merge, publish" with one atomic server-side upsert, so
  the persisted position is never ahead of an unmerged read and two sessions of
  one user cannot roll each other back.
- The failure policy stays: a failed `put_cursors` is logged, `_persisted`
  stays stale and the write is retried by the next poll or `close()`;
  `_restore_cursors` still propagates transport errors (never start from an
  empty position silently).
- The wake watcher (`mansio-agent watch`, `--arm-at-head`) also advances
  cursors; it must use `put_cursors` too, otherwise two writers target two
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
  channel (`LIKE '%q%'` cannot use an index: the per-channel index `idx_channel_id`
  narrows the scan to one owner channel, and the pattern is then evaluated over
  that channel's rows, so cost is linear in the owner's record count); (2) FTS5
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
  server sweep that deletes expired rows. The existing compaction hook
  (`Bus._compaction_policy`, `bus.py:220`) runs after each publish, not on a
  schedule, so it is not a periodic TTL point; the sweep needs its own
  maintenance task, or opportunistic cleanup on publish to the same owner
  channel **[unverified: which is preferable]**. Deletion is of the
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
5. Phases 1-3 (superseded where noted): phase 1 dual-writes the legacy
   snapshot; phase 2 stops it by default behind `legacy_cursor_mirror`; phase 3
   imports legacy-only state once (idempotent, never lowers a position, no
   channel or message deleted) and closes the legacy channels.
6. Visibility: `GET /v1/channels?include_system=true` never lists cursor
   state from the new store (it is not a channel); existing
   `test_visibility_matrix.py`/`test_channel_list_privacy.py` stay green.
7. Delivery (pins 2.5): fault injected inside the cursor write (publish /
   `put_cursors`) then restart redelivers the messages; fault injected after
   the write completes and before the caller handles the messages then restart
   does not redeliver (at-most-once w.r.t. processing); a swallowed save
   failure is retried by the next poll or `close()`.
7b. Coexistence (pins 2.4, phases 1-2 only): an old client's advance on the
   legacy channel is visible to a new client when the table already has rows
   for that key; a channel present only in the legacy snapshot is retained; the
   dual-written legacy snapshot equals the post-merge map. Phase 3 replaces the
   read-time merge with the startup import (`test_cursor_import.py`).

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
   (phases 2-3; done).
6. Record plane: owner-scoped search (with #446 tag filters), then TTL.

Steps 1-2 are safe to merge independently; step 3 is the first user-visible
change; step 5 is the only one that changes what writes are accepted.

## 6. Open questions

- NATS/Maildir storage for cursors, or declare the legacy path their
  permanent behaviour?
- ~~Keep the coexistence window (2.4) or cut over atomically?~~ Resolved: the
  window was kept and has run through phase 3.
- FTS5 versus `LIKE` for record search: needs a measurement.
- Capability discovery mechanism for clients.
- Interaction with the #446 tag filter fields and indexes.
