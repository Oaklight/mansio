# Board Bridge

Status: proposal (design only; no Mansio code changes). Task T3
(`01a24675-4c7b-7000-0add-a75030513383`).

**Goal.** Make the toolregistry-hub `board` namespace the source of truth for
task entries. Mansio carries only a *reference* to an entry and
*notifications* about it; it never stores the entry's state.

## Verification legend

- **Hub** statements cite files read in `/home/pding/projects/toolregistry-hub`
  at commit `9d0babb` (`src/toolregistry_hub/board/{store,tools,admin,paths}.py`
  and `docs_en/docs/tools/board.md`, `docs_en/docs/guides/admin_panel.md`).
- **Mansio** statements cite files read on master `c9e99d8`.
- **[unverified]** marks anything not read. In particular, how the hub MCP
  daemon is exposed to other processes and how it authenticates callers lives
  in `toolregistry_hub/server/` (adapters/routing/auth are imported from
  elsewhere, per `server/__init__.py`) and **was not read**.

## 1. What the hub actually provides

| Capability | Evidence | Consequence for the bridge |
| --- | --- | --- |
| Entry id is `<KEY>-<n>`; `seq` is allocated per project and never reused, including after soft delete and force-delete-then-recreate. | `store.py`: `BoardStore.create_entry` (`next_seq` under `BEGIN IMMEDIATE`), `retired_projects` table, `_parse_ref`/`_REF_RE`. | A stored reference can never alias a different entry. |
| Project key `^[A-Za-z][A-Za-z0-9]{0,9}$`, matched case-insensitively; tools also accept the exact project *name*. | `store.py`: `_KEY_RE`, `_find_project`. `BoardStore.rename_project` changes only the name. | The envelope must use the **key**, upper-cased, never the name. |
| Statuses `backlog, todo, in_progress, done, cancelled`; aliases normalised on input. | `store.py`: `STATUSES`, `STATUS_ALIASES`, `normalize_status`. | The bridge speaks canonical statuses only. |
| Fields: title, content, status, priority, due, labels, assignee (free text), links (http/https only), position, `created_at/updated_at/closed_at/deleted_at`. | `store.py`: `_row_to_entry`, `normalize_links`; `tools.py`: `EntryResult`. | `links` cannot hold a `mansio:` URI (see §8). |
| All timestamps are server-generated UTC, microsecond precision; no tool takes a timestamp. | `store.py`: `utc_now`; `tools.py` module docstring. | `updated_at` is a trustworthy revision marker (§5). |
| Soft delete; `get_entry` still returns a deleted entry; `update_*` on a deleted entry and a second delete raise `BoardNotFound`. | `store.py`: `get_entry` (`include_deleted=True` default), `update_entry`, `delete_entry`. | A stale reference resolves to a clear answer (§7). |
| Archived project refuses create/update; reads and entry delete still work. | `store.py`: `_find_project(writable=True)`, `archive_project`; `delete_entry` does not call it. | Notifications for archived projects are still deliverable. |
| Tools (all deferred): `create_project, list_projects, archive_project, create_entry, get_entry, update_entry, update_status, delete_entry, list_entries, view`. | `tools.py`: `BoardTools`; `board.md` Tools table. | These are the only operations a bridge can call. |
| **Structured vs rendered output.** `create_entry`, `get_entry`, `update_entry`, `update_status`, `delete_entry`, `create_project`, `archive_project` return structured dicts (`EntryResult`: includes `updated_at`, `closed_at`, `deleted_at`). `list_entries`, `list_projects` and `view` return **markdown tables only**: `list_entries` columns are `id, project, status, priority, title, due, assignee, labels`; `list_projects` columns are `key, name` plus per-status counts. | `tools.py`: `_render_entries`, `BoardTools.list_projects`, `ProjectArchived`/`EntryResult` TypedDicts. | Writers (A) get revision timestamps from their own call results; a list-based reconciler cannot see `updated_at`, `deleted_at` or `archived_at` through the tool surface (§5.1.1). |
| `BoardStore` exposes the structured reads: `list_entries(project, status, include_deleted)` returns `updated_at`/`deleted_at`; `list_projects(include_archived)` returns `key, name, archived_at, created_at, counts`; `get_project(key)` returns `key, name, archived_at, created_at, updated_at`. `archive_project(force=True)` returns `{key, archived, deleted_entries}`; the retired time is stored in `retired_projects.retired_at` but no store method returns it. | `store.py`: `BoardStore.list_entries`, `list_projects`, `get_project`, `archive_project`; schema `retired_projects`. | The reconciler reads through `BoardStore` (§5.1.1). |
| `update_entry` has **no `status` argument**; moving a card is `update_status`. | `tools.py`: `BoardTools.update_entry` signature (the store method does accept `status`). | "move" is its own call. |

What the hub does **not** provide (all verified by reading the sources above):

- **No comment operation.** Entries have `content` only; no comment table or tool.
- **No actor.** No method takes or records a caller/principal; no
  `created_by`/`updated_by` column. The schema has three tables
  (`projects`, `retired_projects`, `entries`).
- **No history or audit log.** `board.md` says the tools "keep history", but the
  schema holds only the current row plus its four timestamps. Treat history
  claims as timestamps only.
- **No change feed.** No hook, callback, listener or event emission in
  `board/` (grepped for `emit`, `callback`, `listener`, `on_change`).
- **No "changed since" query.** `BoardStore.list_entries` filters only by
  project, status and `include_deleted`.
