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
tag block carries `project` and omits `task`.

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
- `kind` is `task` for create/assign (the entry needs someone's attention) and
  `status` for transitions and other edits. No new `kind` value is needed.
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
| **B. Reconciler**: a service identity (e.g. `board-bridge`) periodically takes a snapshot of entries `(id, updated_at, deleted_at)` and of projects `(key, name, state)` and diffs it against the previous one (§5.1.1). | every writer, including the browser | latency = poll interval; full scan because there is no `since` filter; cannot tell who acted; a project rename that is undone between two scans | no (an `updated_since` filter would help) |
| **C. Hub-side hook**: the store emits an event after commit. | everything, immediately | n/a | **yes** (new hub feature) |

Recommendation: **A first, B as the safety net, C as the clean end state if the
hub owner agrees.** A gives immediate, attributed notifications (the helper
knows its own Mansio `sender`); B reports every change that is still visible at scan time and
covers the browser for entry and project changes that survive until the next
scan (coalescing and the limits in §5.1.1 apply). Both produce the same
`board_event` key, so they cannot double-announce.

#### 5.1.1 Reconciler snapshot and project events

Entries: `BoardTools.list_entries(include_deleted=True)` (all projects) gives
`id`, `updated_at`, `deleted_at`. Projects need separate handling because
`BoardTools.list_projects` calls `store.list_projects()` with the default
`include_archived=False`: **an archived project disappears from that tool's
output**, and `archive_project` changes only `projects.archived_at` and
`projects.updated_at` (no entry row changes). `projects.updated_at` is also
bumped by every `update_entry`, so it is not a project-only revision marker.
The reconciler therefore keeps a project snapshot `(key, name, state)` where
`state` is `active`, `archived` or `gone`, and classifies a project that has
left `list_projects` by probing `list_entries(project=KEY)`:

- the call succeeds -> the project exists but is archived -> `project_archived`;
- it raises `BoardNotFound` (`_find_project`) -> force-deleted ->
  `project_deleted`;
- a project still listed with a different `name` -> `project_renamed`.

Seeding: on the first run there is no baseline, and treating an empty snapshot
as "everything is new" would announce every entry. The first scan therefore
**records the snapshot without publishing**, persisted locally, a deliberate
at-most-once skip like `mansio-agent watch --arm-at-head`. A later run whose
snapshot file is missing or unreadable repeats the seed and says so on stderr
rather than flooding the channel. Entries and projects created after seeding
are announced as `created`.

Limits (stated, not hidden): an archive/rename that is reverted between two
scans, or an entry created and deleted between two scans, produces no event;
there is no actor; a force-delete followed by a same-key recreate between two
scans looks like the project still being listed, and is reported only if its
name changed. Archived and force-deleted are terminal in the tools exposed
(`BoardStore` has no unarchive), which is what makes the project keys in §5.2
safe.

Ordering rule (both A and B): **write the board first, publish second.** If
publishing fails the board is still correct and B repairs the gap; the reverse
order would announce a change that may not exist.

### 5.2 Idempotency

Mansio has no publish-time idempotency: `Bus.publish` always creates a new
message (no dedup or key parameter found in `bus.py`; the only "dedup" in the
code is the per-sender compaction option). So idempotency is the bridge's job:

1. Entry events: `board_event = "<board_ref>@<updated_at>"`. The hub's
   microsecond `updated_at` advances on every change, so each revision has a
   distinct key, and one revision always has the same key.
   Project events (no entry, and `projects.updated_at` is not a usable marker,
   §5.1.1):
   - archived: `board:<KEY>#archived` (terminal; the tools have no unarchive);
   - force-deleted: `board:<KEY>#deleted@<retired_at>` when the hub exposes it,
     else `board:<KEY>#deleted@<detected_at>` (UTC time of the scan that saw it);
     a same-key recreate-and-delete later gets a different time;
   - renamed: `board:<KEY>#renamed@<new_name>`. A rename back to an earlier
     name reuses that key and is suppressed; this is accepted and listed as a
     limit.
2. Before publishing, A and B check `mansio_read(channel, task=<entry>, limit=N)`
   (project events: `project=<KEY>`) for an existing `metadata.board_event`
   equal to the key and skip if found. The check covers **every channel the
   event will be published to**: the project channel and, for an assignment,
   the computed DM channel, so a helper rerun cannot re-send the DM.
   This is a best-effort check, not a lock: two publishers racing can both
   publish.
3. Consumers must therefore treat `board_event` as the dedupe key and ignore a
   repeat. Duplicate delivery is a design assumption, not an error (§7).
4. B may **coalesce**: several revisions between two scans produce one event
   for the newest `board_rev`.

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
   seen in the channel (§5.2), including its own earlier publish.

## 6. Query path

Agents **ask the board, never scan channels**. A notification is a pointer; the
answer comes from `board-get_entry`, `board-list_entries` or `board-view`.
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
2026-12-05 report of an unclaimable task row is explained by the second case,
not by `chat`.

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
2. Each write helper: hub call first, then exactly one notification with the
   expected `kind`, `task`, `board_event`; a failing hub call publishes nothing.
3. A second helper run for the same revision does not publish (event check);
   a republished duplicate is ignored by a consumer.
4. Reconciler against a real `BoardStore` temp DB: create, move, edit, delete,
   archive each yield one event; two edits between scans yield one coalesced
   event; a browser-style write (direct `BoardStore`) is announced.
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
10. Project events against a real temp `BoardStore`: archive (project leaves
    `list_projects`, `list_entries(project=KEY)` still works) yields one
    `project_archived`; force-delete yields one `project_deleted`; a rename
    yields one `project_renamed`; each carries a `board:<KEY>` reference and
    its §5.2 key, and a second scan publishes nothing.
11. The back-direction loop guard is absent: no code path ingests Mansio
    messages into the board (asserted until the hub provides an origin field).
12. Legacy `task="agent-tmux-bridge"` filters keep returning legacy messages;
    imported entries carry the `legacy:<name>` label.

## 10. Requests to the hub (not assumed)

1. A comment operation, or an explicit statement that comments live elsewhere.
2. `list_entries(updated_since=...)` so the reconciler need not scan.
3. An actor/origin field (or a documented way to pass one) on writes. Required before the back-direction loop guard (§5.3 rule 4) can exist.
4. Optionally, a post-commit event hook that names the caller (option C); also satisfies item 3 for rule 4.
5. Expose `rename_project` and `include_archived` (or a `get_project`) through `BoardTools` so the reconciler sees project state without probing (§5.1.1).
6. A statement of the MCP daemon's authentication and of per-project access.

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
