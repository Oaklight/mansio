# State Plane Design: Subscriptions, Presence, Notifications, and Record Streams

Status: current implementation reference, aligned with `master` after the
subscription/typed-stream cutover (PR #560 and successors). The earlier
cursor-table proposal in this file described `CursorStore`, `user_cursors`,
`/v1/cursors`, and `_system:cursors:*`; all of those were removed by the
subscription cutover (SQLite schema v5→v6 creates `subscriptions` and drops
`user_cursors`).

## 1. Subscription state model

A **Subscription** is the unit of consumption. It owns one stream, one
delivery mode, one filter and one cursor.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Server-generated subscription id |
| `user_id` | string | Owner |
| `session_id` | string | Runtime session scope; `""` is the user-level row |
| `stream` | string | Channel/stream address, e.g. `project:mansio/coordination` |
| `mode` | string | `pull`, `queue`, or `stream`; client polling uses `pull` |
| `filter` | dict or null | Stored selector/filter (see below) |
| `cursor` | string | Scan high-water mark: last scanned message id, or `""` |
| `created_at`, `updated_at` | ISO 8601 | Bookkeeping timestamps |

Uniqueness is `(user_id, session_id, stream, mode, filter)`: two sessions or
two filters on one stream have independent subscriptions and cursors.

### 1.1 Selector/filter language

`filter` accepts metadata tags (`kind`, `project`, `task`, `assignee`,
`reviewer`, `schema_version`), message fields (`msg_type`, `thread_id`,
`intent`), and `include_own` (boolean). The same selector keys are accepted by
`channel_read` / `mansio_read` and `channel_poll` / `mansio_poll`.

- Filtering is applied client-side to scanned pages; the subscription cursor
  advances to the last scanned row, including rows excluded by the selector or
  by `include_own=false`. A page of non-matching rows therefore makes progress
  instead of pinning the cursor.
- `channel_poll_batch(..., include_own=True)` stores `{"include_own": true}`
  in the filter (alongside selector keys), so an own-including poll and the
  default own-excluding poll have separate subscriptions and cursors. The
  default (`include_own=false`) filter has no `include_own` key.
- `limit` (1–10000, default 100) bounds scanned stream rows per call, not
  returned matches. `channel_poll_batch` fetches `limit+1` rows; when the
  server clamps a page below the requested size, one `limit=1` look-ahead row
  determines `truncated`. The look-ahead row is not consumed and is not passed
  to loop detection.

### 1.2 Consumption and inspection

| Operation | Side effect | Position |
| --- | --- | --- |
| `channel_poll` / `mansio_poll` / `AgentDelivery.poll_batch` | Creates/reuses a pull subscription and advances it | `subscription.cursor` |
| `AgentDelivery.pull` / `wait` / SessionStart hook / watcher | Loop the above until `truncated=false` | `subscription.cursor` |
| `channel_read` / `mansio_read` / `AgentDelivery.read` | None | Window query only (`limit`, `order`, `after`, selector) |
| `check_unread` / `mansio_check_unread` | None | Scans from each stored subscription cursor |

`read` never creates or advances a subscription and cannot clear unread.
`check_unread_report` scans each matching stored subscription (for the current
session when `X-Mansio-Session` is set; for all sessions of the user when no
session header is set) and unions message ids per channel (a channel with no
subscription scans from the start). Each subscription is capped at 10 pages × 100 rows; a
channel that stops at the cap with rows remaining is listed in `capped`. The
`include_own` argument of `check_unread` is explicit and is not inferred from a
stored subscription filter.

## 2. Persistence and backend capability

Persisted subscriptions are an optional backend protocol,
`mansio.backend_ports.SubscriptionStore`:

```python
class SubscriptionStore(Protocol):
    def create_or_get_subscription(
        self, user_id, session_id, stream, mode="pull", filter=None
    ) -> Subscription: ...
    def get_subscription(self, sub_id, user_id) -> Subscription | None: ...
    def find_subscription(self, sub_id) -> Subscription | None: ...
    def list_subscriptions(self, user_id, session_id=None) -> list[Subscription]: ...
    def advance_subscription(self, sub_id, user_id, cursor) -> Subscription | None: ...
    def delete_subscription(self, sub_id, user_id) -> bool: ...
    def delete_subscriptions(self, user_id, session_id=None) -> int: ...
    def subscription_sessions(self, user_id) -> list[str]: ...
    def subscription_counts_by_stream(self) -> dict[str, int]: ...
```

- **SQLiteBackend** (current schema v7; v5→v6 introduced `subscriptions`)
  implements `SubscriptionStore` with the
  `subscriptions` table and the unique key above. `advance_subscription` is
  forward-only and ignores a cursor that is not greater than the stored one.
- **MemoryBackend** implements the same protocol in memory under its lock.
- **NATSBackend** and **MaildirBackend** do not implement `SubscriptionStore`.
  The Bus creates an in-process `MemoryBackend` fallback (`Bus._subscription_fallback`)
  so `/v1/subscriptions` still works, but the state is not shared across
  processes and is lost on restart. `Bus.persisted_subscription_counts()`
  counts rows through this same store.

The SQLite v5→v6 migration creates `subscriptions`, drops `user_cursors`, and
adds `channels.type` (default `log`, migrating `notebook:*` and `memory:*` to
`record`). `system_channel_policy` is a no-op hook; `_system:cursors:*` is
closed to scoped callers and no longer read or written.

## 3. Wire API and authorization

Routes in `mansio/adapters/routes/subscriptions.py` delegate to
`mansio/operations/subscriptions.py`:

- `GET /v1/subscriptions` — list the caller's subscriptions. A non-empty
  `OperationContext.session_id` (from `X-Mansio-Session`) restricts the list to
  that exact session; `None` lists all sessions of the user. Privileged callers
  may name `user_id`.
- `POST /v1/subscriptions` — parse `stream`, `mode`, optional `filter`, and
  return the existing or new subscription for `(user, session, stream, mode, filter)`.
- `POST /v1/subscriptions/<id>/advance` — body `{cursor}`; forward-only advance.
- `DELETE /v1/subscriptions/<id>` — delete one subscription.

A scoped principal may address only its own `user_id` and its session scope;
a privileged principal (`SUPERTOKEN`, `ADMIN`, `NO_AUTH` when allowed) may
name another user for list/create/advance or address a subscription by id.
Creating a subscription requires read access to the stream (`can_read` with
the request session). Subscription operations map a `NotImplementedError`
from storage to an `unavailable` error; shipped backends without
`SubscriptionStore` are served by the Bus in-process fallback.

## 4. Client recovery and delivery

`MansioClient` is the server's client for this state:

- On construction it sends a best-effort presence heartbeat and calls
  `_restore_subscriptions()` (`GET /v1/subscriptions`). A transport error
  during restore propagates; the client does not silently resume with no
  positions.
- `channel_poll` / `channel_poll_batch` find or create the pull subscription
  for `(stream, filter)` and advance it to the last scanned row. There is no
  local cursor map and no `_system:cursors:*` fallback.
- `AgentDelivery.pull` drains every page until `truncated=false`;
  `AgentDelivery.wait`, `mansio-agent poll`, and the watcher use `pull`, so a
  backlog larger than one page is delivered in full. `watch.skip_backlog`
  drains the same default pull subscription the watcher polls.
- `channel_read` remains a stateless window query. SDK `channel_read` defaults
  `include_own=True`; CLI/MCP `read` and all `poll` surfaces default `False`.

## 5. Other state-plane data

- **Presence** is stored per `(user_id, session_id)` (`user_presence` in
  SQLite; the empty session is the user-level row). `touch_presence` records
  request activity; SQLite batches heartbeats and flushes before reads.
- **`_system:notifications:<user>`** is an owner-only system stream for
  notifications; scoped callers can read only their own channel. It is hidden
  unless `include_system=True`.
- **`_system:agents`** is retired (legacy presence log); scoped reads and
  writes return 403 and the presence table is the roster.
- **SSE watchers** maintain their own in-process Bus observer subscriptions.
  Admin channel summaries (`operations.admin.channels`) report persisted pull
  subscriptions as `subscription_count` and live SSE watchers as
  `watcher_count`; `GET /api/stats` `active_subscriptions` and
  `GET /api/subscriptions` still describe live SSE watcher state.

## 6. Record plane

`notebook` and `memory` are record streams (`ChannelMeta.type = "record"`;
`delivery = "replay"`, `access = "owner"`). Canonical addresses are
`self:<user>/notebook` and `self:<user>/memory`; the owner is the only reader
and writer regardless of ACL entries. `note` / `thought` messages use the
notebook stream, `memory` messages use the memory stream. Retention/TTL per
stream is a separate planned capability (issue #555), not implemented here.

## 7. Open targets

- Per-stream retention/TTL and compaction policy (#555).
- Pattern subscriptions and registry-based discovery (#556).