- **No per-caller authorization at the store.** Authorization, if any, is at
  the transport (`/ext/board/*` uses one shared admin token per
  `admin_panel.md`; the MCP daemon's auth is **[unverified]**).
- Writers other than the MCP tools exist: `BoardAdminExtension` (`admin.py`)
  writes through the same `BoardStore`, so a person editing in the browser
  changes the board without any agent call.

## 2. Ownership split

| Lives in the board (source of truth) | Lives in Mansio |
| --- | --- |
| title, content, status, priority, due, labels, assignee, links, position | the **reference** (`board_ref`) |
| `created_at`, `updated_at`, `closed_at`, `deleted_at` | `sender` (who published the notification) |
| project membership, archive state | `intent` (how the reader should react) |
| entry existence and deletion | `correlation` (links a notification to the action that caused it) |
| | thread / `parent_id` for conversation about the entry |

Rule: **a Mansio message never answers "what is the status of KAN-12?"**. It
says "KAN-12 changed; look". Hints copied into a notification (for example the
new status) are advisory snapshots; a reader must re-read the board before
acting on them.

## 3. Envelope

### 3.1 Reference

```
board:<project>/<entry>        e.g. board:KAN/KAN-12
```

Grammar: `^board:([A-Z][A-Z0-9]{0,9})/\1-([1-9][0-9]*)$`. The entry's key
prefix must equal the project (the hub id already contains the key; the
duplicate lets a reader route by project without parsing). Canonical form is
upper-case; the parser accepts any case, because `BoardStore._parse_ref`
upper-cases. Names are never accepted in a reference.

A **project-level** event uses a project reference with no entry part:

```
board:<project>                e.g. board:KAN
```

Grammar: `^board:([A-Z][A-Z0-9]{0,9})$`. Project events have no entry, so the
tag block carries `project` and omits `task`. The rest of the project-event
envelope (the same for `project_created`):

| Field | Value |
| --- | --- |
| `kind` | `status` (one of the six `TAG_KINDS`; project events are state changes, never a request for work) |
| `intent` | `FYI_ONLY` |
| `board_ref` | `board:<KEY>` |
| `board_event` | the §5.2 project event key |
| `board_change` | `project_created`, `project_archived`, `project_deleted` or `project_renamed` |
| `board_rev` | omitted (no entry revision; a project revision lives in `board_event`) |
| `board_hint` | `project_renamed`: `{"from": "<old name>", "to": "<new name>"}`; the others: omitted |
| `origin` | `board` |
| payload | `board:KAN created`, `board:KAN archived`, `board:KAN deleted`, or e.g. `board:KAN renamed: "Kanban" -> "Kanban Board"` |

The new name appears in `board_hint.to` and, for the key, in
`board_event` (`board:<KEY>#renamed@<new_name>`). `from` is taken from the
reconciler's previous snapshot, so it is absent when the writer helper is the
only source (the helper has no rename tool anyway, §4). Names are board data,
not authority; the §7 rule that notifications carry no titles applies to entry
titles and content, and a project name is the one deliberate exception (it is
the whole content of a rename event).

### 3.2 Placement in the message

Existing Mansio tag schema is reused so no server change is needed:
`metadata.schema_version = 1` opts into the tag block; `kind` is one of
`task | status | review | decision | resource.request | resource.result`;
`project`, `task`, `assignee`, `reviewer` are non-empty strings; unknown
metadata keys are left untouched
(`mansio_core/types.py`: `TAG_SCHEMA_VERSION`, `TAG_KINDS`, `TAG_FIELDS`;
`mansio_core/contracts/parsers.py`: `_message_tags`). Total metadata is capped
at `MAX_METADATA_BYTES = 16384` (`parsers.py`).

```json
{
  "channel": "tasks",
  "msg_type": "notification",
  "intent": "FYI_ONLY",
  "payload": "board:KAN/KAN-12 moved: in_progress -> done",
  "metadata": {
    "schema_version": 1,
    "kind": "status",
    "project": "KAN",
    "task": "KAN-12",
    "board_ref": "board:KAN/KAN-12",
    "board_event": "board:KAN/KAN-12@2026-12-05T13:50:00.123456+00:00",
    "board_rev": "2026-12-05T13:50:00.123456+00:00",
    "board_change": "status",
    "board_hint": {"from": "in_progress", "to": "done"},
    "origin": "board",
    "correlation": "<uuid of the action, optional>"
  }
}
```

- `project` and `task` reuse the existing equality filters, so
  `mansio_read(task="KAN-12")` finds every notification for an entry with no
  new query code.
- `board_event` is the idempotency key. For an entry it is
  `<board_ref>@<updated_at>`; for a project it is defined in §5.2.
  `board_rev` is the hub `updated_at` an entry notification was produced from
  (absent on project events).
- `assignee` is **not** populated by default: it would be a second copy that
  drifts. `board_hint` may carry the changed field's before/after only.
- Titles and content are **not** copied (see §7, permission mismatch).
- `kind` is `task` for entry create/assign (the entry needs someone's
  attention) and `status` for entry transitions/edits and for all project
  events, including `project_created` (a project event is a state change, not
  a request for work). No new `kind` value is needed.
- `correlation` is optional free text set by the actor; it is not interpreted.

## 4. Operations

All board writes are hub tool calls; Mansio never writes the board as a side
effect of receiving a message.

| Action | Hub call | Event published after the call succeeds | Intent |
| --- | --- | --- | --- |
| create | `board-create_entry(project, title, ..., assignee)` | `board_change=created` | `REQUIRES_RESPONSE` to the assignee DM if one is resolvable, else `FYI_ONLY` |
| assign | `board-update_entry(ref, assignee=...)` | `board_change=assignee` | `REQUIRES_RESPONSE` to the new assignee, `FYI_ONLY` otherwise |
| move | `board-update_status(ref, status)` | `board_change=status` | `FYI_ONLY` |
| edit | `board-update_entry(ref, ...)` | `board_change=edit` | `FYI_ONLY` |
| delete | `board-delete_entry(ref)` | `board_change=deleted` | `FYI_ONLY` |
| archive | `board-archive_project(key)` | `board_change=project_archived` (reference `board:<project>`, once) | `FYI_ONLY` |
| force-delete project | `board-archive_project(key, force=True)` | `board_change=project_deleted` (reference `board:<project>`) | `FYI_ONLY` |
| rename project | **no hub tool** (`BoardStore.rename_project` exists; `BoardTools` does not expose it) | `board_change=project_renamed`, emitted only by the reconciler or a direct-store caller | `FYI_ONLY` |
| comment | **no hub tool** (gap, see below) | n/a | n/a |

**Comment.** The hub has no comment operation. Until it adds one, a comment is
a Mansio thread reply (`parent_id` = the entry's reference message, same
channel as required by `Bus.publish`: it rejects a `parent_id` from another
channel) and is explicitly *not* part of the board. Appending to `content` via
`update_entry` is rejected as a convention: it is a read-modify-write with no
version check, so two writers lose edits.

**Assignee to user.** The hub `assignee` is free text. A DM is sent only when
the string is a valid Mansio user id (`mansio_client.agent.config.is_valid_user_id`)
**[whether that user exists/has a session is not checked by the hub]**;
otherwise the notification goes to the project channel only. The DM is
published with `MansioClient.channel_send(dm_channel, ..., intent=...)` on the
computed DM channel: `dm_send` hard-codes `msg_type="chat"` and has no `intent`
argument (`mansio_client/semantic.py`), so it cannot carry
`REQUIRES_RESPONSE`.

**Project to channel.** Notifications go to the channel configured for the
project, default `tasks`. The helper and reconciler share one explicit map
(`{"KAN": "kan-tasks"}`); a project with no entry uses `tasks`. This is how
the permission-mismatch mitigation in §7 is realised: a project whose
audience differs gets its own channel and ACL. `notify_board_event` resolves
the channel from the map; the `channel` parameter overrides it.

## 5. Status change to notification

### 5.1 Who publishes

The hub has no change feed (§1), so *something* outside the hub must notice.
Three options:

| Publisher | Catches | Misses | Needs hub change |
| --- | --- | --- | --- |
| **A. Writer-side helper**: the agent's board helper does the hub call, then publishes. | every agent write made through the helper | admin-panel edits, direct `BoardStore` users, an agent that calls the hub tool directly | no |
| **B. Reconciler**: a service identity (e.g. `board-bridge`) periodically reads entries `(id, updated_at, deleted_at)` and projects `(key, name, archived_at)` **through `BoardStore`** (not the tools) and diffs them against the previous snapshot (§5.1.1). | every writer, including the browser | latency = poll interval; full scan because there is no `since` filter; cannot tell who acted; a project rename that is undone between two scans | no, but it must run on the host that holds the board SQLite file and import `toolregistry_hub.BoardStore` (exported from `toolregistry_hub/__init__.py`); a remote-only hub has no structured read path (§10) |
| **C. Hub-side hook**: the store emits an event after commit. | everything, immediately | n/a | **yes** (new hub feature) |

Recommendation: **A first, B as the safety net, C as the clean end state if the
hub owner agrees.** A gives immediate, attributed notifications (the helper
knows its own Mansio `sender`); B reports every change that is still visible at scan time and
covers the browser for entry and project changes that survive until the next
scan (coalescing and the limits in §5.1.1 apply). Both produce the same
`board_event` key, so they cannot double-announce.

#### 5.1.1 Reconciler data source, snapshot and project events

**Data source.** The MCP list tools cannot feed a reconciler: they render
markdown without `updated_at`, `deleted_at` or `archived_at` (§1), and
`BoardTools.list_projects` drops archived projects. The reconciler therefore
reads through `BoardStore` directly, the same shared SQLite file the MCP
daemon and the admin panel already use (`paths.resolve_db_path`,
`TOOLREGISTRY_HUB_BOARD_DB`):

- entries: `BoardStore.list_entries(include_deleted=True)` -> `id`,
  `updated_at`, `deleted_at`;
- projects: `BoardStore.list_projects(include_archived=True)` -> `key`,
  `name`, `archived_at`, `created_at` (the last is the `project_created`
  revision).

**The reconciler needs write access to the board database.** It calls only the
two read methods and issues no board mutation, but `BoardStore` has no
read-only mode: every operation goes through `_connect()`, which calls
`_ensure_ready()` first (`store.py`). That method creates the parent directory
(`0o700`) if missing, opens the file read-write, switches it to WAL
(`_enable_wal`), runs `executescript(_SCHEMA)` and `PRAGMA user_version=2`, and
`_harden()` chmods the database and its `-wal`/`-shm` sidecars to `0o600`. A
database opened `chmod 0444` therefore fails with `BoardStorageError`
(T54 re-ran it: `cannot open the board database ... attempt to write a
readonly database`). Status: **EXTERNAL (hub)** — see §10 item 5b.
Consequences, all part of the design:

- Run the reconciler as the **same OS user** as the hub daemon, with write
  access to the database, its directory and the WAL sidecars. A different user
  cannot pass `_harden()`.
- **Version skew:** the schema statements are `CREATE ... IF NOT EXISTS`, but
  `PRAGMA user_version` is set unconditionally. A reconciler built against a
  different `toolregistry-hub` than the daemon would rewrite `user_version`;
  pin both to one version.
- **Wrong path hazard:** pointed at a path that does not exist, `_ensure_ready`
  *creates* an empty board there, and the reconciler would then seed an empty
  snapshot. The reconciler must check that the file exists before constructing
  the store and refuse to start otherwise.

Alternatives considered: (1) open SQLite itself with `file:<path>?mode=ro`,
bypassing `_ensure_ready`. That avoids the write requirement but re-implements
`list_entries`/`list_projects` SQL and `_row_to_entry` against schema version 2
(`SCHEMA_VERSION`), duplicating hub-owned logic, and SQLite WAL readers
normally still need access to the `-shm` file **[unverified here]**. Not
chosen for phase 1. (2) Ask the hub for a read-only store mode (§10, item 5b);
this is the clean fix and replaces the write requirement when it lands.

This couples the bridge *service* to the hub package and to being on the same
host as the file; Mansio's own packages take no hub dependency, so the
reconciler lives outside them. If the hub is remote, there is no structured
read path and the reconciler cannot run until the hub adds one (§10).

**Deployment: the hub environment, not just the file.** Importing
`toolregistry_hub.BoardStore` executes `toolregistry_hub/__init__.py`, which
imports the full hub (`toolregistry`, `cloudpickle`, ...). T54 could not import
`BoardStore` in the mansio environment; the reconciler must run where the hub
package installs, or the hub must expose a board-only import path (§10 item
5d). Status: **EXTERNAL (hub)**.

**Classification** (no probing needed once archived projects are listed):

- a key present now and absent from the previous snapshot -> `project_created`
  (revision `created_at` from the project record);
- a key present in both snapshots with a different `created_at` -> a
  force-delete followed by a same-key recreate: emit `project_deleted` with
  the old `retired_at` and `project_created` with the new `created_at` once
  `get_retired_project` exists (§10 item 5a); until then it is invisible
  unless the name changed;
- a key present with `archived_at` newly set -> `project_archived`;
- a key absent from the list -> `project_deleted` (force-delete; revision
  `retired_at`, see §5.2 and §10 item 5a);
- a key present with a different `name` -> `project_renamed`, **including for
  an already archived project**, because `include_archived=True` lists it;
- an entry whose `deleted_at` newly became non-null -> `deleted`; any other
  changed `updated_at` -> `edit`/`status`/`assignee` (best-effort from the
  changed fields);
- a new entry whose `deleted_at` is already non-null was created and deleted
  between scans: emit nothing (do not announce it as `created`).

`archive_project` changes only `projects.archived_at`/`updated_at` (no entry
row), and `projects.updated_at` is bumped by every `update_entry`, so it is
never used as a project revision marker.

**Seeding.** On the first run there is no baseline, and treating an empty
snapshot as "everything is new" would announce every entry. The first scan
therefore **records the snapshot without publishing**, persisted locally. This
is a deliberate at-most-once skip; its implemented analog in this repository is
the tmux bridge's silent first arm (`_arm` in
`packages/mansio-client/src/mansio_client/agent/tmux_bridge.py`), not
`mansio-agent watch`, which has no arm-at-head option on this base. A later run
whose snapshot file is missing or unreadable reseeds and says so on stderr
rather than flooding the channel. Entries and projects created after seeding
are announced: a newly observed project as `project_created` (key
`#created@<created_at>`), and each new entry as `created`
(`<ref>@<updated_at>`). A project created and force-deleted between two scans
is still invisible (see Limits).

