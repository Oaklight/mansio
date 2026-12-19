# Account Ownership Design

Status: proposal (docs-only; no code). Task `01a245ed-b954-7000-09f5-c0ead6af171e`.

**Verification legend.** Statements about current code cite files read on
`origin/master` (3fe67bf). Anything marked **[unverified]** is an assumption.
The exchange/state/record plane design is **not in this repository**; the
alignment below is based on its summary (exchange = messages/channels/queue,
state = presence/cursors/ACL, record = notebooks/memory/task and job records)
and is **[unverified]** against the source document.

## 1. Minimal account slice

### Current state

- `tokens` table (`packages/mansio/src/mansio/token_store.py`): `id`,
  `token_hash`, `token_prefix`, `user_id` (nullable; NULL = supertoken),
  `label`, `created_at`, `last_used_at`. No account concept.
- `user_id` is both identity and ownership key: `ChannelMeta.owner`,
  `ACLEntry.user_id`, `notebook:<user>`, `memory:<user>`, `dm:<a>:<b>`,
  `_system:cursors:<user>` (`mansio_core/types.py`, `authz.py`).
- `Principal` carries `kind` and `user_id` only (`principal.py`).
- `TokenStore.delete_user` removes token rows only
  (`DELETE FROM tokens WHERE user_id = ?`, `token_store.py:186`); nothing
  else is cleaned up. [verified]
- `TokenStore.validate` returns `str | None | False` (user_id, supertoken,
  invalid) and selects only `id, token_hash, user_id` (`token_store.py:293`).

### Slice

1. Add `account_id TEXT` to `tokens`. Backfill `account_id = user_id` for every
   row with a non-NULL `user_id`; supertoken rows stay NULL.
2. An account is *implicit*: no `accounts` table in the slice. `account_id`
   is a grouping label. A later phase may add a table (name, state, quota).
3. `Principal` gains an `account_id` field with this rule: `account_id` is
   `None` for every privileged kind (`SUPERTOKEN`, `ADMIN`, `SERVICE`,
   `NO_AUTH`) and a valid id for `USER`, defaulting to `user_id`. The
   existing invariant (`USER` iff `user_id` set) extends to `account_id`,
   enforced in `__post_init__` (`principal.py`). Existing
   `Principal(kind, user_id)` call sites and `authz` signatures stay valid.
4. **Carrying `account_id` through validation.** `validate()` keeps its
   return type for existing callers (its contract is pinned by tests
   **[unverified]**). Add a sibling `validate_identity()` returning
   `(user_id, account_id)` / `None` / `False`, selecting `account_id` and
   falling back to `user_id` when the column is NULL. Adapters build the
   `Principal` from it; `validate()` becomes a thin wrapper.
5. `account_id` uses the `is_valid_user_id` grammar so one parser covers both.
6. `create_token` accepts an optional `account_id`; omitted means
   `account_id = user_id`, so behaviour is unchanged for every existing flow.

Nothing in the slice changes what any user can read or write. Its only
visible effects are grouping in listings and the deprovision hook.

### Migration order and rollback

Follows the idempotent pattern of `_ensure_user_id_column`. A single
backfill is racy: a token created by an old-binary writer between the
backfill and the new writers shipping would keep `account_id` NULL.

1. Fresh schema: add `account_id TEXT` to `_CREATE_TABLE` so new databases
   have the column; existing ones get `ALTER TABLE tokens ADD COLUMN
   account_id TEXT` (nullable, no default) inside `_ensure_table`.
2. Ship readers that tolerate NULL (treat as `user_id`) and writers that
   populate it.
3. Run the backfill **again after every old writer is gone** (all instances
   upgraded): `UPDATE tokens SET account_id = user_id WHERE account_id IS
   NULL AND user_id IS NOT NULL`. The first backfill may run at startup in
   step 1; the second is the one that closes the race.
4. Only then may behaviour depend on the column. Because readers fall back
   to `user_id`, any row still NULL is harmless until step 3 completes.

Re-running any step is a no-op. **Rollback:** the column is additive and ignored by old code, so
rolling back the binary is safe; dropping the column is optional
(`DROP COLUMN` needs SQLite 3.35+ **[unverified]** for the deployed version).
Take a copy of the DB file before step 1.

## 2. Ownership semantics

