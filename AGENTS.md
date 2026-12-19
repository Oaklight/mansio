# AGENTS.md — Mansio

> Context file for AI coding assistants. Symlinked as `CLAUDE.md`.

## What this project is

Mansio is a **lightweight message bus for multi-agent AI collaboration** —
named channels with pub/sub semantics, cursor-based polling, and built-in
identity management, instead of point-to-point RPC or shared memory between
agents.

No third-party runtime dependencies: the server and client each depend on
exactly one first-party package (`mansio-core`); everything else is stdlib
or vendored (`zerodep`).

## Architecture

### Request flow

```
Backend (storage)  →  Bus (routing)  →  Operations (use cases)  →  Adapter (wire)
 SQLite / Memory /       pub/sub,         auth + validation,        HTTP (REST+SSE),
 NATS / Maildir          channels         *.to_dict() responses     IRC, admin UI
```

A wire adapter never calls the `Bus` directly. It maps wire input into a
DTO, passes a `Principal` and the DTO to an **Operations** use-case function
in `mansio.operations`, and maps the result (or an `OperationError`)
back onto its own wire format. This is enforced, not just documented:
`packages/mansio/tests/test_boundary_bus_access.py` AST-scans `adapters/`
and `admin/` for any `bus.<attr>` / `self._bus.<attr>` load and fails on
anything beyond the lifecycle `close()` call.

### Principal

`mansio.principal.Principal` is a closed identity enum —
`USER · SUPERTOKEN · ADMIN · SERVICE · NO_AUTH · ADMIN_USER · ACCOUNT_KEY` —
constructed once per request by the wire adapter's auth middleware, never by
Operations or the Bus. `USER` carries a `user_id` if and only if it is that
kind; every other kind carries none. `ADMIN_USER` is a logged-in **account**:
`admin_user_id` is the account id, and `account_id` equals it for a non-root
login; root is the account `root` and carries `account_id = None`, so every
root gate keeps working unchanged. `ACCOUNT_KEY` (an account-scoped machine
credential: required `account_id`, not "privileged") is produced by the HTTP
adapter for an `act-` key. Neither is `is_privileged`; `require_admin` accepts
root only, and `cursors._owner` only lets `SUPERTOKEN`, `ADMIN` and `NO_AUTH`
name another user. `test_http_auth_matrix.py` pins that every kind is either
produced or reserved. An unexpected token-validation result raises instead of
falling back to a privileged principal — there is no silent escalation path.

### Sessions

A runtime session is not an identity. An optional `X-Mansio-Session`
header (1–64 characters of letters, digits, `.`, `_`, `-`; malformed is a
400) is parsed by `HttpAdapter` into request state and copied into
`OperationContext.session_id` (default `None`) by the route's
`session_context()` helper. It never enters `Principal`, and authorization
and ACLs stay keyed by `user_id`. The session scopes three things:

- the cursor row: `(user, session)` in `user_cursors` (via `/v1/cursors`)
  instead of the user-level row; a backend without the table (Maildir, NATS)
  stores the same map in the legacy channel `_system:cursors:<user>:<session>`
  instead of the user-level `_system:cursors:<user>`;
- the presence row: presence is stored per `(user_id, session_id)`, with
  `session_id=""` as the user-level row;
- a directed DM: `dm:<sender>:<recipient>:<session>` is readable and
  writable by the recipient only from the matching session; the recipient's
  other sessions do not see it. The first participant (the sender) reads it
  from any of its own sessions, including a user-level client with no
  session.

`MansioClient` derives the session from `MANSIO_SESSION_ID`, then the
runtime variable — `CLAUDE_CODE_SESSION_ID` (Claude Code),
`CODEX_SESSION_ID` then the older `CODEX_THREAD_ID` (Codex) — when the
caller does not pass one. `mansio-agent poll` prefers the `session_id` in
the SessionStart hook JSON on stdin over those variables; an explicit
`MANSIO_SESSION_ID` still wins.

Codex CLI 0.162.1 trims the MCP child's environment: the child receives
neither `CODEX_SESSION_ID` nor `CODEX_THREAD_ID`. The MCP server therefore
falls back to a handoff record written by the Codex `SessionStart` hook
(`mansio-agent poll --format codex`). The record lives under
`~/.local/state/mansio/codex-sessions/<workspace-digest>/<hook-parent-pid>.json`
(the first pid left after trimming to the Codex process, not necessarily the
Codex pid itself), holds the hook's process ancestry (pid plus `/proc` start
time and comm), and is matched by the MCP child against its own ancestor
chain. Records expire after seven days and are read only when they are
owner-only; on a platform without `/proc`, matching is restricted to the
current workspace digest and the record's `cwd` must corroborate it. Two Codex
sessions in one workspace have different pids and cannot cross over; an
ambiguous or missing match yields the user-level session instead of a guess.
The SessionStart hook is therefore required for implicit session scoping under
Codex; without it, pass `session_id` explicitly or set `MANSIO_SESSION_ID`
in the MCP server's `env` block. See
`mansio_client/codex_session.py` and the probe in `design/CODEX_NATIVE_WAKE.md`.