**Limits** (stated, not hidden): an archive/rename that is reverted between
two scans produces no event (the final state matches the snapshot); an entry
created and deleted between scans is visible only as an already-deleted row
and is ignored, so it produces no event; there is no actor. A force-delete
followed by a same-key recreate between scans is detectable from a changed
`created_at` and yields delete+create once `retired_at` is readable; without
that read it is invisible unless the name changed. Archived and force-deleted
are terminal in `BoardStore` (no unarchive method): archive has one fixed key,
and each force-delete has its own `retired_at` revision, so the project event
keys in §5.2 are stable.

Ordering rule (both A and B): **write the board first, publish second.** If
publishing fails the board is still correct and B repairs the gap; the reverse
order would announce a change that may not exist.

### 5.2 Idempotency

Mansio has no publish-time idempotency: `Bus.publish` always creates a new
message (no dedup or key parameter found in `bus.py`; the only "dedup" in the
code is the per-sender compaction option). So idempotency is the bridge's job:

1. Entry events: `board_event = "<board_ref>@<updated_at>"`. The hub's
   microsecond `updated_at` advances on every change, so each revision has a
   distinct key, and one revision always has the same key. Project events have
   no entry, so their keys carry a hub-owned revision (or the rename name):
   - created: `board:<KEY>#created@<created_at>` (`create_project` returns
     `created_at`);
   - archived: `board:<KEY>#archived` (archive is terminal; fixed and
     idempotent);
   - force-deleted: `board:<KEY>#deleted@<retired_at>`;
   - renamed: `board:<KEY>#renamed@<new_name>`.

   These are **event keys** (the value of `board_event`), not references: a
   reference is `board:<KEY>` or `board:<KEY>/<KEY>-<n>` (§3.1) and never
   contains `#` or `@`. Grammar:
   `^board:[A-Z][A-Z0-9]{0,9}#(archived|created@.+|deleted@.+|renamed@.+)$`.
   `project_event_key` refuses to build a created/deleted key without its
   revision. The revision is the hub value, never the scan or call time: a
   writer helper and the reconciler must derive the same key.

   **Why delete now needs a revision.** A fixed `#deleted` key made a
   delete/recreate/delete sequence collapse into one event (T54 reproduced the
   suppression). `retired_at` is the per-retirement revision. It is stored in
   `retired_projects` but `archive_project(force=True)` still returns only
   `{key, archived, deleted_entries}`; the helper is ready and the reconciler
   must not guess a timestamp. Until the hub returns `retired_at` (§10 item
   5a), no compliant `project_deleted` event can be emitted. This is the one
   T61 change that depends on a hub interface.

   **Migration.** No deployed writer or reconciler emitted the old fixed
   `#deleted` key: T54 was a scratch spike against a throwaway server. If any
   prototype message exists, it remains historical; consumers dedupe by exact
   `board_event`, so it is not re-read as the new key. Do not backfill or
   re-emit historical deletes; the next force-delete uses
   `#deleted@<retired_at>`. A rename back to an earlier name is still
   suppressed by the name-based rename key; that accepted limit remains.
