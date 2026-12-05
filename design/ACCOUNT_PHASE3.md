# Account Layer, Phase 3 Design

Status: proposal (docs-only; no code). Task T16, follows
`design/ACCOUNT_OWNERSHIP.md` §5–§6. Implementation is a later task (T14b).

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
  from the result. Only `adapters/http.py` calls it **[the IRC adapter and any
  other auth path were not opened]**.
- `access_allowed(owner, visibility, permission, user_id, required)` takes
  **one** resolved `permission`. `SqliteBackend.check_access` fetches at most
  one `channel_acl` row, keyed `(channel, user_id)` (PK), and passes it in
  (`backends/sqlite.py:1184`). `channel_acl.user_id` holds a user id, which
  matches `USER_ID_PATTERN = ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]\Z`: it can never
  contain `:`.
- `authz.broadcast_write_allowed` reads `bus.get_acl` and matches
  `entry.user_id == user_id` itself (`authz.py:209`), bypassing `check_access`.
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

def validate_detailed(self, token_str: str) -> TokenValidation: ...
```

`validate_identity` and `validate` become wrappers over `validate_detailed`
and map `disabled` to `False`. Fail-closed by construction: a legacy caller
that only understands `False` can never treat a disabled account as valid,
and the existing return types (pinned by tests **[unverified]**) do not
change. A new adapter path may call `validate_detailed` to answer `403
account_disabled` and to audit; the default and the wrappers answer `401`.
Open question 4 asks which the HTTP adapter should use.

**Query.** One statement replaces the current token scan:

```sql
SELECT t.id, t.token_hash, t.user_id, COALESCE(t.account_id, t.user_id) AS account_id,
       COALESCE(a.state, 'active') AS state
FROM tokens t LEFT JOIN accounts a
  ON a.account_id = COALESCE(t.account_id, t.user_id)