Cross-account delivery is a Mansio concern: native host socket channels do
not cross OS accounts, but a Mansio identity is whatever its token resolves
to, so users on one server DM each other regardless of account. The
`mansio_agents` `sessions` list names a directed target. The MCP server
derives a session from the runtime environment, then — under Codex — from
the SessionStart handoff. The hook still prints the id; the delivery tools
(`mansio_read`, `mansio_poll`, `mansio_wait`, `mansio_check_unread`,
`mansio_heartbeat`, `mansio_dm_read`) accept an explicit `session_id` to
override the implicit value, while `mansio_dm_send` and `mansio_user_status`
use `session_id` for the target.

### Operations

`mansio.operations.*` (`messages`, `channels`, `acl`, `queue`,
`presence`, `cursors`, `streams`, `admin`, `account_login`, `account_keys`,
`account_tokens`, `human_agent`, `accounts`, `groups`) is the use-case layer: every function takes
an `OperationContext` (`bus`, `authz`, `token_store`,
`allow_unauthenticated`, `session_id`), a `Principal`, and a request DTO,
and returns a result DTO or raises `OperationError(kind, message)`. A route
registers one context and copies it per request when the header carries a
session, so `ctx.session_id` narrows reads, cursors, presence, and directed
DMs without changing the `Principal`. Adapters own the mapping from
`OperationError.kind` to a wire status (HTTP code, IRC NOTICE); Operations
never imports an adapter's types.

Account quotas are enforced in `TokenStore.create_token` (`max_tokens`),
`operations/channels.create_channel` (`max_owned_channels`) and
`operations/messages.publish` (`max_publish_per_minute`). `max_tokens` is
checked and inserted under one `BEGIN IMMEDIATE`, so it holds exactly across
server processes. `max_owned_channels` counts owned channels on the bus
backend and the limit comes from the token store (two stores, no shared
transaction), so concurrent creates can overshoot slightly; on a backend
without channel metadata (NATS, Maildir) it is not enforced.
`max_publish_per_minute` is a fixed 60 s window kept in the token store's
`quota_windows` table (one conditional upsert per publish), so server
processes sharing that database enforce one limit; a database error, or a token
store without the full shared-window capability (reserve, release and prune
together), falls back to a **per-process** counter (N processes then allow N
times the rate; the warning is rate-limited). The fallback counter and the denial audits use weak
keys, expire and are size-capped, so they never retain an `OperationContext`,
`Principal` or `Bus`. One lazy worker flushes audits after a quiet period
that every denial re-arms; a denial arriving during an in-flight audit is
carried forward, and flushed at the next minute boundary even if no further
denial comes, not dropped.
An account key (`act-` plus 48 hex, `account_keys` table, SHA-256 only, shown
once) authenticates as `PrincipalKind.ACCOUNT_KEY` with the key id as audit
actor. The HTTP adapter confines it to `/v1/account` (default deny; every other
authenticated route answers 403 before a handler runs; only the public
`/health` and `/v1/auth/check` still answer, as they never read the principal),
where it can read the account's state, quotas and usage and issue, list,
rotate or revoke only its own account's agent tokens, for users that already
have live tokens in that account (`TokenStore.account_owns_user`). Root creates
an account and its first key at `POST /api/accounts`, and creates, lists,
rotates or revokes keys at `/api/accounts/<id>/keys` (at most
`--max-account-keys` active per account, default 3); a disabled account blocks
its keys and its agents. New agent tokens bind an explicit `account_id`; a body
that tries to move an existing user to another account is refused.