| Object | Owner key | Today | Notes |
|---|---|---|---|
| Shared/public channel (`ChannelMeta`) | account | `owner = user_id` | Owner stays a user id string; resolved to its account for transfer and deprovision. |
| Project channel | project (via account) | per-user ACL | Project is a naming/ACL scope; see §4. |
| ACL entry | grantee user (later: group) | `ACLEntry.user_id` | |
| Notebook `notebook:<u>` | user | structural parse | Private record plane; owner-only. |
| Memory `memory:<u>` | user | same | |
| Cursors `_system:cursors:<u>[:<s>]` | user / session | `_system_channel_denial` | |
| Presence (`UserPresence`) | user + session | `session_id` field | Ephemeral state. |
| DM `dm:<a>:<b>[:<s>]` | the two users | `dm_participants` | Never account-owned; messages are shared evidence. |
| Queue claim (`ClaimResult.claimed_by`) | user_id, lease-based | `operations/queue.py` `_claimed_by` returns `principal.user_id` (or the body value for privileged callers) | Not session-scoped; expires with its lease. |
| Task board / job records | external owner | **[unverified]** | Owned by the external board/job service; mansio stores references only. |

Rule of thumb: *durable, shared* things belong to the account or project;
*private records* belong to the user; *ephemeral state* (presence, cursors) belongs to the session; queue claims are keyed by `user_id` and bounded by their lease.
Authorization decisions keep using `user_id` until phase 3 (see §4).

## 3. Agent deprovision

Ordered, each step idempotent and individually reportable:

1. **Token revoke** — delete all `tokens` rows for the user (existing
   `delete_user`); sessions fail at next validation.
2. **Owned-channel handling** — for each `ChannelMeta.owner == user`:
   transfer to another account member or an account admin; if none, mark
   archived (read-only, owner = an `_system` placeholder **[unverified: needs a
   schema choice]**). Never delete a channel that still holds messages.
   This includes **owned `broadcast:*` channels**: `broadcast_write_allowed`
   (`authz.py:209`) grants publish to `meta.owner`, and `ensure_channel`
   makes the first publisher the owner, so a deprovisioned user's broadcast
   channels must be transferred or archived or they stay writable by a
   nonexistent owner or become orphaned.
3. **ACL removal** — delete `ACLEntry` rows where the user is grantee.
   Entries the user *granted* stay, with `granted_by` retained as history.
4. **Private records** — `notebook:<u>` and `memory:<u>`: export to the
   operator, then delete on confirmation. Default is retain-and-lock until
   the export is confirmed.
5. **Presence/cursors** — delete `UserPresence` rows and
   `_system:cursors:<u>*`. Queue claims are keyed by `user_id`
   (`operations/queue.py`), not session: release or expire every claim
   whose `claimed_by == user_id` so the messages return to the queue
   immediately rather than waiting out the lease.

**Never delete:** messages the user sent to shared channels, review
verdicts, decision records, DMs the user took part in (the counterparty's
copy), and audit events. Messages keep `sender` as written; the roster simply
no longer lists the user.

Archived DMs (`owner == _system:archive`) that involve a deprovisioned user
are repaired when a *different* participant still exists: ownership returns
to that survivor. Self-DMs (`dm:<u>:<u>[:<s>]`) and DMs whose counterparty
is gone stay archived. Repairs appear as `channels_repaired` in dry-run,
apply and the audit event; DM messages are never rewritten.

Deprovision is an operator (`require_admin`) action in
`operations/admin.py`; a dry-run mode lists what each step would touch.

## 4. Project channel ACL

- Now: per-user `ACLEntry` rows with presets/verbs (`read`, `publish`,
  `delete`, `manage`). Project channels are plain user-named channels, including those under a
  naming prefix registered via `channel_prefixes` (`token_store.py`). They are
  not auto-created; auto-created namespaces (`dm:`, `notebook:`, `memory:`,
  `broadcast:`, `_system:`) are separate and are exempt from the
  owned-channel quota (`design/ACCOUNT_PHASE3.md` §4; `_system:` channels are
  owned by `_system`, never by an account).
- Later: `ACLGroup` (account groups) — an entry's grantee becomes
  a plain user id (as today) or `group:<id>`; `:` is outside the user-id
  grammar, so the two cannot collide. Group expansion happens **inside the ACL
  lookup**, below `access_allowed()`.