2. Before publishing, A and B check `mansio_read(channel, task=<entry>,
   limit=<dedupe_limit>, include_own=True)` (project events: `project=<KEY>`;
   client form `channel_read(..., include_own=True)`) for an existing
   `metadata.board_event` equal to the key and skip if found. The helper
   exposes this as `already_announced(..., limit=...)` and
   `notify_board_event(..., dedupe_limit=...)`; the default is
   `DEDUPE_LIMIT = 50` newest matching messages. The check covers **every
   channel the event will be published to**: the project channel and, for an
   assignment, the computed DM channel, so a helper rerun cannot re-send the
   DM.

   The window is finite: once more than `limit` matching messages are newer
   than an event, the event is no longer inspected and a rerun can publish it
   again. This is a best-effort check, not a lock; two publishers racing can
   both publish. Size `dedupe_limit` to the channel's traffic between scans
   (or reruns), and keep consumers deduping on `board_event`.
3. Consumers must therefore treat `board_event` as the dedupe key and ignore a
   repeat. Duplicate delivery is a design assumption, not an error (§7).
4. B may **coalesce**: several revisions between two scans produce one event
   for the newest `board_rev`.

#### 5.2.1 T54 gap disposition

T54 (feasibility spike, 29/29 checks) found the gaps below. "FIXED (helper)"
means this repository's `mansio_client.board` or this document now handles it;
"EXTERNAL (hub)" means the remaining work is in `toolregistry-hub`, with the
exact interface asked for.

