# Account Layer, Phase 3 Design

Groups admin API follow-ups (T51): a user with tokens in several accounts may
join a group of any of them; delete reports `acl_entries_removed` from a new
`GroupStore.count_group_acl_entries`, which also counts orphan rows (entries of
a channel with no metadata row) that `delete_group` removes; `created_by` and
the audit `actor` record `admin` (or `no_auth`) for a session principal that
carries no user id, since a `Principal` does not carry the session.

Status update, groups admin API (T39): `operations/groups.py` and the
`/api/groups` admin routes (list, detail, create, delete, add and remove
member) are implemented, admin-only, `same_origin`-checked, with audit events
`account_group_created`, `account_group_deleted`, `account_group_member_added`
and `account_group_member_removed` (metadata `audit_version`, `account_id`,
`event`, `group_id`, plus `user_id` for member events). A group needs an
existing account; a member must exist and belong to the group's account.
Adding a present member and removing an absent one are no-ops without an
audit event. A backend without `GroupStore` answers 503. There is no UI page.

Status update, slice 2a (T36): **groups are implemented at the storage and
authorization layer**: `acl_groups`/`acl_group_members` (sqlite, created by
`_SCHEMA` with `CREATE TABLE IF NOT EXISTS`, `SCHEMA_VERSION` still 5; memory
structures), `group:<id>` grantees, group-expanded `get_effective_permissions`,
`check_access` and `check_access_many` on the memory and sqlite backends,
`broadcast_write_allowed` as an ACL-only scan with group expansion, the
cross-account grant check in `operations/acl.py` (`set_acl`, `add_acl_entry`)
and group-membership removal in `deprovision`. **Not implemented:** admin
routes and contracts for creating groups and members (groups can be managed
through `Bus` only), quota enforcement, the admin UI page. Differences from
section 3 as built:

- The group methods are a separate optional port, `GroupStore`
  (`backend_ports.py`), not added to `ChannelStore`: `ChannelStore` is
  `runtime_checkable`, so new methods would make every existing implementer
  fail `isinstance`. `Bus` raises `NotImplementedError` for group calls on a
  backend without it. `check_access` expansion lives inside the two backends
  that implement both ports.
- `access_allowed` stays single-permission. A user with several stored
  permissions (own plus group entries) is allowed when **any** one allows.
- `get_effective_permissions` is `Bus`/`GroupStore` API; a `ChannelStore`
  without groups returns only the user's own entry.
- `deprovision` reports `group_memberships_removed` (report and audit payload;
  the admin wire result is unchanged) and leaves the groups and their ACL
  entries in place.

Status: **slice 2b implemented** (T37): quota enforcement and the admin quota
API are live: `max_tokens`, `max_owned_channels` and
`max_publish_per_minute`, `QuotaExceeded` mapped to `403 quota_exceeded`,
rate limiting mapped to `429` with `Retry-After`, debounced
`account_quota_denied` auditing, `account_set_quota` plus quota fields in the
account read routes, and regenerated `contracts.js`. **Not implemented:**
admin UI page and account merge (open question 2). As-built deviations are
recorded in sections 4, 5 and 8.

Status: **slice 1 implemented** (T31): the `accounts` table and seed,
`validate_detailed` with disabled rejection, `operations/accounts.py`
(get/list/disable/enable with audit), the `/api/accounts` admin routes and the
HTTP `403 account_disabled` answer. The debounced `account_login_denied`
event is implemented (T41) on the same coalescer as quota denials. **Not
implemented yet:** the admin UI page and account merge (open question 2).
Differences from this proposal, as built:

- **Mixed-fleet caveat (migration step 5).** The design says not to ship
  `account_disable` until every instance enforces it. Slice 1 ships the
  operation together with the enforcement in the same binary, but an
  instance still running a pre-slice-1 binary against the same token
  database ignores the `accounts` table: a disabled account keeps
  authenticating there, and a rollback re-enables it. Do not rely on
  `disabled` until every instance runs slice 1 or later; use `deprovision`
  (token revoke) for an emergency block on a mixed fleet.
- Concurrent disable/enable calls are resolved in SQL (`UPDATE ... WHERE
  state != ?`): exactly one caller reports `changed` and writes the audit
  event; the others return unchanged with the first reason kept.