Admin panel logins are columns on the `accounts` row (scrypt passwords, roles
`root` and `admin`; one login per account): `username`, `password_hash`,
`role`, `agent_id`, `last_login_at`. The former `admin_users` table is merged
into `accounts` and dropped on first start (`migrate_admin_users`). On startup,
if no root login exists, `root` is created from the configured admin password
and the database is authoritative afterwards; a password-only login (the
existing form) logs in as `root`. A session carries the account id
(`PrincipalKind.ADMIN_USER`), is re-read on every request, and its id is the
audit `actor` (`Principal.actor`). Root manages everything; an account-bound
login reads only its own account, and disabling the account also ends its
session. The admin UI shows **Accounts** (`accounts`: logins, quotas, keys,
disable), **Users** (route `users`, the bus roster with presence metadata and an
account filter), Groups, Tokens and Prefixes; the retired Admin-users page is
gone. An account login may link one user that already belongs to its account
(root: any user with live tokens) and mint tokens for it:
`GET`/`PUT`/`DELETE /api/me/agent`, `POST /api/me/token` (a tokenless or foreign
id is refused, so the link cannot claim a new identity; the "My agent" card on
the account detail drives it). Routes: `GET /api/me`, `POST /api/accounts`
(root creates an account + login), `POST /api/accounts/<id>/password`. See
`design/IDENTITY_MODEL.md`.

IRC has no token, so it resolves the mapped user's account from the token
store on every message (`operations/accounts.py:user_principal`): a disabled
account's messages are dropped and audited, and quotas count under the real
account; see `adapters/irc.py` and `design/ACCOUNT_PHASE3.md` (open question
4, including the limit for users whose tokens were revoked).

### ServerAdapter

`mansio.server_adapter.ServerAdapter` is the server-side port
(`attach(bus)` → `serve_forever()` → `shutdown()`); `HttpAdapter` and
`IrcAdapter` (`packages/mansio/src/mansio/adapters/`) implement it.
`MansioServer` (`packages/mansio/src/mansio/server.py`) is the orchestrator
that binds one `Bus` to one or more adapters — `add_adapter()` is the only
way a new wire protocol joins a running server.

### Contracts

`mansio_core.contracts` holds the wire DTOs, split by domain (`messages`,
`channels`, `acl`, `queue`, `presence`, `system`, `admin`, `account`) plus `base.py`
(`WireResult`, `message_to_dict`), `errors.py` (`ContractError` →
`ErrorResult`), and `sse.py` (`StreamEvent`, `WarningEvent`). A route parses
its request with one `parse_*` function per request shape and builds its
response with the DTO's own `to_dict()` — there is no separate serializer
module. The admin UI's `contracts.js` is **generated** from
`mansio_core.contracts.admin` by `scripts/gen_admin_contracts.py`; never
hand-edit it (see *Files to never edit*).

### Backends

`mansio.backend_ports.Backend` (ABC) is the storage contract; a backend
additionally implements whichever capability `Protocol`s it supports —
`ChannelStore`, `Watchable`, `Deletable`, `Presenceable`, `Compactable` — so
the Bus can check `isinstance(backend, Watchable)` instead of a feature
flag. `SQLiteBackend` (WAL, persistent), `MemoryBackend` (ephemeral,
testing), `NATSBackend` (JetStream, cross-process watch, no channel
metadata), `MaildirBackend` (filesystem, no channel metadata) live in
`mansio/backends/`.

`Presenceable` stores one row per `(user_id, session_id)`; the empty
session id is the user-level row used by clients that send no session.
`SQLiteBackend` schema v4 keys `user_presence` on that pair and migrates
existing rows to `session_id=''`; the other backends implement the same
contract with their own storage. A lookup without a session prefers the
user-level row and falls back to that user's newest session row.

Presence metadata is stored exactly as sent (`None` clears it, `{}` stays
empty). `MansioClient` heartbeats carry auto-collected `name`, `runtime`, `cwd`,
`pid`, `host` and `tmux` (`pane`, `socket`) next to `display_name`
(`mansio_client/presence.py`): explicit metadata is merged over them and wins,
`heartbeat(metadata, auto=False)` sends exactly what is given, and
`MANSIO_PRESENCE_AUTO=0` turns collection off (a client built with
`presence_auto=True` overrides it); `MANSIO_RUNTIME` names the runtime and wins
over any host marker, and `heartbeat_min_interval` drops repeats of an
identical payload (a failed send is not counted, so it retries at once). `SQLiteBackend` batches presence writes: heartbeats
coalesce per `(user_id, session_id)` and are committed in one transaction at
most once per `MANSIO_PRESENCE_FLUSH_INTERVAL` seconds (default 1, `0` writes
each heartbeat); `users()`, `user_status()`, `delete_presence()` and `close()`
flush first, so a heartbeat is readable at once; that flush now runs on the
read path, so a read can wait up to the SQLite `busy_timeout` and a flush
failure surfaces as an error on that read. Request activity uses
`touch_presence`, which refreshes `last_seen` and keeps the announced metadata
on every Presenceable backend (SQLite, Memory, NATS, Maildir). Other processes
reading the database file directly can lag by up to the interval. Presence
metadata is visible to every authenticated user, so in a multi-tenant
deployment `cwd`, `host`, `pid` and `tmux` of an agent are readable by the
others; turn collection off (`MANSIO_PRESENCE_AUTO=0`) where that matters.