| T54 gap | Status | Resolution / exact ask |
| --- | --- | --- |
| Delete/recreate/delete collapse | FIXED (helper) + EXTERNAL (hub) | Helper: `#deleted@<retired_at>`, `#created@<created_at>`, `project_created`, and `project_event_key` rejects a missing revision. Hub: the writer needs `retired_at` in `archive_project(force=True)`'s result; the reconciler needs `get_retired_project(key) -> {key, next_seq, retired_at}` (or `list_retired_projects()`), because it sees only the project's absence and `retired_projects` has no store read. Until then a reconciler cannot emit a compliant `project_deleted`. |
| No project-created event | FIXED (helper) | `PROJECT_CHANGES` includes `project_created`; `project_event_key` uses `created_at`; `build_envelope` accepts it as `kind=status`; §5.1.1 announces a new project plus its entries. |
| `BoardStore` has no read-only mode | EXTERNAL (hub) | `BoardStore(db, read_only=True)` opens `mode=ro` and skips `_ensure_ready`'s create/WAL/schema/chmod. T54 evidence: a `chmod 0444` copy fails `BoardStorageError: ... attempt to write a readonly database`. Until then run as the hub's OS user with write access. |
| `user_version` skew | EXTERNAL (hub) | A read-only open must verify `PRAGMA user_version == SCHEMA_VERSION` and raise on mismatch instead of rewriting it; or the reconciler pins the exact hub package version. `_ensure_ready` currently sets `user_version` unconditionally. |
| Dedupe window / race | FIXED (helper, best-effort) | `already_announced(limit=...)` and `notify_board_event(dedupe_limit=...)`; default 50, documented saturation and race; consumers dedupe on `board_event`. No hub change. |
| Full scan / blind spots | EXTERNAL (hub) | `list_entries(updated_since=...)` (and, if cheap, `list_projects(updated_since=...)`) or a change feed. Until then: an archive/rename reverted between scans is invisible; an entry created+deleted between scans is visible only as a deleted row and must be ignored; a force-delete+same-key recreate is detectable from a changed `created_at` only once `retired_at` is readable. |
| Hub-environment import | EXTERNAL (hub) | A board-only import path that does not execute the full `toolregistry_hub/__init__.py` (`toolregistry`, `cloudpickle`, ...), e.g. a `toolregistry_hub.board` package with no top-level side effects, or a documented `[board]` extra. T54 could not import `BoardStore` in the mansio env. |
| Wrong-path hazard | FIXED (reconciler, documented) | The reconciler checks `Path.exists()` before constructing `BoardStore`, refuses to start, and creates nothing. The helper never touches the board. |
| `projects.updated_at` is not a project revision | FIXED (documented) | Never use it; it is bumped by every entry update. Use `archived_at` and the revision-bearing keys above. |
| Archived projects invisible to the tool surface | FIXED (design) / EXTERNAL (tool surface) | The reconciler uses `BoardStore.list_projects(include_archived=True)` (exists). `BoardTools.list_projects` still drops archived projects; the tool-surface ask is §10 item 5. |
| Rename key has no revision | ACCEPTED (T61 keeps it) | `#renamed@<new_name>`: rename A->B->A and two renames to the same name collapse. The hub `rename_project` returns `updated_at`; a future `#renamed@<new_name>@<updated_at>` would remove the limit but is out of T61 scope. |
| No actor/origin | EXTERNAL (hub) | An actor/origin field on writes (or a post-commit hook naming the caller); required before the back-direction loop guard (§5.3 rule 4). |
| DM only for a valid user id | FIXED (documented) | Free-text assignees get the project channel only; a project event never takes an assignee DM. |
| Dedupe is not a lock | FIXED (documented) | Duplicate delivery is an assumption; consumers must dedupe on `board_event`. |

