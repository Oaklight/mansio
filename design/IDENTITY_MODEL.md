# Identity model: Account (panel login + tenant), User, AccountKey

Status: implemented: M1 (account login); M2 (account keys, the `act-`
credential with the `token_manage` scope, `GET /v1/account`, account creation
returning a key, key and token rotation, explicit account binding on new
tokens, and a configurable `max_account_keys`); M3 (the admin UI pages for
keys, users and the agent roster, human-as-agent: an account login links one
existing agent and mints tokens for it, the root badge, create-account and
key-rotate controls, and the non-forced account delete rule); and the
account-login merge (2026-12-06): **`admin_users` is gone**, and the panel
login is a property of the `accounts` row. One account has one login, and an
account may exist without one (the pre-merge rows). The bus identity keeps the
wire field `user_id`; the planned `user_id` → `agent_id` rename is cancelled,
because "user" now names the bus identity again and "account" names the login.

Not implemented: a membership record (so a new agent identity is still
root-only) and forced account deletion (delete is non-forced: live agent
tokens make it a disable). As built, an account key may issue a token only for
a user that already has live tokens, all in its account, and the HTTP adapter
confines a key to `/v1/account` (default deny for every other authenticated
route); likewise an account login may link only an agent its account already
owns (`/api/me/agent`, `/api/me/token`). Admin account routes live under
`/api/accounts` (`/api/users` is the bus-user roster).
Scope: the login, policy and messaging identities, and the credential that
delegates agent-token issuance to an account owner.

## 1. Problem

Three different things shared the name "user":

- the messaging identity on the bus (`user_id`: tokens, channels, DM, cursors,
  presence, queue, notebooks);
- the policy boundary (`accounts`, quotas, disabled state, ACL groups);
- the human who logs into the admin panel (originally one shared password,
  then a separate `admin_users` table).

Separate login and tenant rows meant two identity layers with no user-visible
reason to exist. The panel showed three pages — Accounts, Users, Agents — that
were hard to tell apart, and `admin_users.id` was a generated id unrelated to
the account it governed.

## 2. Model

| Entity | What it is | Cardinality |
| --- | --- | --- |
| **Account** | Panel login **and** policy tenant: username, scrypt password, role, state, quotas, ACL groups, audit, ownership | 1 login per account; 1 account → N users |
| **User** | Messaging identity (wire field `user_id`) | Exactly one account; credential = agent token (`mst-`) |
| **AccountKey** | Machine credential for one account | N per account (cap 3 active); mints agent tokens |

Root is the account `root` with role `root`; it is not scoped to another
account and cannot be disabled. A user with no live tokens still has an account
row (`seed_accounts`), but no login until root creates one.

Humans are users when linked: an account with `agent_id` can open a client with
that user's token and send/receive like any other user. An AI worker is a user
with no account login. An account key is never a messaging identity.

### Credentials

| Credential | Prefix | Holder | May do |
| --- | --- | --- | --- |
| Account session cookie | – | Account login | manage its own account's users/tokens; root manages all |
| Account key | `act-` | project automation | issue/list/revoke **agent tokens** in its account only |
| Agent token | `mst-` | user | messaging: publish/query/subscribe/DM/queue/presence/cursors |
| Supertoken | `mst-` | break-glass operator | global wildcard; not used for routine provisioning |

## 3. Decisions

- **One login per account.** The `accounts` row carries `username`,
  `password_hash` and `role`; the login id *is* the account id. A second login
  for one account is refused (409), and a database that still has the old
  `admin_users` table is migrated by copying each login onto its account and
  dropping the table. When several old logins shared one account, the first by
  creation order survives.
- **Disabling an account disables its login.** State is one column: a disabled
  account's tokens stop validating and its admin session is refused on the next
  request. There is no separate "disabled tenant, active login" state.
- **Root is the account `root`.** It is bootstrapped from the configured admin
  password when no root login exists, is never scoped, and cannot be disabled.
- **An account login may link one user** (`agent_id`, nullable) and mint tokens
  for it, only when the user already has live tokens all in that account.
  Creating a new user identity stays root-only.
- **AccountKey scopes are `token_manage` only.** It cannot create a supertoken,
  another account key, or an account; cannot change quotas or disable the
  account; cannot cross accounts.
- **A user belongs to exactly one account.** New tokens take the account from
  the issuing credential; the body cannot override it. `COALESCE(account_id,
  user_id)` is kept only for legacy rows.
- **Passwords** use `hashlib.scrypt` (n=2**14, r=8, p=1, 16-byte salt) with a
  constant-time compare; no third-party dependency. Sessions stay in memory and
  carry the account id; the audit actor is that id.
- **The bus field stays `user_id`.** "User" is the bus identity; the M4
  `user_id` → `agent_id` rename is cancelled.

## 4. Schema (TokenStore database)

The login columns live on `accounts`; there is no `admin_users` table.

```sql
CREATE TABLE accounts (
    account_id             TEXT PRIMARY KEY,
    display_name           TEXT NOT NULL DEFAULT '',
    state                  TEXT NOT NULL DEFAULT 'active'
                           CHECK (state IN ('active','disabled')),
    state_reason           TEXT NOT NULL DEFAULT '',
    state_changed_at       TEXT,
    state_changed_by       TEXT,
    max_tokens             INTEGER,
    max_owned_channels     INTEGER,
    max_publish_per_minute INTEGER,
    username               TEXT,             -- NULL = no panel login
    password_hash          TEXT,             -- scrypt$N$r$p$salt$hash
    role                   TEXT CHECK (role IN ('root','admin')),
    agent_id               TEXT,             -- optional human-as-user link
    last_login_at          TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    updated_by             TEXT
);
CREATE UNIQUE INDEX idx_accounts_username
    ON accounts (username) WHERE username IS NOT NULL;
CREATE TABLE account_keys (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL,
    key_hash     TEXT NOT NULL,              -- SHA-256 of the act- key
    label        TEXT NOT NULL DEFAULT '',
    scopes       TEXT NOT NULL DEFAULT 'token_manage',
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,              -- account id or 'bootstrap'
    last_used_at TEXT,
    revoked_at   TEXT
);
```

