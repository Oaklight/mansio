# Identity model: AdminUser, Account, Agent

Status: implemented: M1 (admin user login, #534); M2 (account keys, the `act-`
credential with the `token_manage` scope, `GET /v1/account`, account creation
returning a key, key and token rotation, explicit account binding on new
tokens, and a configurable `max_account_keys`); and, of M3, the admin UI pages
for keys, users and the agent roster plus human-as-agent (an admin user links
one existing agent and mints tokens for it). Not implemented: a membership
record (so a new agent identity is still root-only), and the M3 delete rules
(deleting users and accounts) and root badge. As built, an account key may
issue a token only for a user that already has live tokens, all in its
account, and the HTTP adapter confines a key to `/v1/account` (default deny for
every authenticated route); likewise an account admin may link only an agent
its account already owns (`/api/me/agent`, `/api/me/token`). Admin-user routes
live under `/api/admin-users` (`/api/users` stays the agent roster). Proposed
2026-12-05. Extends `ACCOUNT_PHASE3.md`; does not replace it.
Scope: the login, policy and messaging identities, and the credential that
delegates agent-token issuance to an account owner.

## 1. Problem

Today three different things share the name "user":

- the messaging identity on the bus (`user_id`: tokens, channels, DM, cursors,
  presence, queue, notebooks);
- the policy boundary (`accounts`, quotas, disabled state, ACL groups);
- the human who logs into the admin panel (one shared password, no user row).

`tokens.account_id` defaults through `COALESCE(account_id, user_id)`, and no
server path writes a different value, so every agent silently gets its own
account. Accounts therefore grow one per agent, the admin panel cannot have
several humans with different roles, audit records the actor as `admin`/null,
and delegating "issue tokens for my project" requires the global admin
password or a supertoken.

## 2. Model

| Entity | What it is | Cardinality |
| --- | --- | --- |
| **Account** | Policy tenant: quotas, disabled state, ACL groups, audit, ownership | 1 account → N agents; N admin users (root is global) |
| **Agent** | Messaging identity (wire field `user_id` for now) | Exactly one account; credential = agent token (`mst-`) |
| **AdminUser** | Human login for the admin panel | 0..1 account (root: none); 0..1 linked agent |
| **AccountKey** | Machine credential for one account | N per account (cap 3 active); mints agent tokens |

Humans are agents when linked: an AdminUser with `agent_id` can open a client
with that agent's token and send/receive like any other agent. An AI worker is
an agent with no AdminUser. An account key is never a messaging identity.

### Credentials

| Credential | Prefix | Holder | May do |
| --- | --- | --- | --- |
| Admin session cookie | – | AdminUser | manage accounts/users/keys within its account; root manages all |
| Account key | `act-` | project automation | issue/list/rotate/revoke **agent tokens** in its account only |
| Agent token | `mst-` | agent | messaging: publish/query/subscribe/DM/queue/presence/cursors |
| Supertoken | `mst-` | break-glass operator | global wildcard; not used for routine provisioning |

## 3. Decisions

- **One account per non-root AdminUser.** Root is global. A membership table is
  deferred; the schema uses `admin_users.account_id` (nullable only for root).
- **An AdminUser may link one agent** (`agent_id`, nullable). Creating a user
  creates a same-name agent in its account by default; the link can be omitted.
- **AccountKey scopes are `token_manage` only.** It cannot create a supertoken,
  another account key, or an account; cannot change quotas or disable the
  account; cannot cross accounts.
- **An agent belongs to exactly one account.** New tokens take the account from
  the issuing credential; the body cannot override it. The `COALESCE` default is
  kept only for legacy rows, never for new issuance.
- **Root is undeletable.** It can change its own password and any other user's.
  A disabled account blocks login *management* but leaves read-only status
  visible; root is exempt.
- **Deleting an AdminUser disables the login and unlinks the agent; it never
  deletes the agent, its tokens, or its history.** Deleting an account is
  root-only, requires no active agent tokens, and is otherwise a disable.
- **Passwords** use `hashlib.scrypt` (n=2**14, r=8, p=1, 16-byte salt) with a
  constant-time compare; no third-party dependency. Sessions stay in memory as
  today and carry the AdminUser id; the audit actor is that id.

## 4. Schema (TokenStore database)

```sql
CREATE TABLE admin_users (
    id            TEXT PRIMARY KEY,          -- stable, not the username
    username      TEXT NOT NULL UNIQUE,      -- login name, [a-z0-9._-]{3,64}
    password_hash TEXT NOT NULL,             -- scrypt$N$r$p$salt$hash
    role          TEXT NOT NULL CHECK (role IN ('root','admin')),
    account_id    TEXT,                      -- NULL only for root
    agent_id      TEXT,                      -- optional human-as-agent link
    state         TEXT NOT NULL DEFAULT 'active'
                  CHECK (state IN ('active','disabled')),
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE account_keys (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL,
    key_hash     TEXT NOT NULL,              -- SHA-256 of the act- token
    label        TEXT NOT NULL DEFAULT '',
    scopes       TEXT NOT NULL DEFAULT 'token_manage',
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,              -- admin user id or 'bootstrap'
    last_used_at TEXT,
    revoked_at   TEXT
);
```