- **Every ACL read path must expand groups.** Group expansion cannot live in
  one place unless all of these route through it (line numbers on master
  11b851a): `ChannelStore.get_acl` (`backend_ports.py:441`; `memory.py:749`,
  `sqlite.py:1141`), `check_access` (`backend_ports.py:457`; `memory.py:762`,
  `sqlite.py:1184`), `check_access_many` (`backend_ports.py:477`;
  `memory.py:774`, `sqlite.py:1208`), the `Bus` wrappers (`bus.py:617-645`:
  `check_access`, `check_access_many`, `get_acl`), `operations/acl.py:get_acl`
  (listing for the admin route), and **`authz.broadcast_write_allowed`**
  (`authz.py:209`). Only the memory and sqlite backends implement these.
- **`broadcast_write_allowed` must NOT be routed through `check_access` or
  `access_allowed`.** It reads `bus.get_acl` and matches `entry.user_id`
  itself, and that is deliberate: `broadcast:*` channels are created
  `visibility="public"` (`bus.py:514`), and `access_allowed` grants `publish`
  on a public channel to every user, so `check_access(channel, user_id,
  "publish")` would let anyone publish. Keep the explicit scan: the owner
  may publish; otherwise a user may publish only if an ACL entry whose grantee
  is the user **or a `group:<id>` the user belongs to** grants `publish`,
  evaluated with `permission_allows` and never through the public-publish
  shortcut. Without group expansion in this scan, group-granted publishers on
  `broadcast:*` are denied. Details: `design/ACCOUNT_PHASE3.md` §3.
- **Stable interface:** `access_allowed(owner, visibility, permission, user_id,
  required)` and `permission_allows` do not change; callers still pass a
  resolved `permission`. `Principal` only gains optional fields. This is
  the property the acceptance tests pin.

## 5. Discovery, quota, audit, scope

- **Roster grouping:** `list_users` (`token_store.py:129`) and
  `presence_map` (`operations/admin.py:142`) gain an optional account group
  key; default output is unchanged.
- **Audit:** deprovision and ownership transfers emit an event record to the
  record plane **[unverified]**; the slice defines the event shape only.
- **Quota:** reserved as an `accounts` table column in phase 3; not enforced.

**Out of scope for the slice:** login/SSO, billing, an `accounts` table,
cross-account sharing, group ACLs, quota enforcement, per-account
authorization changes, and tenant isolation of the database.

## 6. Phases and acceptance tests

**Phase 1 — reserve (with plane phase 1).** Add the `account_id` column and
backfill; optional field on `Principal`; no behaviour change.
- Migration is idempotent; second run changes nothing.
- Every non-supertoken row has `account_id == user_id` after backfill.
- Existing authz and token test suites pass unmodified.
- A row inserted by the old writer after the first backfill is filled by the
  second backfill; fresh databases have the column without `ALTER`.
- `Principal` rejects `account_id` on privileged kinds and defaults it to
  `user_id` for `USER`; `validate_identity` returns the token's account.
- Old binary runs against the migrated DB.

**Phase 2 — implement (with plane phase 2).** Account-aware listings,
deprovision operation, ownership transfer/archive.
- Deprovision removes tokens, ACL entries, presence, cursors, and the user's
  queue claims; shared messages, review verdicts and decision records are
  unchanged afterwards (every stored column of those message rows compares
  equal before and after, including `sender`, `payload`, `metadata`).
- A deprovisioned user's owned `broadcast:*` channel is transferred or
  archived; the old owner can no longer publish and the channel's messages
  remain readable.
- Dry-run reports without mutating.
- Owned channel with messages is transferred or archived, never deleted.
- Re-running deprovision is a no-op.
- Roster groups by account; ungrouped output unchanged.

**Phase 3 — full account layer.** `accounts` table, groups, quota, audit. Detailed design: `design/ACCOUNT_PHASE3.md`.
- `ACLGroup` grant yields the same `access_allowed` result as the equivalent
  per-user entries.
- **Group-granted broadcast:** a user who holds `publish` only through a
  group may publish to a `broadcast:*` channel via
  `broadcast_write_allowed`, and a non-member may not; `get_acl`,
  `check_access` and `check_access_many` agree.
- `access_allowed`/`permission_allows` signatures unchanged (guard test).
- Quota denial is auditable; account state `disabled` blocks token validation.

## Open questions

1. Archive placeholder owner: sentinel user, or nullable owner on `ChannelMeta`?
2. Should `account_id` be changeable on a token (account merge), or immutable?
3. Where do audit events live until the record plane exists?