### 5.3 Loop prevention

Direction is one way: **board -> Mansio notification**. The rules that keep it
that way:

1. A notification (`origin="board"`) never causes a board write by the bridge.
   An agent may react by calling a hub tool; that creates a *new* revision and
   a *new* `board_event`, which is a legitimate new fact, not a repeat.
2. Status/edit/delete notifications are `FYI_ONLY`; only an assignment is
   `REQUIRES_RESPONSE`. An agent must not answer an `FYI_ONLY` notification
   with another board write unless its own task logic requires one. This stops
   two agents from ping-ponging statuses.
3. The reconciler ignores Mansio traffic entirely (it reads the board only), so
   it cannot see or amplify its own output.
4. **Conditional, and not implementable today.** If the board is ever bridged
   *back* (hub subscribing to Mansio), the loop guard needs the board to say
   which writes came from the bridge. The hub has no actor or origin column
   and no change feed (§1), so a reconciler or hook cannot label a revision as
   bridge-made. Until the hub provides one of (a) an actor/origin field on
   writes, or (b) a change feed that names the caller (§10, items 3 and 4), the
   back-direction **must not be built**. When it is, the rule is: every
   ingested message with `origin="board"` is dropped; anything the bridge
   writes is tagged with the hub-provided origin; and the `board_event` key is
   checked before publishing so the echo is recognised.
5. The helper never publishes for a revision whose `board_event` it has already
   seen in the channel (§5.2), including its own earlier publish. `mansio_read`
   defaults to `include_own=False`, which would hide that earlier publish, so
   the check must pass `include_own=True` (MCP) or `channel_read(...,
   include_own=True)` (client).

## 6. Query path

Agents **ask the board, never scan channels**. A notification is a pointer; the
answer comes from `board-get_entry` (structured), or `board-list_entries` /
`board-view` (markdown for reading, not for machine diffing: see §1).
Reading the `tasks` channel to reconstruct task state is out of contract.

Helper surface (names and signatures only; **no implementation in this PR**).
Exact placement (`mansio-agent` subcommand versus a separate package) is open;
the 14 stable MCP tool names and required arguments do not change.

```
mansio-board get <ref>                         -> entry JSON from board-get_entry
mansio-board list [--project KEY] [--status S] -> board-list_entries
mansio-board create <project> <title> [--assignee A] [--status S] [--priority P]
mansio-board assign <ref> <assignee>
mansio-board move <ref> <status>
mansio-board comment <ref> <text>              -> Mansio thread reply (no hub tool)
```

```python
def board_ref(project: str, entry: str) -> str: ...
def parse_board_ref(ref: str) -> tuple[str, str | None]: ...  # (project, entry or None); raises ValueError
def notify_board_event(
    client: MansioClient, ref: str, change: str, *, event_key: str,
    rev: str | None = None,                      # entry events only
    channel: str | None = None,                  # None: project-to-channel map, then "tasks"
    to: str | None = None, intent: str | None = None,
    hint: dict[str, str] | None = None, correlation: str | None = None,
) -> str | None: ...                                       # message id, or None if already announced
```

Write helpers do hub call -> publish; read helpers never publish.
Credentials for the hub call come from the helper's own configuration, never
from a Mansio message **[hub transport/auth: unverified]**.

## 7. Failure modes

| Failure | Behaviour | Mitigation |
| --- | --- | --- |
| **Hub down** on a write | Helper fails before publishing; nothing is announced. | Do not publish on failure; surface the error; no local queue of unwritten board changes. |
| Hub down on read | Query fails; Mansio history is **not** a fallback for state. | Retry; the last notification's `board_hint` is advisory and must not be acted on blindly. |
| Hub down during a reconciler scan | Scan is skipped; snapshot unchanged. | Next scan produces the missed events (coalesced). |
| Write succeeded, publish failed | Board correct, no notification. | Reconciler (B) emits it by `board_event`. |
| **Entry deleted (soft delete)** | `get_entry` returns the entry with `deleted_at`; `update_entry`/`update_status`/second `delete_entry` raise `BoardNotFound`. | A `deleted` notification is emitted; consumers treat a reference whose `deleted_at` is set as closed, and never reuse the id (never reused by the hub). |
| Entry never existed / project force-deleted | `BoardNotFound`; a force-deleted key is retired, so a recreated project continues numbering and an old ref cannot alias. | Report "reference no longer resolves"; do not retry. |
| Project archived | Writes raise `BoardValidation`; reads work. | Helper surfaces the error; no notification for the failed write. |
| **Duplicate delivery** | Possible: racing publishers (§5.2), reconciler restart, or Mansio's at-most-once pull being retried by a human. | Dedupe on `board_event`; notifications are idempotent by construction (pointer + hint, no commands). |
| Missed delivery | Possible with at-most-once pull. | The board is authoritative; an agent that suspects a miss lists its assigned entries from the board. |
| **Permission mismatch** | The board has no per-caller authorization at the store and a shared admin token for the browser (§1); Mansio has per-channel ACLs. A reader of `tasks` can learn an entry exists without board access, and an agent with hub access can change entries in a project it cannot see in Mansio. | Notifications carry only reference, change kind and a status hint; no title/content. Mansio ACLs gate *who is told*, not *who may edit*; the bridge makes no authorization claim. Per-project channels via the project-to-channel map (§4) are the way to scope who is told. Real board authorization is a hub concern **[unverified]**. |
| Assignee is not a Mansio user | DM cannot be addressed. | Fall back to the project channel; never invent a user id from free text. |
| Clock / `updated_at` tie | Two revisions with the same microsecond are not expected (server timestamp, one write per revision), but a coalesced scan can skip one. | Event key is per revision; coalescing is allowed to drop intermediate revisions. |
| Metadata too large | Mansio rejects metadata over 16384 bytes. | Envelope is a few hundred bytes; `board_hint` is limited to one field. |