`tokens.account_id` becomes mandatory for new rows; existing rows keep their
current `COALESCE` value. No column is dropped in this phase.

## 5. Principals and authorization (R9)

`PrincipalKind` gains `ADMIN_USER` and `ACCOUNT_KEY`. `Principal` gains
`admin_user_id` and `account_id` (both `None` except for those kinds).
`USER` (agent) keeps its current meaning; `ADMIN` remains the legacy shared
session until M1 removes it. The auth matrix tests are extended for:

- `ACCOUNT_KEY`: `/v1/account/tokens*` and `GET /v1/account` only; every other
  messaging or admin route is forbidden.
- `ADMIN_USER`: admin routes for its account; root routes for any account;
  password change for itself; no messaging unless it also holds an agent token.
- `USER`: unchanged; a token's account is `tokens.account_id`.

## 6. APIs

Admin (session):

```
POST   /api/accounts                      root: create; returns one account key
GET    /api/accounts[/{id}]               account-scoped for admin; all for root
POST   /api/accounts/{id}/keys            create key (value shown once)
GET    /api/accounts/{id}/keys            list keys (no secret)
DELETE /api/accounts/{id}/keys/{kid}      revoke
POST   /api/accounts/{id}/keys/{kid}/rotate
GET    /api/users                         AdminUser roster (not agents)
POST   /api/users                         create user (+ optional agent link)
PATCH  /api/users/{id}                    role/state/agent link
POST   /api/users/{id}/password           self or root
GET    /api/me/agent                      my linked agent, or null
PUT    /api/me/agent                      link an agent my account already owns
DELETE /api/me/agent                      unlink
POST   /api/me/token                      token for my linked agent (shown once)
```

Account key (`Authorization: Bearer act-...`):

```
GET    /v1/account                        account id, state, quotas, usage
POST   /v1/account/tokens                 {user_id,label} → agent token
GET    /v1/account/tokens                 list, no secrets
DELETE /v1/account/tokens/{id}
POST   /v1/account/tokens/{id}/rotate
```

All account-key routes force `account_id` from the key; a body/query that
addresses another account is `403`. `max_tokens` applies to agent tokens; a
`max_account_keys` cap (default 3) applies to active keys.

## 7. Audit

New events on `_system:audit`, envelope `audit_version: 1`, actor = admin user
id or account-key id:

`admin_user_created|updated|password_changed|login_denied`,
`admin_user_agent_linked|unlinked`,
`account_key_created|revoked|rotated`, `account_token_issued|revoked|rotated`.

Login denials coalesce per (username, client ip) per minute with
`detail.suppressed`, mirroring the existing account/token denial audits.

## 8. Migration phases

### M1 — AdminUser login (no agent-account changes)

1. `admin_users` table + scrypt + root bootstrap: on startup, if the table is
   empty, create `root` with the configured admin password. Log a one-time
   notice. Keep accepting that password until a root row exists; afterwards the
   DB is authoritative.
2. Login by username+password; session carries the AdminUser id; `/api/me`;
   password change; root can create users. Legacy single-password login remains
   available only when no AdminUser exists.
3. Audit actor for admin mutations becomes the AdminUser id.
4. Acceptance: root bootstrap idempotent; wrong password 401 + coalesced
   denial; user without an account cannot act outside root; tests pin disabled
   user and root-only routes.

### M2 — Account keys and explicit account binding

1. `account_keys` table; `act-` tokens validated by the token store; principal
   `ACCOUNT_KEY`.
2. `/v1/account/tokens*`; `account_id` forced from the key; `max_tokens`
   enforced; `max_account_keys` cap.
3. Root creating an account returns one key once; rotating revokes the old hash
   immediately (an open SSE stream is revalidated by the existing T56 path).
4. `tokens.account_id` mandatory at creation; admin/account-key issuance passes
   it explicitly; legacy rows keep their value.
5. Acceptance: cross-account 403; agent token minted by a key works for
   messaging and counts against the account; a revoked key cannot mint;
   disabling the account blocks the key and its agents; two stores on one file
   share quotas.

### M3 — Admin UI and human-as-agent

Accounts / Users / Agents pages; account key management (show once); user
password change; link/unlink my agent; "my agent token" creation; root badge;
delete rules enforced in the UI. The accounts page keeps the existing quotas
and disable controls.

### M4 — Deferred

Rename the bus field `user_id` → `agent_id` across contracts/DB/MCP/docs; a
multi-account membership table; OIDC/SCIM; account deletion with force.

## 9. Security notes

- Only hashes are stored (`scrypt` for passwords, SHA-256 for tokens and keys).
- Login attempts are rate-limited per IP as today; denials are audited and
  coalesced.
- Session cookies stay `HttpOnly; SameSite=Strict`; sessions do not survive a
  restart.
- An account key is shown once; listing returns only id/label/prefix/usage.
- A rotated or revoked credential is rejected on the next request; for SSE the
  existing per-event/keepalive revalidation applies.
- Audit events never contain a token, key, or password value.

## 10. Non-goals (this effort)

Messaging semantics, channel ACLs, quota algorithms, the SSE revalidation path
and the bus field names are unchanged. Agents keep exactly one account; account
merging stays out of scope.