### Boundary rules (checked, not just documented)

| Rule | Content | Check |
| --- | --- | --- |
| R1–R3 | `mansio_core` imports neither `mansio` nor `mansio_client`; `mansio` imports `mansio_core`, never `mansio_client`; `mansio_client` imports `mansio_core`, never `mansio` | `scripts/check_import_boundaries.py` (CI `boundaries` job) |
| R7 | A wire adapter (`adapters/`, `admin/`) reaches messages, channels, ACL, queue, presence, and cursors only through Operations; the allowed-violations list is empty | `packages/mansio/tests/test_boundary_bus_access.py` |
| R9 | Every wire adapter produces a `Principal` explicitly; no bare string or sentinel stands in for identity | Adapter auth-middleware tests (`test_http_auth_matrix.py`, `test_auth_backend_independence.py`) |

## Repository layout

Three distributions live under `packages/`, plus a root `pyproject.toml`
that holds tooling configuration only (ruff, ty, complexipy — no runtime
code):

| Path | Distribution | Import root | Owns |
| --- | --- | --- | --- |
| `packages/mansio-core/` | `mansio-core` | `mansio_core` | The shared kernel: domain types, wire contracts, the `Transport` protocol, the package version |
| `packages/mansio/` | `mansio` | `mansio` | The server runtime (Bus, backends, authorization, token store, Operations, Principal, ServerAdapter port) plus the HTTP/IRC adapters, admin panel and `mansio serve` CLI |
| `packages/mansio-client/` | `mansio-client` | `mansio_client` | The agent SDK (`MansioClient`), `mansio-client` CLI, `mansio-mcp` MCP server, `mansio-agent` installer |

`mansio` and `mansio-client` both depend on `mansio-core` with a same-minor
window, so a core patch release never forces a server or client release.
Read the tree with `ls`/`find` when a path is needed — this section records
ownership and conventions the filesystem can't show; it does not record
file sizes or line counts, which go stale as soon as a file changes.

### `packages/mansio-core/src/mansio_core/`

| Module | Holds |
| --- | --- |
| `types.py` | Domain types: `Message`, channel/ACL value objects — the single source; `contracts` never redefines them |
| `contracts/` | Wire DTOs by domain, `parse_*`, `*Result.to_dict()`, `StreamEvent`/`WarningEvent`, `ErrorResult` |
| `transport.py` | `Transport` protocol (the client-side port; implementation lives in `mansio_client`) + `WarningSource` |

### `packages/mansio/src/mansio/`

| Module | Holds |
| --- | --- |
| `principal.py` | `Principal`, `PrincipalKind` — see *Architecture* |
| `operations/` | Use-case functions by domain, `OperationContext`, `OperationError` — see *Architecture* |
| `server_adapter.py` | `ServerAdapter` protocol (the port; implementations live alongside it) |
| `backend_ports.py` | `Backend` ABC + the capability `Protocol`s |
| `backends/` | `SQLiteBackend`, `MemoryBackend`, `NATSBackend`, `MaildirBackend` |
| `bus.py` | `Bus` — routing/orchestration; never does its own authorization |
| `authz.py` | `ChannelAuthorizer` — structural channel rules, ACL, batched list-access checks |
| `token_store.py` | API token issuance/validation (`mst-` prefix; `pzt-` accepted as a deprecated alias) plus the `accounts` table (state, quotas, login columns) |
| `account_login_store.py` | Account login on the `accounts` row: scrypt passwords, root bootstrap, login verification; merges and drops the legacy `admin_users` table |
| `system_policy.py`, `metrics.py` | Cross-cutting policy and metrics, kept dependency-free so `Bus` can import them without creating a cycle |
| `server.py` | `MansioServer` — binds one `Bus` to one or more `ServerAdapter`s |
| `cli.py` | `mansio serve` — the composition root: builds the `Bus`, backend, `TokenStore`, adapters, admin server from CLI args |
| `adapters/http.py` | `HttpAdapter` — lifecycle + middleware + fixed-order route registration (see its own docstring for the "editing a route means editing the module" rule) |
| `adapters/routes/` | One `register(app, ctx)` module per route group, sharing one frozen `RouteContext`; `_common.py` holds cross-route helpers |
| `adapters/irc.py` | `IrcAdapter` — nick→user authorization mapping (not authentication), bridges only unregistered/public channels, never `dm:`/`notebook:`/`memory:`/`_system:` |
| `admin/server.py` | `AdminServer` — same composition-root shape as `adapters/http.py`, for the admin panel's own port |
| `admin/routes/` | One module per admin route group + `_shared.py` (`RouteContext`, error mapping) |
| `admin/view.py` | `AdminView` — the one place that assembles admin JSON from `operations.admin` results into `contracts/admin.py` DTOs |
| `admin/auth.py` | `SessionAuth` (admin panel session cookie; `TokenAuth` is a deprecated alias) |
| `admin/static.py` | Serves `admin.html` and `admin/assets/` — allowlisted paths only |
| `admin/assets/` | The admin UI: flat JS/CSS files (no `css/`/`js/` subdirectories — a deliberate deviation, see `design/DESIGN.md`), `contracts.js` is generated (never hand-edit). `packages/mansio/jsconfig.json` enables `allowJs`/`checkJs`/`noEmit`; `make check-js` and CI's `js` job type-check the assets with pinned TypeScript 5.7.2 |