## 8. Migration of the existing `tasks` channel

Today a task is a Mansio message in `tasks` whose metadata carries free-form
tags (`label`, `assignee`, `reviewer`, `branch`, `acceptance`, `deliverable`,
or the v1 tag block with `kind=task`, `task=<name>`). Examples in the channel
include `agent-tmux-bridge` and `T3`. Queue claim is separate from this and
does not read these tags or `msg_type`: `queue_claim` in
`packages/mansio/src/mansio/backends/sqlite.py` selects on **status only**
(`status = 'unclaimed'` or an expired `claimed` lease, `ORDER BY id ASC`). A
message is claimable when it was written as a queue item
(`store_queue()` writes `status='unclaimed'`, whatever its `msg_type`, e.g. a
`queue_publish` with `msg_type=chat`); a message published normally gets
`status=NULL` and is not claimable even if its `msg_type` is `task`. The
2026-12-05 report of an unclaimable task row (a peer's STATUS said the row was
`msg_type=chat` with `metadata.kind=task`) is **unconfirmed (未确认)**: the
status-based rule makes a normally published row unclaimable whatever its
`msg_type`, which is consistent with the report, but the actual row's `status`
was not inspected.

Compatibility note: today `metadata.task` holds a free-form task name; in the
envelope it holds an entry id (`KAN-12`). A filter such as
`mansio_read(task="agent-tmux-bridge")` keeps working on legacy messages but
will not find the board entry, and `task="KAN-12"` will not find legacy
messages. The import (phase 3) writes the legacy name into the board entry's
`content` and `labels` (`legacy:<name>`) so the two are linkable.

Phases:

0. **No change.** Everything stays as is; this document is the plan.
1. **New tasks are born on the board.** The coordinator creates the entry with
   `board-create_entry` and posts one *reference message* (§3) in `tasks`.
   The old free-form task message is no longer created.
2. **Legacy messages stay archive-only.** Existing `tasks` messages are not
   rewritten, deleted or backfilled. They remain readable with `mansio_read`
   as history; no code path treats them as live state.
3. **Optional one-shot import** of still-open legacy tasks (operator decision):
   one board entry per open task, with the original message id written into
   `content` as text. It cannot go in `links`: `normalize_links` accepts only
   `http://` and `https://` URLs. The import then posts a reference message
   whose `parent_id` is the legacy message when it is in the same channel.

Field mapping for the optional import:

| Legacy field | Board field | Note |
| --- | --- | --- |
| `metadata.task` / task title | `title` | trimmed to 200 characters (`MAX_TITLE`) |
| payload body | `content` | |
| `metadata.assignee` | `assignee` | free text |
| `metadata.reviewer` | `labels` entry `reviewer:<user>` | no reviewer field in the board |
| `metadata.priority` (`P0`/`P1`...) | `priority` | `p0..p3` aliases exist (`PRIORITY_ALIASES`) |
| `branch`, `deliverable`, `acceptance` | `content` text | no dedicated fields |
| open / claimed / done | `todo` / `in_progress` / `done` | `STATUSES` |

Claim/lease for non-board work queues is unchanged; for board entries,
`assignee` plus `in_progress` replaces "claimed". The queue stays for
fungible work items that do not need a board card.

Rollback: stop the helper and reconciler; the board keeps working and `tasks`
returns to free-form messages. Nothing was deleted from either side.

## 9. Acceptance tests (for the implementation, not this PR)

1. `parse_board_ref` round-trips; rejects names, mismatched key prefix, and
   `KAN-0`; accepts lower case and returns upper case.
1a. `project_event_key` round-trips `#created@<created_at>` and
   `#deleted@<retired_at>`, rejects a missing revision, and `parse_event_key`
   rejects the old fixed `#deleted`/`#created` forms. `build_envelope` accepts
   `project_created` as `kind=status` and rejects a key for a different change.
2. Each write helper: hub call first, then exactly one notification with the
   expected `kind`, `task`, `board_event`; a failing hub call publishes nothing.
3. A second helper run for the same revision does not publish (event check);
   a republished duplicate is ignored by a consumer. The dedupe window is
   explicit: 51 newer matching messages evict an old key at the default
   `limit`, and a larger `dedupe_limit` still finds it.
4. Reconciler against a real `BoardStore` temp DB: create project, create
   entry, move, edit, delete, archive each yield one event; two edits between
   scans yield one coalesced event; a browser-style write (direct
   `BoardStore`) is announced.
5. An `origin="board"` message is never re-ingested; an `FYI_ONLY`
   notification does not trigger a board write in the helper.