- Missing token store: the routes answer 503 before the operation runs; the
  operations layer still raises `not_found` for it. Aligning that with an
  `unavailable` kind waits for the deprovision hardening PR (#495), which
  adds the kind to both closed error tables.

- A failed audit write does not raise: the change stays applied and the
  response carries `audit_error` (`audit_event_id` is then absent). The
  account row's `state_changed_at/by` is the durable fallback record.
- Disabled over HTTP answers `403` with `{"error": "account_disabled"}`
  (open question 1 resolved for the HTTP adapter; the auth matrix already
  answers 403 for other authenticated denials). IRC is covered separately (open
  question 4, T55).
- Account routes require an admin principal and `same_origin`; they do not
  require the `x-mansio-admin-action` header that deprovision uses.
- `validate_detailed` is the only place the state is read; the wrappers map
  `disabled` to `False`.

Original proposal below. Task T16, follows
`design/ACCOUNT_OWNERSHIP.md` §5–§6. Implementation is a separate phase-3
implementation task (not T14b).

**Verification legend.** Statements about current code cite files read on
`master` at 11b851a (after #486). Anything marked **[unverified]** is an
assumption or a thing I did not open. No command was run against a live server.

## 0. Starting point (verified)

- `tokens(id, token_hash, token_prefix, user_id, account_id, label, created_at,
  last_used_at)`; `account_id` is nullable and readers use
  `COALESCE(account_id, user_id)` (`token_store.py`). There is **no
  `accounts` table** and no `PRAGMA user_version` use in `TokenStore`; schema
  changes are idempotent `CREATE ... IF NOT EXISTS` / guarded `ALTER`.
- `TokenStore.validate_identity` loads `id, token_hash, user_id, account_id`
  for **every** token row and compares hashes in constant time; `validate()`
  wraps it. The HTTP adapter authenticates each request through
  `validate_identity` (`adapters/http.py:199`) and builds the `Principal`
  from the result. **The IRC adapter never calls `TokenStore`**: it maps a
  nick to a user through a static map and builds `Principal.user(mapped_user)`
  (`adapters/irc.py:165-178`). Whether an MCP path authenticates separately
  was not opened.
- `access_allowed(owner, visibility, permission, user_id, required)` takes
  **one** resolved `permission`. `SqliteBackend.check_access` fetches at most
  one `channel_acl` row, keyed `(channel, user_id)` (PK), and passes it in
  (`backends/sqlite.py:1184`). `channel_acl.user_id` holds a user id, which
  matches `USER_ID_PATTERN = ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]\Z`: it can never
  contain `:`.
- `authz.broadcast_write_allowed` reads `bus.get_acl` and matches
  `entry.user_id == user_id` itself (`authz.py:209`), bypassing `check_access`.
  This is **deliberate and must stay**: `broadcast:*` channels are created
  `visibility="public"` (`bus.py:514`), and `access_allowed` grants `publish`
  on a public channel to every user, so `check_access(..., "publish")` would
  let anyone publish to a broadcast channel.
- Only the **memory and sqlite** backends implement `ChannelStore` (ACLs).
  `maildir` and `nats` do not, and `Bus.check_access` returns `True` for a
  backend that is not a `ChannelStore` (`bus.py:617-625`).
- `SQLiteBackend` startup runs `check_schema`, which raises
  `SchemaVersionError` when the stored `_meta.schema_version` is greater than
  `SCHEMA_VERSION` (currently 5, `backends/sqlite.py:60,222`), and then runs
  `executescript(_SCHEMA)` on **every** start (`:399`), so
  `CREATE TABLE IF NOT EXISTS` statements added to `_SCHEMA` also reach
  existing databases.
- Channel creation points (`bus.py`, `operations/channels.py`):
  `operations/channels.py:create_channel` (plain user channels, owner = the
  scoped caller), `Bus._ensure_sugar_channel` (auto-creates `dm:` owner =
  sender, `notebook:`/`memory:` owner = the user, `broadcast:` owner =
  sender, `_system:` owner = `_system`, on first publish) and
  `Bus.ensure_channel` (used by `broadcast_write_allowed`). Plain channels are
  not auto-created.
- Admin routes create tokens by calling `TokenStore.create_token` directly
  (`admin/routes/tokens.py:40-42`, `admin/routes/users.py:68,136`), outside
  `operations/`. Operation errors map through two closed tables:
  `_OPERATION_STATUS`/`_OPERATION_LABEL` in `adapters/routes/_common.py:18`
  (`bad_request, unauthorized, forbidden, not_found, conflict`) and the admin
  app's `operation_error` helper **[not opened]**.
- Audit today: `deprovision` appends one message to `_system:audit`
  (sender `_system`, `msg_type=account_deprovision`, JSON payload with sorted
  keys, `metadata={user_id, account_id}`) and re-run detection scans that
  channel (`operations/admin.py:356-396`, `limit=100_000`). Scoped users
  cannot read `_system:audit` (`_system_read_allowed` allows only their own
  cursor and notification channels, `authz.py:247`).
- Archived channels are owned by the sentinel `_system:archive`
  (`operations/admin.py:351`). This resolves open question 1 of the earlier
  design: a sentinel owner, not a nullable owner.
- No quota or per-account rate limit exists anywhere I looked
  (`settings.py` has only presence and audit-list limits; `publish.py` has
  `max_query_limit`) **[a repository-wide search for other limits was not
  exhaustive]**.

## 1. `accounts` table and migration

```sql
CREATE TABLE IF NOT EXISTS accounts (
    account_id      TEXT PRIMARY KEY,           -- same grammar as user ids
    display_name    TEXT NOT NULL DEFAULT '',
    state           TEXT NOT NULL DEFAULT 'active'
                    CHECK (state IN ('active', 'disabled')),
    state_reason    TEXT NOT NULL DEFAULT '',
    state_changed_at TEXT,
    state_changed_by TEXT,
    max_tokens             INTEGER,             -- NULL = unlimited
    max_owned_channels     INTEGER,
    max_publish_per_minute INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    updated_by      TEXT
);
```

Design rules:

1. **A missing row means `active`, unlimited.** Every reader joins
   `LEFT JOIN accounts` and treats NULL as that default. This keeps the
   phase-1 property that an old binary can create tokens for a new account id
   at any time without breaking a new reader.
2. No foreign key from `tokens` to `accounts` (the column was added by
   nullable `ALTER`, and SQLite enforces FKs only with a pragma). The link is
   by convention and by the seeding below.
3. `account_id` stays immutable on a token in phase 3 (no merge). See open
   question 2.
4. The table lives in the same SQLite file as `tokens` and is owned by
   `TokenStore`. Admin operations reach it through `ctx.token_store`, as
   `deprovision` already does.

**Migration (same discipline as phase 1):**

1. Add the `CREATE TABLE IF NOT EXISTS accounts` to `_CREATE_TABLE`; fresh and
   existing databases both get it. Idempotent.
2. Seed: `INSERT OR IGNORE INTO accounts (account_id, created_at, updated_at)
   SELECT DISTINCT COALESCE(account_id, user_id), :now, :now FROM tokens WHERE
   user_id IS NOT NULL`. Run at startup.
3. `create_token` upserts the account row in the same transaction as the
   token insert (new account ids appear without an operator step).
4. Ship readers first (join tolerates a missing row), then the writers.
   Re-run the seed after every old writer is gone; it only adds missing rows
   and never touches `state` or quotas.
5. **Do not ship `account_disable` or `set_quota` operations until every
   instance runs a binary that enforces them** (see rollback below). Until
   then the table exists but is inert.

**Rollback.** The table is additive and ignored by old code, so a binary
rollback does not break startup. It does **silently re-enable disabled
accounts and lift every quota**, because the old `validate_identity` does not
read `accounts`. That is the one non-benign rollback effect. Mitigations:
operators must not rely on `disabled` while any pre-phase-3 instance can reach
the database; for an emergency block on a mixed fleet use `deprovision`
(token revoke), which old binaries honour. Take a copy of the DB before step 1.

## 2. Disabled accounts block token validation

**Rule.** A token whose account is `disabled` is invalid everywhere a token is
validated. The check lives **inside** `TokenStore`, not in each adapter, so no
caller can forget it.

**Shape.**

```python
@dataclass(frozen=True, slots=True)
class TokenValidation:
    kind: Literal["user", "supertoken", "invalid", "disabled"]
    token_id: str | None
    user_id: str | None
    account_id: str | None
    token_hash: str | None

def validate_detailed(self, token_str: str) -> TokenValidation: ...
```

`validate_identity` and `validate` become wrappers over `validate_detailed`
and map `disabled` to `False`. Fail-closed by construction: a legacy caller
that only understands `False` can never treat a disabled account as valid,
and the existing return types (pinned by tests **[unverified]**) do not
change. Only a caller that uses `validate_detailed` can answer `403
account_disabled` and write the `account_login_denied` audit event (test 23
depends on it); the wrappers answer `401` and audit nothing. The HTTP adapter
(`adapters/http.py:199`) is the one caller that is switched; open question 1
is its status code and open question 4 covers the other callers.

**Query.** One statement replaces the current token scan:

```sql
SELECT t.id, t.token_hash, t.user_id, COALESCE(t.account_id, t.user_id) AS account_id,
       COALESCE(a.state, 'active') AS state
FROM tokens t LEFT JOIN accounts a
  ON a.account_id = COALESCE(t.account_id, t.user_id)
```

The hash comparison stays constant-time and stays the only authentication
decision; `state` is read after a hash match. Consequences:

- `last_used_at` is **not** updated for a disabled token. Today
  `validate_identity` writes `last_used_at` right after a hash match
  (supertokens included), before anything else is known; the update moves
  **after** the state check, so a disabled or invalid token leaves no trace
  and supertokens keep updating it.
- A supertoken row has no account, so it is **never** subject to `disabled`
  or to quotas. An account cannot lock out the operator.
- **IRC (T55, resolved).** The IRC adapter has no token (it maps a nick to a
  user), so it resolves the mapped user's account from the token store on
  every message (`operations/accounts.py:user_principal`): a disabled account
  drops the message and writes one `account_login_denied` event per account
  and nick per minute (`detail.via == "irc"`); a quota counts under the user's
  real account; a user with tokens in several accounts is refused because no
  token says which one. A user with no tokens (never had any, or revoked) is
  looked up under the account whose id equals the user id, so a disabled
  own-id account stays blocked after revocation. **Limit, accepted as
  policy:** a user whose tokens were in a different shared account (`acme`)
  and were then revoked is no longer linked to it, so it publishes under its
  own id's account, and `acme`'s disabled state and quota do not reach it
  until the nick is unmapped. Deprovision still does not remove the nick map
  entry.
- Disabling takes effect on the **next request** (validation is per request).
  An already-open SSE stream is also revalidated (T56): the HTTP adapter
  records the token id **and the matched stored hash** at authentication, and
  `routes/sse.py` rechecks the token row, its hash, and its current account
  state before every delivered event, once per replay batch, and on every
  keepalive tick. A hash mismatch catches rotation, which keeps the row id but
  replaces the token value; the generator then closes, and the client's
  reconnect is refused with the normal `403 account_disabled` or `401`.
  Deprovision removes the token row, so the same gate closes that stream.
  The check is a primary-key SQLite lookup (`TokenStore.validate_token_id`)
  that compares the captured hash in the same query, not a full token scan:
  measured on this host (Python 3.10.20, Linux 7.3.6) at 8-11 µs mean per
  check for databases with 1, 100 or 1000 tokens; the cost is independent of
  token count. It does not update `last_used_at`, and presence is touched
  only after the check passes. An idle stream therefore closes within one
  keepalive interval (15 s). A token-store error other than an
  `OperationError` is logged and closes the stream (fail-closed) rather than
  continuing on stale authorization. The client's
  `AgentDelivery.wait` is not a server-held long poll: it reissues
  `GET /v1/query` once per second, so each tick is authenticated again and a
  disable or deprovision is observed on the next tick.
- Presence rows of the account expire by the existing timeout; disable does
  not delete them (reversible). Deprovision remains the destructive path.
- Re-enable restores access with no other change: tokens, channels, ACL and
  groups are untouched by disable.

## 3. Groups and `ACLGroup`

**Where groups live.** ACL lookups happen in the `ChannelStore` backends, and
only `memory` and `sqlite` implement that port. Group expansion must be part
of the same read as the ACL row, so **groups live in the `ChannelStore` port
next to the ACL**, not in `TokenStore`. Accounts and quotas stay in
`TokenStore`.

**Two stores, no join.** `accounts` is created by `TokenStore` (token DB);
`acl_groups`/`acl_group_members` are created by `SQLiteBackend` (backend DB).
`TokenStore` documents that it uses the same file as the message bus, but the
design must not depend on that: a group stores its `account_id` as a plain
string and **no query joins the two**. Anything that needs both (the
cross-account grant check, deprovision's group removal) runs in the
operations layer, which holds `ctx.token_store` and `ctx.bus`. If the two
databases are separate files, consistency across them is best effort, like
channel ownership already is.

**Schema versioning (rollback-safe).** The group tables are added to
`SQLiteBackend._SCHEMA` as `CREATE TABLE IF NOT EXISTS`, which runs on every
start and so also reaches existing v5 databases. **`SCHEMA_VERSION` is not
bumped and no `_MIGRATIONS` entry is added.** Bumping it would make an old
binary refuse the database with `SchemaVersionError` after a rollback; with no
bump an old binary starts and ignores the extra tables. Phase 3 therefore
introduces **no version-gated change** in the backend. The cost: a future
real migration cannot assume the group tables' presence is tied to a version
number. The memory backend keeps groups in memory, like its ACLs.

```sql
CREATE TABLE IF NOT EXISTS acl_groups (
    group_id   TEXT PRIMARY KEY,                 -- user-id grammar
    account_id TEXT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS acl_group_members (
    group_id TEXT NOT NULL REFERENCES acl_groups(group_id) ON DELETE CASCADE,
    user_id  TEXT NOT NULL,
    added_at TEXT NOT NULL,
    added_by TEXT,
    PRIMARY KEY (group_id, user_id)
);
```

**Grantee encoding.** An ACL entry's grantee string is `<user_id>` (as today)
or `group:<group_id>`. `:` is outside the user-id grammar, so the two
namespaces cannot collide and no existing row changes meaning; no new column.
`ACLEntry.user_id` keeps its name (a rename would touch every caller for no
gain) and the docstring says it may hold a `group:` grantee.

**Expansion rule.** The effective grants for `(channel, user)` are the entries
whose grantee is the user or any `group:g` with `user` in `g`. The ACL lookup
returns **all** matching permissions and `check_access` evaluates
`any(access_allowed(owner, visibility, p, user, required) for p in perms)`.
Taking the union, not a "strongest preset", avoids ranking single verbs
(`read` vs `publish`) and leaves `access_allowed`/`permission_allows`
signatures unchanged. For sqlite:

```sql
SELECT permission FROM channel_acl
WHERE channel = ? AND (user_id = ?
   OR user_id IN (SELECT 'group:' || group_id FROM acl_group_members WHERE user_id = ?))
```

**Every ACL read path** named in `ACCOUNT_OWNERSHIP.md` §4 changes together:
`get_acl` (raw entries, includes `group:` grantees), `check_access`,
`check_access_many`, the `Bus` wrappers (`Bus.check_access`,
`check_access_many`, `get_acl` in `bus.py`), `operations/acl.py:get_acl`, and
`authz.broadcast_write_allowed`. A new
`Bus.get_effective_permissions(channel, user_id)` (list of permission
strings, group-expanded) backs the agreement test below. Only the **memory
and sqlite** backends implement it; `maildir`/`nats` have no ACLs
(`Bus.check_access` returns `True` there), so groups add nothing for them.

**Broadcast keeps an ACL-only scan.** `broadcast_write_allowed` must **not**
call `check_access(channel, user_id, "publish")`: broadcast channels are
`public`, and `access_allowed` grants `publish` on a public channel to every
user, so that would let anyone write. It keeps its structure: the owner may
publish; otherwise the user may publish only if a **group-expanded ACL entry**
grants `publish`, evaluated with `permission_allows` on the entries returned
by `get_effective_permissions` and **never** through `access_allowed`'s
public-visibility shortcut. Test 13 covers a non-member being denied.

**Account boundary.** Cross-account sharing is out of scope, so a group grant
is accepted only when the channel owner's account equals the group's account.
The check is at **grant time**, in `operations/acl.py` `set_acl` and
`add_acl_entry` (they already hold `ctx.token_store` and
`ctx.bus.get_channel_meta`; the backend `set_acl` must not do it because it
has neither the token store nor account knowledge). It is not re-evaluated at lookup;
after an ownership transfer to another account the grant keeps working until
an operator edits it. That is a stated limit, not an oversight.

**Lifecycle.** Deleting a group deletes the `acl_group_members` rows (FK
cascade) and the `group:<id>` ACL entries (explicit statement; `channel_acl`
has an FK only to `channels`). Removing a member takes effect on the next
lookup; any cache of ACL answers must be invalidated at membership change
**[unverified: I did not look for an ACL cache]**. `deprovision` also removes
the user from every group (new step 3b), and an empty group is kept.

## 4. Quota enforcement

Three quotas, all NULL = unlimited, all enforced **below the adapters** (in
`operations/*` or `TokenStore`) so HTTP and any other adapter that routes
through them get the same answer **[unverified: whether MCP and IRC go through
`operations/`; IRC imports it, MCP was not opened]**.

| Quota | Counted as | Enforced in | Race |
| --- | --- | --- | --- |
| `max_tokens` | rows with that effective account | `TokenStore.create_token` and `rotate_token` is exempt (replaces, not adds) | `BEGIN IMMEDIATE`: count then insert in one transaction, so no overshoot on one DB |
| `max_owned_channels` | **plain channels**: channels owned by a current member of the account whose name does not start with `dm:`, `notebook:`, `memory:`, `broadcast:` or `_system:` | `operations/channels.py:create_channel`, the only creation point for plain channels | best effort: the count spans two stores, concurrent creates can overshoot by the concurrency |
| `max_publish_per_minute` | publishes by account members, fixed 60 s window | `operations/messages.py` publish | shared: one conditional `INSERT ... ON CONFLICT DO UPDATE ... WHERE count < limit` on the token DB table `quota_windows` (`account_id, quota, window, count`), so processes sharing the DB cannot exceed the limit. Falls back to a per-process counter on a database error or a token store without the full capability (reserve, release and prune together); then N processes allow N times the limit |

**Domain of `max_owned_channels`, stated, not silent.** The quota covers
**plain user-named channels**, which are created only through
`operations/channels.py:create_channel` (they are not auto-created). The
auto-created namespaces are **exempt and not counted** (the count query
filters them out by prefix, otherwise a `dm:` channel, whose owner is its first
sender, would count against the sender):

- `dm:`, `notebook:`, `memory:` are created by `Bus._ensure_sugar_channel` on
  the first publish and cannot be refused without breaking the messaging
  contract (a DM or a user's own notebook failing to exist). `notebook:` and
  `memory:` are one per user; `dm:` is one per counterparty and unbounded by
  this quota.
- `broadcast:` is created on first publish with the publisher as owner.
- `_system:` is owned by `_system`, never by an account.

All of these are created **only as a side effect of a publish**, so their
creation rate is bounded by `max_publish_per_minute` and not by this quota.
That is the reason for the exemption, and its gap is explicit: a user can still
create many `dm:` or `broadcast:` channels within the publish rate. Counting
them would instead need enforcement inside `Bus.ensure_channel` and
`_ensure_sugar_channel`, which sit below the operations layer and have no
principal or account (open question 9).

Rules:

- **Exempt:** supertoken/admin/service principals (no account), `_system:*`
  writes (presence, cursors, heartbeats must not consume quota), and
  queue/ack traffic that is not a publish. DMs **count** (they are a publish).
- **Denial and error mapping.** `TokenStore.create_token` is below the
  operations layer and cannot raise an `OperationError`, so it raises
  `QuotaExceeded(account_id, quota, limit, current)` (its own exception, not
  an `OperationError`). Two closed tables must change: `OperationError` gains
  kinds `quota_exceeded` (HTTP `403`) and `rate_limited` (HTTP `429`, with
  `Retry-After`), added to `_OPERATION_STATUS`/`_OPERATION_LABEL`
  (`adapters/routes/_common.py:18`) and to the admin app's equivalent
  **[not opened]**. Operations that hit a quota translate it to those kinds.
  The admin token-create routes call `TokenStore.create_token` directly
  (`admin/routes/tokens.py:40-42`, `admin/routes/users.py:68,136`) and today
  catch only `ContractError`; each must catch `QuotaExceeded` and answer `403
  quota_exceeded`, or an admin creating the N+1th token gets a 500. A test
  covers each of those three call sites. The `_error_body` shape follows
  existing adapter conventions.
- A quota change applies to later operations only. Lowering a limit below the
  current usage denies new creates and never deletes anything.
- The publish counter now lives in the database (`quota_windows`), so it
  survives restarts and is shared by processes on one token DB; only the
  fallback counter resets on restart. It is still abuse containment, not
  billing: fixed windows allow up to twice the limit across a minute boundary.

**As built (review follow-up).** The publish window is keyed by the token-store
object and account, not by `id()`, so a reused id cannot inherit stale state.
Dead stores are collected through a weak key; stale minutes are cleaned
periodically (and the map is size-capped), not on every publish. A failed publish
releases its reserved slot for any exception, not just `ValueError`. IRC
publishes through a nick map with no token; it resolves the account per
message (`user_principal`), so quotas and the disabled state apply there
(open question 4, T55).

## 5. Audit

All account events go to the existing `_system:audit` channel (it exists, is
admin-only and already holds deprovision events). The record plane is not in
this repository, so this is also the answer to open question 3 of the earlier
design: **`_system:audit` until the record plane exists**.

**Event shape.** One envelope for every new event type:

```json
{
  "event": "account_disabled",
  "account_id": "acme",
  "actor": "admin-user-or-null",
  "at": "2026-12-05T13:50:00+00:00",
  "detail": {"reason": "billing hold", "previous": "active"}
}
```

- Message: sender `_system`, `msg_type` equal to `event`, payload =
  `json.dumps(envelope, sort_keys=True)` (matches deprovision),
  `metadata = {"audit_version": 1, "account_id": ..., "event": ...}` plus
  `user_id` / `token_id` / `group_id` when the event has one.
- **Do not set `metadata.schema_version`.** `schema_version = 1` opts the
  message into v1 tag validation (`mansio_core/contracts/parsers.py`, read
  only to line ~141); an audit event is not a tagged task message, so it
  uses its own `audit_version` key and stays on the legacy free-form path.
- Event types: `account_disabled`, `account_enabled`, `account_quota_set`
  (`detail`: before/after values), `account_quota_denied` (`detail`: quota,
  limit, current, operation), `account_login_denied` (a disabled account's
  token was presented; `detail`: `token_id`), `account_group_created`,
  `account_group_deleted`, `account_group_member_added`,
  `account_group_member_removed`. `account_deprovision` is **migrated
  to the envelope**: its existing payload keys stay top-level and it gains
  `event` and `at`; its metadata gains `audit_version: 1` and `event`. Until
  that lands, a reader tells the two shapes apart by the absence of
  `audit_version` (today's deprovision payload and metadata carry none,
  `operations/admin.py:359-376`). `_was_deprovisioned` keeps reading
  `metadata.user_id`, which both shapes carry.
- **Denial events are rate-limited:** at most one `account_quota_denied` per
  `(account, quota)` per minute and one `account_login_denied` per
  `(account, token_id)` per minute, each carrying a `suppressed` count of
  the events folded into it. Without this a blocked client in a retry loop
  floods the audit channel and the re-run scan cost grows.
- **As built:** denial events are debounced for `AUDIT_FLUSH_DELAY` seconds
  after the *last* denial in a burst: each denial re-arms one shared
  deadline, and one lazy daemon worker publishes due bursts outside the
  state lock. No timer or thread is created per denial. A state records both
  `count` and `reported`, so a denial arriving during an in-flight publish
  is carried into the next minute instead of being lost; a failed publish
  restores `reported` and retries. Pending state keys the bus weakly and
  stores only the actor, event metadata and bus reference, not an
  `OperationContext` or `Principal`; published entries expire after
  `DENIAL_AUDIT_TTL` or when the map passes
  `MAX_PENDING_DENIAL_AUDITS`. `account_login_denied` uses the same
  coalescer keyed by `(account, token_id)`, with `actor=null`, `token_id` in
  both `detail` and metadata, and no `schema_version`.
- **Ordering.** State change first, audit second (the existing deprovision
  order). If the audit publish fails, the operation returns an error that
  names the change as applied, and `accounts.updated_at/updated_by/state_*`
  already hold the durable fallback record. The reverse order would audit
  changes that did not happen.
- **Never edited or deleted** by any account operation. `_system:audit` is not
  compacted by `system_policy` (only `_system:cursors:*` is) **[verified for
  cursors; other channels not enumerated]**.
- `_was_deprovisioned` scans the channel with `limit=100_000` and every new
  event type makes that scan longer. Phase 3 should replace it with a
  `deprovisioned_at` marker on the `accounts`/user record **or** query by
  `msg_type` and `metadata.user_id`; state the choice in the implementation PR.

## 6. Admin operations (names only)

`require_admin` on all, in `operations/admin.py`: `account_get`,
`account_list`, `account_disable(account_id, reason)`, `account_enable`,
`account_set_quota(account_id, **limits)`, `group_create`, `group_delete`,
`group_add_member`, `group_remove_member`, `group_list`. A dry-run flag on
disable lists the tokens and presence rows it would block, matching
`deprovision`. Route names are not designed here **[unverified]**.

## 7. Acceptance tests (phase 3)

Each test names what it protects; the implementation PR must show each one
failing against a plausible wrong implementation.

**Accounts and migration**
1. Seed is idempotent; a second run inserts nothing and changes no `state`
   or quota.
2. Every non-supertoken account in `tokens` has a row after seeding;
   supertoken rows produce none.
3. A token created by an old-style insert (no account row) validates as
   `active`, unlimited, and is picked up by the re-seed.
4. Old binary against the migrated database starts and serves tokens
   (rollback); a test documents that a disabled account is then accepted, so
   the caveat is pinned and not silent.

**Disabled state**
5. `validate_detailed`, `validate_identity` and `validate` all reject a token
   of a disabled account; `validate` returns `False`.
6. `last_used_at` of a disabled token is unchanged after a rejected attempt.
7. Another account and every supertoken still validate while one account is
   disabled.
8. Re-enable restores validation with the same token; no token, channel, ACL
   or group changed in between (row dump before/after compares equal).
9. HTTP: a request with a disabled account's token gets the chosen status and
   no `Principal` reaches an operation.
10. `last_used_at`/`note_activity` is not refreshed by a rejected request
    (presence is not kept alive by a blocked account).

**Groups**
11. A group grant gives the same `access_allowed` result as the equivalent
    per-user entries, for each preset and each single verb (table-driven).
12. Union rule: a user with `read` directly and `publish` via a group may do
    both; a user in two groups gets both.
13. **Group-granted broadcast:** a user holding `publish` only through a
    group can publish to `broadcast:*` via `broadcast_write_allowed`; a
    non-member cannot; removing the member revokes on the next call.
14. `get_acl`, `check_access`, `check_access_many`, the `Bus` wrappers and
    `broadcast_write_allowed` agree for the same `(channel, user)` over a
    fixture of mixed user and group entries (one parametrized agreement test,
    run on the **memory and sqlite** backends, the only ones with ACLs).
    A separate case pins that, on a public `broadcast:*` channel, a user with
    no entry and no group is denied by `broadcast_write_allowed` even though
    `access_allowed` would grant public publish.
14a. Schema: opening a database stamped with the current `SCHEMA_VERSION` (5)
    creates the group tables, leaves `_meta.schema_version` at 5, and a
    binary built without the group tables then opens that database without
    `SchemaVersionError`.
15. A `group:<id>` grantee cannot collide with a user id (grammar test);
    granting a group of another account is refused by `set_acl` **and**
    `add_acl_entry` in `operations/acl.py` (not by the backend).
16. Deleting a group removes its ACL entries; deprovision removes the user
    from all groups.
17. Guard: `inspect.signature` of `access_allowed` and `permission_allows`
    equals the recorded one.

**Quota**
18. `max_tokens`: N+1th `create_token` raises `QuotaExceeded`; concurrent
    creates from threads never exceed N (transaction test); `rotate_token`
    is allowed at the limit.
19. `max_owned_channels` denial leaves no channel created. The count includes
    plain channels only: creating `dm:`, `notebook:`, `memory:` and
    `broadcast:` channels does not change it and is never denied by it
    (pins the stated exemption).
19a. `QuotaExceeded` from `create_token` maps to `403 quota_exceeded` at the
    operations path and at each of the three admin token-create call sites
    (no 500).
20. `max_publish_per_minute`: the N+1th publish inside the window is denied
    with `429`; supertoken and `_system:*` writes are never counted.
21. NULL quota means unlimited; lowering a limit below usage deletes nothing.

**Audit**
22. Each admin operation writes exactly one event with the envelope above;
    payload parses and `metadata.audit_version == 1`; **no** `schema_version`
    key (parser test: the event is accepted by the publish path).
23. A quota denial and a disabled-token attempt (through `validate_detailed`,
    the HTTP path) each produce an audit event. A burst of 100 identical
    quota or login denials produces one event with `suppressed == 99` (not
    100 events), including a spread burst through the timer path. Login
    windows are per `(account, token_id)`, invalid tokens are not audited,
    and the event payload is accepted by publish validation.
24. If the audit publish raises, the operation reports the change as applied
    and `accounts.updated_by` holds the actor.
25. Scoped users cannot read `_system:audit`.
26. A rejected disabled token leaves `last_used_at` unchanged while a valid
    supertoken still updates it (the update moved after the state check).
27. IRC: a mapped nick of a disabled account is dropped and audited, its
    account quota applies under the real account, and a multi-account user is
    refused (`TestAccountEnforcement` in `tests/test_irc_adapter.py`, run with
    the `irc` extra installed).

## 8. Open questions (as built)

1. **Disabled status code.** `401` (indistinguishable from invalid) or `403
   account_disabled`? A disabled holder already has a valid token, so `403`
   leaks nothing new to them and is clearer to debug; `401` is simpler and
   keeps the `WWW-Authenticate` retry loop. Recommend `403` plus an audit
   event; needs your call.
2. **Account merge.** Keep `account_id` immutable on a token (this design) or
   add a merge operation? Merge touches ownership of channels and groups.
3. **Open streams — resolved (T56/T65).** SSE is revalidated per event and
   per keepalive, then closed; the captured token hash makes rotation close
   the stream too, and deprovision is covered by the same token-id check.
   There is no server-held long-poll endpoint: `AgentDelivery.wait` polls
   `/v1/query` once per second, so its next request gets the normal `403`.
   Per-check cost and implementation details are in §2.
4. **IRC and disabled accounts. Resolved (T55).** Before: a nick has no token,
   so the adapter built `Principal.user(mapped_user)` whose account defaulted
   to the user id; the disabled state was never checked, and a quota only
   applied when the account id equalled the user id. Now the account is
   resolved from the token store per message, with the rules above. A user with
   tokens in several accounts cannot be resolved and is refused (stricter than
   HTTP, where the token picks the account). A user with no tokens is looked up
   under the account named like the user, so a disabled own-id account stays
   blocked after its tokens are revoked; a user whose tokens were in a
   different shared account and were revoked is not linked to it any more and
   publishes under its own id (accepted policy, not fail-closed; pinned by
   `test_revoked_user_of_a_shared_account_publishes_under_its_own_id`).
   Whether any MCP path authenticates outside `adapters/http.py` was not
   opened.
5. **Retired.** (Groups on `maildir`/`nats`: neither backend has ACLs, so
   there is nothing to implement.)
6. **Rate quota across processes.** **As built: shared counter.** The
   publish window lives in `quota_windows` in the token store's database and
   is taken with one atomic conditional upsert, so every process using that
   database enforces one limit; a failed publish releases its slot; old
   windows of that quota are pruned about once a minute (best effort, indexed
   by `(quota, window)`). If the database errors, or the token store lacks
   the full reserve/release/prune capability, publish falls back to the
   per-process counter (effective ceiling N times the limit) and logs a
   rate-limited warning instead of failing the publish. Processes on different token databases do not share a
   limit; denial audits remain per process.
7. **Audit retention.** **As built:** denial counters for a `(bus, event,
   account, discriminator)` expire after `DENIAL_AUDIT_TTL` and the map is
   capped at `MAX_PENDING_DENIAL_AUDITS`. This bounds in-memory pending
   state; the `_system:audit` channel still has no retention rule or archive
   export.
8. **Account closure.** Should deprovisioning the last member close the
   account (new state) or leave it `active` and empty?
9. **Auto-created channels and `max_owned_channels`.** Accept the exemption
   (bounded only by the publish rate) or enforce inside
   `Bus.ensure_channel`/`_ensure_sugar_channel`, which needs an account lookup
   below the operations layer.

## Not verified

Any MCP authentication path; the admin app's `operation_error` table;
whether the token DB and the backend DB can be separate files; any ACL cache;
the error-body shape for quota denials; whether other limits exist outside
the files named above; existing tests pinning `validate()`'s return type.