### `packages/mansio-client/src/mansio_client/`

| Module | Holds |
| --- | --- |
| `client.py` | `MansioClient` — the SDK facade, composed from mixins (cursors, semantic API, batching, loop detection) |
| `cli.py` | `mansio-client` — the full SDK-over-CLI |
| `mcp.py` | `mansio-mcp` — MCP stdio server; exposes client operations as tools. 14 tools are the **stable contract** (A2 in `docs/AGENT_ENTRY.md`): their names and required parameters must not change; everything else may. The optional `session_id` argument on `mansio_dm_send` and `directed` on `mansio_dm_read` do not change the A2 contract |
| `transport/http.py` | The sole `Transport` implementation (HTTP + SSE); `create_transport(url)` selects by scheme |
| `delivery/agent.py` | `AgentDelivery` — Pull (cursor, at-most-once) / Queue (lease, at-least-once) / Stream (SSE, best-effort) as one surface; MCP tools and `mansio-agent poll` call this, never the wire directly |
| `agent/` | `mansio-agent` installer: `install`/`poll`/`watch`/`doctor`/`uninstall` for Claude Code and Codex, including surgical TOML editing (`toml_edit.py`) |
| `cursors.py`, `coalesce.py`, `semantic.py` | Cursor persistence, message batching, the semantic API (DM/notebook/memory/broadcast) mixins `client.py` composes |
| `federation.py` | Two-instance bridging between separate Mansio servers — **experimental**, API may change without notice |
| `injectors.py` | Framework push-integration helpers (see `examples/instructions/`) |

### Other top-level paths

| Path | Holds |
| --- | --- |
| `docs/` | `AGENT_ENTRY.md` (the A1–A7 agent contract), `AGENT_CLI.md` |
| `design/` | `DESIGN.md` / `DESIGN_EN.md` — the full design rationale; `ui-screens/` |
| `docs_en/`, `docs_zh/` | User-facing documentation, each an **orphan branch** mounted as a git worktree. Edit inside the worktree only |
| `docs_arch` | A third orphan branch (not mounted by default): the living architecture page (`index.html`), mermaid + ELK, current-vs-target diagrams kept structurally parallel in pairs. See its own `README.md`/`check.py` once checked out |
| `examples/adapters/` | `poll-mansio.sh` — the SessionStart-hook poll script wired into the push-integration story |
| `skills/` | Distributable agent skills; `skills/mansio/` is the Mansio skill (`SKILL.md` + a stdlib-only `scripts/mansio_onboard.py`), copied into `~/.claude/skills` or `<project>/.claude/skills` with `skill-install` |
| `examples/instructions/` | Per-framework prompt-instruction snippets (Claude Code, Codex, opencode, generic) |
| `scripts/` | `check_import_boundaries.py` (R1–R3), `gen_admin_contracts.py` (admin `contracts.js` generator/checker) |

### Conventions the filesystem does not show

- A retired internal module name (e.g. the pre-rename `mansio_web`) has **no
  alias**: importing it raises `ModuleNotFoundError` like any other removed
  module. This is a deliberate no-parity-gate stance for internal
  boundaries — do not add a compat shim for one.
- A **public API** rename that predates this stance keeps a
  `DeprecationWarning`-emitting alias until `mansio` 1.0 (`MemoryStorage` →
  `MemoryBackend`, `StorageBackend` → `Backend`, the `pzt-` token prefix,
  `TokenAuth` → `SessionAuth`). Do not add a new one of these either —
  the bar for a new public rename needing a compat window is a decision,
  not a default.