```

The hash comparison stays constant-time and stays the only authentication
decision; `state` is read after a hash match. Consequences:

- `last_used_at` is **not** updated for a disabled token (no activity trace
  from a blocked account).
- A supertoken row has no account, so it is **never** subject to `disabled`
  or to quotas. An account cannot lock out the operator.
- Disabling takes effect on the **next request** (validation is per request).
  What it does **not** do is end an already-open SSE stream or long poll that
  was authenticated earlier **[unverified: I did not read
  `adapters/routes/sse.py` for re-validation]**. If streams are not
  re-validated, disable is a "new requests refused" guarantee, not an instant
  kill. Open question 3.
- Presence rows of the account expire by the existing timeout; disable does
  not delete them (reversible). Deprovision remains the destructive path.
- Re-enable restores access with no other change: tokens, channels, ACL and
  groups are untouched by disable.

## 3. Groups and `ACLGroup`

**Where groups live.** ACL lookups happen in the `ChannelStore` backends
(`memory`, `sqlite`, `maildir`, `nats` exist under `backends/`; the memory
backend has no token store). Group expansion must be part of the same read as
the ACL row, so **groups live in the `ChannelStore` port next to the ACL**,
not in `TokenStore`. Accounts and quotas stay in `TokenStore`.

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

**Every read path** named in `ACCOUNT_OWNERSHIP.md` §4 changes together:
`get_acl` (raw entries, includes `group:` grantees), `check_access`,
`check_access_many`, the `Bus` wrappers, `operations/acl.py:get_acl`, and
`authz.broadcast_write_allowed`, which switches to
`check_access(channel, user_id, "publish")` after the ownership shortcut. A
new `Bus.get_effective_permissions(channel, user_id)` (list of permission
strings) backs the agreement test below. Implementations must be added to
**all four backends**; `maildir` and `nats` need a decision on whether they
support groups or raise `NotImplementedError` like other `ChannelStore`
gaps **[unverified: their ACL support was not read]** (open question 5).

**Account boundary.** Cross-account sharing is out of scope, so a group grant
is accepted only when the channel owner's account equals the group's account.
The check is at **grant time** (`set_acl`). It is not re-evaluated at lookup;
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
| `max_owned_channels` | channels whose `owner` is a current member of the account | channel create in `operations/channels.py` | best effort: the count spans two stores, concurrent creates can overshoot by the concurrency |
| `max_publish_per_minute` | publishes by account members, fixed 60 s window | `operations/messages.py` publish | **per process**: with N server processes the effective ceiling is N times the limit (stated limit) |

Rules:

- **Exempt:** supertoken/admin/service principals (no account), `_system:*`
  writes (presence, cursors, heartbeats must not consume quota), and
  queue/ack traffic that is not a publish. DMs **count** (they are a publish).
- **Denial** raises `QuotaExceeded(account_id, quota, limit, current)`. Count
  quotas answer HTTP `403` with error code `quota_exceeded`; the rate quota
  answers `429` with `Retry-After`. The exact `_error_body` shape follows
  existing adapter conventions **[unverified]**.
- A quota change applies to later operations only. Lowering a limit below the
  current usage denies new creates and never deletes anything.
- A per-process counter resets on restart. Accepted: this is abuse
  containment, not billing. If billing ever needs exactness the counter must
  move to the database; out of scope.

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
  `account_group_member_removed`. `account_deprovision` is unchanged.
- **Denial events are rate-limited:** at most one `account_quota_denied` per
  `(account, quota)` per minute and one `account_login_denied` per
  `(account, token_id)` per minute, each carrying a `suppressed` count of
  the events folded into it. Without this a blocked client in a retry loop
  floods the audit channel and the re-run scan cost grows.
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
    run on every backend that supports groups).
15. A `group:<id>` grantee cannot collide with a user id (grammar test);
    granting a group of another account is refused.
16. Deleting a group removes its ACL entries; deprovision removes the user
    from all groups.
17. Guard: `inspect.signature` of `access_allowed` and `permission_allows`
    equals the recorded one.

**Quota**
18. `max_tokens`: N+1th `create_token` raises `QuotaExceeded`; concurrent
    creates from threads never exceed N (transaction test); `rotate_token`
    is allowed at the limit.
19. `max_owned_channels` denial leaves no channel created.
20. `max_publish_per_minute`: the N+1th publish inside the window is denied
    with `429`; supertoken and `_system:*` writes are never counted.
21. NULL quota means unlimited; lowering a limit below usage deletes nothing.

**Audit**
22. Each admin operation writes exactly one event with the envelope above;
    payload parses and `metadata.audit_version == 1`; **no** `schema_version`
    key (parser test: the event is accepted by the publish path).
23. A quota denial and a disabled-token attempt each produce an audit event,
    and a burst of 100 identical denials produces one event with
    `suppressed == 99` (not 100 events).
24. If the audit publish raises, the operation reports the change as applied
    and `accounts.updated_by` holds the actor.
25. Scoped users cannot read `_system:audit`.

## 8. Open questions

1. **Disabled status code.** `401` (indistinguishable from invalid) or `403
   account_disabled`? A disabled holder already has a valid token, so `403`
   leaks nothing new to them and is clearer to debug; `401` is simpler and
   keeps the `WWW-Authenticate` retry loop. Recommend `403` plus an audit
   event; needs your call.
2. **Account merge.** Keep `account_id` immutable on a token (this design) or
   add a merge operation? Merge touches ownership of channels and groups.
3. **Open streams.** Must disable terminate in-flight SSE/long-poll
   connections? Requires reading `routes/sse.py` for per-event revalidation.
4. **Which adapter calls `validate_detailed`.** HTTP only, or also IRC and any
   MCP path **[not opened]**.
5. **Groups on `maildir` and `nats`.** Implement, or raise
   `NotImplementedError` and document HTTP+sqlite+memory as the supported set?
6. **Rate quota across processes.** Accept per-process limits, or add a shared
   counter now?
7. **Audit retention.** Phase 3 adds many events to a channel nothing
   compacts; set a retention rule or an archive export before enforcement?
8. **Account closure.** Should deprovisioning the last member close the
   account (new state) or leave it `active` and empty?

## Not verified

The `adapters/routes/sse.py` revalidation behaviour; the IRC and MCP
authentication paths; the ACL support of the `maildir` and `nats` backends; any
ACL cache; the error-body shape for quota denials; whether other limits exist
outside the files named above; existing tests pinning `validate()`'s return
type.