6. Soft-deleted entry: `get` reports `deleted_at`; `move` fails and publishes
   nothing; the id is not reused after force-delete and recreate.
7. Notification metadata contains no title/content and stays under
   `MAX_METADATA_BYTES`.
8. Assignee that is not a valid Mansio user id yields a channel notification
   and no DM; a helper rerun does not re-send an assignment DM.
9. Reconciler seeding: the first run against a populated board publishes
   nothing and persists the snapshot; a lost snapshot file reseeds with a
   stderr notice instead of announcing every entry.
10. Project events against a real temp `BoardStore` read with
    `list_projects(include_archived=True)`: create yields one
    `project_created` with `#created@<created_at>`; archive yields one
    `project_archived`; force-delete yields one `project_deleted` with
    `#deleted@<retired_at>`; a rename (including of an archived project)
    yields one `project_renamed`; each carries a `board:<KEY>` reference and
    its §5.2 event key, and a second scan publishes nothing. Delete/recreate/
    delete yields two distinct `project_deleted` keys. An entry created and
    deleted between scans yields no event; a force-delete + same-key recreate
    between scans yields delete+create once `get_retired_project` exists and
    the `created_at` changed.
10a. A writer helper and the reconciler observing the same create/force-delete
    compute the identical `board_event` key from the same hub `created_at`/
    `retired_at`, and only one message is published. The reconciler must not
    substitute its scan time.
10b. The reconciler calls only `BoardStore.list_entries` and
    `list_projects` and performs no board mutation: dump `projects`,
    `retired_projects` and `entries` before and after a run and assert the
    dumps are equal, and assert no `BoardStore` method other than those two
    (and `path`) is called. A read-only database file is **not** used as the
    test double: `BoardStore` cannot open one (§5.1.1). The force-delete case
    is skipped with a named `retired_at` blocker until §10 item 5a lands; the
    helper-level key tests cover the grammar meanwhile.
10c. The reconciler refuses to start, and creates nothing, when the database
    path does not exist.
10d. `already_announced` and `notify_board_event` reject `limit`/`dedupe_limit`
    below 1; a project event with an assignee DM target is rejected.
11. The back-direction loop guard is absent: no code path ingests Mansio
    messages into the board (asserted until the hub provides an origin field).
12. Legacy `task="agent-tmux-bridge"` filters keep returning legacy messages;
    imported entries carry the `legacy:<name>` label.

## 10. Requests to the hub (not assumed)

1. A comment operation, or an explicit statement that comments live elsewhere.
2. `list_entries(updated_since=...)` (and, if cheap,
   `list_projects(updated_since=...)`) so the reconciler need not full-scan.
   Until then an archive/rename reverted between scans, an entry created and
   deleted between scans, and a force-delete+same-key recreate between scans
   are invisible (§5.1.1 Limits).
3. An actor/origin field (or a documented way to pass one) on writes. Required before the back-direction loop guard (§5.3 rule 4) can exist.
4. Optionally, a post-commit event hook that names the caller (option C); also satisfies item 3 for rule 4.
5. Structured reads on the tool surface: add `updated_at`/`deleted_at` to the list output (or a JSON-returning list), expose `BoardStore.list_projects(include_archived=True)` and `BoardStore.get_project` (both already exist in the store), and expose `rename_project`. Without this the reconciler must import `BoardStore` on the hub host (§5.1.1).
5a. Return `retired_at` from `archive_project(force=True)` (it is already
    stored in `retired_projects`) for the writer helper, **and** add
    `get_retired_project(key) -> {key, next_seq, retired_at}` (or
    `list_retired_projects()`) for the reconciler, which sees only the
    project's absence from `list_projects`. Both are required for the
    `#deleted@<retired_at>` key (§5.2). `create_project` already returns
    `created_at`, so `#created@<created_at>` needs no change.
5b. A read-only store mode (for example `BoardStore(db, read_only=True)` that
    skips `_ensure_ready`'s create/WAL/schema/chmod and opens `mode=ro`), so a
    reconciler needs no write access. T54 evidence: a `chmod 0444` copy fails
    `BoardStorageError: ... attempt to write a readonly database` (§5.1.1).
5c. A version guard on that read-only open: verify
    `PRAGMA user_version == SCHEMA_VERSION` and raise on mismatch instead of
    rewriting it; or expose `SCHEMA_VERSION` and let the reconciler pin the
    hub package version. `_ensure_ready` currently sets `user_version`
    unconditionally.
5d. A board-only import path: `import toolregistry_hub.BoardStore` executes the
    full hub `__init__` (`toolregistry`, `cloudpickle`, ...). A
    `toolregistry_hub.board` package with no top-level side effects, or a
    documented `[board]` extra, lets the reconciler run in a minimal
    environment (§5.1.1).
6. A statement of the MCP daemon's authentication and of per-project access.
7. Document that `projects.updated_at` is bumped by every entry update and is
   not a project revision; the reconciler must use `archived_at` and the
   revision-bearing keys above.

## Not verified

- The hub MCP daemon's transport, authentication and any per-project access
  control (`toolregistry_hub/server/` was not read).
- Whether any process other than the MCP tools and `BoardAdminExtension`
  writes the board database.
- Behaviour of `BoardAdminExtension` beyond its route list and the shared
  `BoardStore` (it was outlined, not read line by line).
- The `agent-tmux-bridge`-style free-form task metadata beyond the messages
  read in `tasks` on 2026-12-05.
- Anything about the other service-plane documents (exchange/state/record);
  they are not in this repository.