- `packages/*/src/*/_vendor/**` is vendored through `zerodep`; each package
  has its own `_vendor/` and `zerodep.lock.json`. Never edit it in place —
  update upstream, re-vendor.
- `admin/assets/contracts.js` is generated from
  `mansio_core.contracts.admin`; `packages/mansio/tests/test_admin_contracts_generated.py`
  runs the generator with `--check` and fails if the committed file is
  stale. Regenerate with `python scripts/gen_admin_contracts.py`, never hand-edit.
- Some tests skip themselves when a dependency is missing: the NATS backend
  tests need a `nats-server` binary on `PATH`; the IRC adapter tests need
  the `irc` extra. A skip is not a pass — if you're changing that area,
  install what it needs and confirm the tests actually ran.

## Setup and commands

```bash
conda activate mansio
pip install -e packages/mansio-core
pip install -e packages/mansio-client
pip install -e "packages/mansio[dev,test,irc]"
pre-commit install
```

```bash
make format    # ruff check --fix + ruff format
make lint      # ruff check + ty check
make test      # core, then server, then client suites (pytest -v --tb=short)
make test-js   # admin UI JS tests via node --test
make check-js  # admin UI JS type check via pinned TypeScript 5.7.2
make build     # build packages/mansio (alias: build-package)
make help      # full target list, including per-package build/push/clean
```

Running the suites separately matters: CI runs them in different
environments (`test-core` installs only core; `client-check` installs only
core + client, to prove the client never imports the server — see
*Workflow*).

```bash
python -m pytest packages/mansio-core/tests/
python -m pytest packages/mansio/tests/
python -m pytest packages/mansio-client/tests/
```

Tooling config (ruff, ty, complexipy) lives in the root `pyproject.toml`;
`.pre-commit-config.yaml` wires ruff + ty + complexipy as git hooks.
`pre-commit run --all-files` covers everything CI's `lint` job does.

## Contributing guidelines

Read `CONTRIBUTING.md` before making changes — dependency rules, the
client-must-work-without-the-server rule and how to verify it locally, and
the full table of PR checks.

## Definition of done

1. `make lint` and `make test` exit 0; a skipped NATS/IRC test is not a pass
   for changes in that area (install what it needs and confirm it ran)