An old database is migrated in one transaction: each `admin_users` row is
copied onto its account (`root` becomes account `root`), the old table is
dropped, and `admin_users` never comes back. A second login for one account is
dropped, because the merged model is one login per account.

## 5. Principals and authorization (R9)

`PrincipalKind` gains `ADMIN_USER` and `ACCOUNT_KEY`. `Principal` gains
`admin_user_id` and `account_id` (both `None` except for those kinds).
`ADMIN_USER` is a logged-in account: `admin_user_id` is the account id, and
`account_id` equals it for a non-root login; root carries `account_id = None`,
so every existing root gate keeps working unchanged. `USER` (bus identity)
keeps its current meaning; `ADMIN` remains the legacy shared session when no
account login exists. The auth matrix tests are extended for:

- `ACCOUNT_KEY`: `/v1/account/tokens*` only; every other messaging or admin
  route is forbidden.
- `ADMIN_USER`: admin routes for its account; root routes for any account;
  password change for itself; no messaging unless it also holds an agent token.
- `USER`: unchanged; a token's account is `tokens.account_id`.

## 6. APIs

Admin (session):

```
POST   /api/accounts                      root: create a login-backed account (or a key-only account)
GET    /api/accounts[/{id}]               account-scoped for a login; all for root
DELETE /api/accounts/{id}                 root: no agent tokens => delete; else disable
POST   /api/accounts/{id}/keys            create key (value shown once)
GET    /api/accounts/{id}/keys            list keys (no secret)
DELETE /api/accounts/{id}/keys/{kid}      revoke
GET    /api/me                            the signed-in account (legacy flag when none)
GET    /api/me/agent                      my linked user, or null
PUT    /api/me/agent                      link a user my account already owns
DELETE /api/me/agent                      unlink
POST   /api/me/token                      token for my linked user (shown once)
```

Account key (`Authorization: Bearer act-...`):

```
POST   /v1/account/tokens                 {user_id,label} → agent token
GET    /v1/account/tokens                 list, no secrets
DELETE /v1/account/tokens/{id}
```

All account-key routes force `account_id` from the key; a body/query that
addresses another account is `403`. `max_tokens` applies to agent tokens; a
`max_account_keys` cap (default 3) applies to active keys.

## 7. Audit

Events on `_system:audit`, envelope `audit_version: 1`, actor = account id or
account-key id:

`account_login_created|password_changed`, `panel_login_denied`,
`account_agent_linked|unlinked`, `account_deleted`,
`account_key_created|revoked|rotated`, `account_token_issued|revoked|rotated`,
`account_disabled|enabled|quota_set|quota_denied`.
An account delete that would strand agent tokens emits `account_disabled` with
`detail.requested = "delete"` instead.

Login denials coalesce per (username, client ip) per minute with
`detail.suppressed`, mirroring the account/token denial audits. Events never
carry a password, hash, token or key.

## 8. Migration phases

### M1 — Account login (done)

`accounts` gains the login columns; `admin_users` is bootstrapped as the
account `root`; login by username+password; session carries the account id;
`/api/me`; password change; root creates accounts. Legacy single-password login
remains only when no account login exists. The old `admin_users` table is
merged and dropped on first start.

### M2 — Account keys and explicit account binding (done)

`account_keys` table; `act-` keys validated by the token store; principal
`ACCOUNT_KEY`; `/v1/account/tokens*`; `account_id` forced from the key;
`max_tokens` enforced; the active-key cap. Root creating an account returns its
login; rotating a key revokes the old hash immediately.

### M3 — Admin UI and human-as-agent (done)

Accounts / Users / Groups / Tokens / Prefixes in the panel; account create
(one-time key reveal when no login is requested); account key management (show
once, rotate, revoke); the login section and password change on the account
detail; link/unlink my user; "my user token"; root badge; delete rules in the
UI. The retired "Admin users" page is gone; the former "Agents" page is now
**Users** (bus identities). An account delete is root-only and non-forced: with
agent tokens present it disables the account instead, while a deletable
account loses its keys and its login.

### M4 — Cancelled

The `user_id` → `agent_id` rename is cancelled. Remaining deferred items: a
multi-login membership table (not planned under the merged model), OIDC/SCIM,
account deletion with force.

## 9. Security notes

- Only hashes are stored (`scrypt` for passwords, SHA-256 for tokens and keys).
- Login attempts are rate-limited per IP as today; denials are audited and
  coalesced.
- Session cookies stay `HttpOnly; SameSite=Strict`; sessions do not survive a
  restart. Changing a password ends the account's other sessions.
- An account key is shown once; listing returns only id/label/prefix/usage.
- A rotated or revoked credential is rejected on the next request; for SSE the
  existing per-event/keepalive revalidation applies.
- Audit events never contain a token, key, or password value.
- Presence metadata is visible to every authenticated user, so `cwd`, `host`,
  `pid` and `tmux` are readable across accounts unless collection is off.

## 10. Non-goals (this effort)

Messaging semantics, channel ACLs, quota algorithms, the SSE revalidation path
and the bus field names are unchanged. Users keep exactly one account; account
merging stays out of scope.