2. `scripts/check_import_boundaries.py` passes (CI's `boundaries` job)
3. `ruff check --fix && ruff format` applied to changed files; `pre-commit
   run --all-files` is clean
4. New code has tests alongside the existing suite for that package
5. Google-style docstrings on public APIs; comments in English
6. No manual edits to `_vendor/` or `admin/assets/contracts.js`
7. Python ≥ 3.10 compatibility
8. A behavior change that touches a boundary (R1–R3, R7, R9) keeps its
   test green — these are ratchets, not guidelines

## Workflow

- **Branch from `master`**, open a PR, require CI green before merge.
- **Merge strategy: merge commit** (`gh pr merge --merge`). This repo has
  no required status checks and no branch protection auto-merge — watch CI
  yourself, then merge manually; do not use `gh pr merge --auto`.
- Branch naming: `feat/...`, `fix/...`, `refactor/...`, `test/...`,
  `docs/...`, `ci/...`, `rename/...` (or, for an agent's own lane,
  `agent/<name>/<topic>`).
- Commit subjects follow Conventional Commits with the package as scope
  where it applies: `fix(core): ...`, `refactor(server): ...`,
  `test(server): ...`, or no scope for a repo-wide change (`docs: ...`,
  `ci: ...`).
- Never force-push to `master`.
- **No AI co-author tags in commits.** `.github/workflows/strip-ai-coauthor.yml`
  rewrites a same-repo PR's commits to remove them whenever the PR is opened
  or updated; a fork PR instead gets a failing check naming the offending commit,
  because the bot cannot push to a fork. Don't rely on the bot — don't add
  the trailer in the first place.
- Reviewer gates are tiered by change risk: a routine PR needs CI green
  plus one architecture check; a structural change (a boundary rule, a
  public contract, a migration phase) gets a full reviewer round.

## Release process

Core+server and the client release on **separate** manual workflows, each
triggered by `workflow_dispatch`, never by tag push. `mansio-core` is a
first-party dependency of both others, so **publish it first**: a
server-only or client-only release is only valid when the matching
`mansio-core` version is already live on the target index.

### Core + server (`Release` workflow)

1. Bump `__version__` in `packages/mansio-core/src/mansio_core/__init__.py`
   **and** `packages/mansio/src/mansio/__init__.py` — the workflow verifies
   each package it publishes matches the requested version.
2. ```bash
   gh workflow run "Release" --repo Oaklight/mansio -f version=X.Y.Z -f targets=both
   ```
   `targets` is `both` (default), `core` or `server`. `both` tags `vX.Y.Z`,
   builds both wheels, publishes `mansio-core` then `mansio` to PyPI, triggers
   the Docker build, and creates the GitHub Release. `core` publishes only
   `mansio-core` (no tag, Docker image or GitHub Release). `server` publishes
   only `mansio`, verifies that the matching `mansio-core` version is already
   on PyPI, then tags and releases as usual. `Test Release` takes the same
   `targets` input against TestPyPI. The client is not a target: it keeps its
   own workflow and version train.

### Client (`Release mansio-client` workflow)

1. Bump `__version__` in
   `packages/mansio-client/src/mansio_client/__init__.py`.
2. ```bash
   gh workflow run "Release mansio-client" --repo Oaklight/mansio -f version=X.Y.Z
   ```

### Docker

`docker/Dockerfile` installs `mansio==$PACKAGE_VERSION` from PyPI (or a
local wheel under `packages/mansio/dist/` when one is present) — the image
is never built from source. `DOCKER_IMAGE := oaklight/mansio`.
`.github/workflows/docker-safety.yml` runs on any Dockerfile/`.dockerignore`
change, independent of a release.

## Documentation

- `docs_en/` and `docs_zh/` are user-facing docs on separate orphan
  branches, mounted as worktrees. Update both in the same task when you
  change documented behavior — splitting the two languages across separate
  sessions leads to drift.
- `design/DESIGN.md` / `DESIGN_EN.md` is the internal design rationale
  (bilingual, same-repo, not an orphan branch). Update it when an
  architectural decision changes, not for every PR.
- `docs_arch` (orphan branch, check out with `git worktree add`) is the
  living current-vs-target architecture page. A current/target pair shares
  one node-and-edge skeleton; progress is a CSS class (`landed`/`todo`), not
  a different diagram shape. No handwritten line counts or file sizes in a
  diagram label — they go stale immediately. Run `python3 check.py .`
  inside that worktree before pushing (it needs a local Chromium).
- `docs/AGENT_ENTRY.md` is the agent contract (A1–A7) and the 14-tool stable
  MCP surface — update it whenever a stable tool's name or required
  parameters would change, and treat that as a breaking change requiring
  discussion, not a routine edit.

## Adding an Operation (checklist)

Adding a use case (a new way an adapter reaches the Bus) means adding to
`mansio.operations`, never widening the R7 allowlist.

1. **Function** in the matching `operations/<domain>.py` (or a new domain
   module): signature `op(ctx: OperationContext, principal: Principal, dto)
   -> ResultDTO`, raising `OperationError(kind, message)` on failure. No
   HTTP/IRC/MCP types inside.
2. **DTOs** in `mansio_core.contracts.<domain>` — a request `parse_*` and a
   result dataclass with `.to_dict()`, if the use case is wire-facing.
3. **Principal gate** — state explicitly which `PrincipalKind`s are allowed
   and what each one additionally restricts (e.g. `USER` may only touch its
   own `user_id`); this belongs in the docstring and in a test, not left
   implicit.
4. **Adapter wiring** — the HTTP route or admin route calls the use case and
   maps its DTO/`OperationError` onto the wire; it must not call the Bus
   itself (R7 will fail if it does).
5. **Unit tests** beside the existing operation tests for that domain, plus
   an adapter-level test if a route changed.
6. **MCP/client surface** — if this use case should be reachable from an
   agent, add or extend a `mansio_client` method and, only if it belongs in
   the stable contract, an MCP tool (update `docs/AGENT_ENTRY.md`'s A2 table
   — see note there about the 14-tool contract).
7. **AGENTS.md** — add the operation to this file's Operations table if it
   is a new domain module.

## Adding a new backend (checklist)

1. **Implement `Backend`** (the ABC in `backend_ports.py`) plus whichever
   capability `Protocol`s it genuinely supports — `ChannelStore`,
   `Watchable`, `Deletable`, `Presenceable`, `Compactable`. Do not
   implement a capability by raising `NotImplementedError`; omit it so
   `isinstance()` checks answer correctly.
2. **Module** in `mansio/backends/<name>.py`.
3. **Unit tests** mirroring an existing backend's test module — at minimum
   the shared backend contract tests plus any capability-specific ones.
4. **Capability matrix** — update the backend capability table in
   `design/DESIGN.md` (persistence, channel metadata/ACL, delete,
   cross-process watch, presence, compaction).
5. **`mansio serve` wiring** — add a mutually-exclusive CLI flag in
   `mansio/cli.py` (alongside `--db`/`--maildir`/`--nats`) and its branch
   that constructs the backend and the `Bus`.

## Escalation

- Wire response mismatch → check the DTO in `contracts/<domain>.py`, then
  the Operation in `operations/<domain>.py`, then the adapter route
- Boundary test failure (R1–R3, R7, R9) → do not widen an allowlist to make
  it pass; move the offending call into Operations instead
- Admin UI contract mismatch → regenerate with
  `python scripts/gen_admin_contracts.py`, don't hand-edit `contracts.js`
- `_vendor/` issue → never fix in place; update upstream, re-vendor
  (`zerodep`)
- NATS/IRC test failures → likely a missing `nats-server` binary or the
  `irc` extra, not a real regression; confirm before investigating further
- Test failure after 3 attempts → stop, report full output
- Never: delete files to fix errors, skip tests, modify `_vendor/` or
  `contracts.js` directly, widen an R7/R9 allowlist

## Service planes

Three planes share the bus. Exchange is for messages between agents, state is per-user bookkeeping, record is an agent's private notes.

| Plane | Namespace | Default visible? | Retention | Surface |
| --- | --- | --- | --- | --- |
| exchange | plain channels, custom prefixes | yes (a private channel only to its owner and ACL entries) | kept | `mansio_channels`, `mansio_read` / `mansio_poll` / `mansio_wait`, `GET /v1/channels` |
| exchange | `broadcast:<topic>` | yes | kept | `mansio_broadcast_list` / `mansio_broadcast_read` |
| exchange | `dm:<a>:<b>[:<session>]` | only to the two participants; a directed DM (`dm:<a>:<b>:<s>`) narrows the recipient to session `<s>`, and the sender reads from any session | kept | `mansio_dm_read` / `mansio_dm_send` |
| exchange | work-queue channels (claim state lives on the message row: `status`, `claimed_by`, `claimed_at`, `lease_until`) | yes | kept; the claim is a lease | `mansio_queue_claim` / `mansio_queue_ack` / `mansio_queue_status` |
| state | `user_cursors` table via `/v1/cursors` (legacy `_system:cursors:<user>[:<session>]` is import-only, closed to scoped writes; it stays the store on a backend without the table) | no (hidden unless `include_system`) | merged per channel (max id); legacy channel compacted to the latest snapshot (`system_policy.py`) | `mansio_poll` / `mansio_check_unread` (owner only) |
| state | presence storage (one row per user and session; SQLite: `user_presence`; not a channel) | n/a | overwritten on each heartbeat | `mansio_user_status` / `mansio_agents` / `mansio_heartbeat` |
| state | `_system:notifications:<user>` | no (hidden unless `include_system`) | kept (no compaction policy) | `mansio_notifications` (owner only) |
| state | `_system:agents` (legacy presence log) | no | kept; retired/read-only legacy log — scoped writes 403, `MansioClient` writes presence through the heartbeat, presence table is the only roster | reads closed to scoped callers; privileged principals only (supertoken/admin; no-auth when allowed) |
| record | `notebook:<user>` (incl. `thought` messages) | only to the owner | kept | `mansio_note` / `mansio_note_read` / `mansio_thought` / `mansio_thought_read` |
| record | `memory:<user>` | only to the owner | kept | `mansio_memory_store` / `mansio_memory_recall` |

Verified at master `82faebf`:

- `list_channels` hides `_system:*` unless `include_system=True`
  (`operations/channels.py`); the admin channel list has the same toggle
  (`operations/admin.py`, default hidden).
- `MansioClient._announce()` writes a presence heartbeat through the
  transport (`client.py`); it no longer publishes to `_system:agents`. That
  channel is retired: scoped reads and writes are closed (`authz.py`), and the
  presence table is the only roster. Privileged principals can still reach it.
- Only `_system:cursors:*` has a compaction policy (`system_policy.py`).

Rules: no new `_system:*` namespaces. New state needs a table and an endpoint,
not a channel. Column and retention claims above come from the code named;
the `_system:notifications:<user>` write path was not traced.

## Files to never edit

- `packages/*/src/*/_vendor/**` — vendored dependencies, managed externally
  (`zerodep`; each package has its own `[tool.zerodep]` section)
- `packages/mansio/src/mansio/admin/assets/contracts.js` — generated from
  `mansio_core.contracts.admin` by `scripts/gen_admin_contracts.py`
- `docs_en/`, `docs_zh/`, `docs_arch` — separate git branches; edit inside
  the worktree only
