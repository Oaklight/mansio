# usa3 dev instance — deploy plan

Status: **the one-time reset below was done on 2026-12-18 15:52 UTC**
(`data-dev` is mode `0700`; the old database is kept as
`data-dev.bak-20261218T155250Z`). The dev-only admin password lives in the
mode-0600 file `/root/.mansio-dev/admin-password`. **Do not reset again.**
The smoke scripts and the two-agent soak (PR #583) were run against actual
usa3 at `aef1192` + `9134427`, both with exit 0. The `piazza-deploy` `mansio`
container on the same host was never touched. The history below explains why
the reset was needed: the original `--remote` deploy auto-generated an admin
password that was never fully logged, and a root login, once created, is
permanent (recreating the container with a new `MANSIO_ADMIN_PASSWORD` does
**not** rotate it).

This session has no SSH access to usa3; LocalMCP
(`root@usa3.svr.oaklight.top:38462`) runs the commands below.

## Goal

A second, isolated Mansio server on `usa3.svr.oaklight.top`, built from
current `origin/master`, for agent-integration testing — without touching
any existing container on that host.

## What's actually on usa3

usa3 is **not** a clean host. It already runs an unrelated, long-lived
`mansio` container:

- Compose project `piazza-deploy`, image `mansio:latest`.
- Volume `/srv/agent/piazza-deploy/data`.
- **Public** bindings `0.0.0.0:8741`/`8742` (not loopback).
- Running for 3+ weeks as of this deploy.

This is a pre-existing condition on usa3, not something this PR changes or
is in scope to fix — but it must never be stopped, restarted, or read from,
and its admin/test-password endpoint must never be probed. (It is a
separate deployment from the `cloud.usa2`-hosted instance behind
`piazza.service.oaklight.top` / `piazza-api.service.oaklight.top` that NPS
routes to — usa3 apparently runs its own additional, independently
deployed copy. Do not assume the two are the same credentials or data.)

**Isolation for `mansio-dev` therefore comes from being a distinct compose
project, network, volume, and host-port binding — not from running on a
different host:**

- **Different container/project name.** `mansio-dev`, project `mansio-dev`
  (`-p mansio-dev`), never `piazza-deploy`.
- **Different persistent storage.** `./data-dev/` under the dev clone
  (`/opt/mansio-dev/src/docker/data-dev` on usa3 — see *Actual layout*
  below), never `/srv/agent/piazza-deploy/data`.
- **Loopback-only ports.** `127.0.0.1:18741`/`18742` on the host side,
  confirmed via `docker inspect` — unlike `piazza-deploy`'s public
  `0.0.0.0` bindings. No NPS host mapping has been created for `mansio-dev`.
- **Different network.** Compose gives `mansio-dev` its own project network
  by default; it is not attached to `piazza-deploy`'s.

## Actual layout on usa3

The clone is at `/opt/mansio-dev/src`, with `/opt/mansio-dev/build-start.sh`
and `/opt/mansio-dev/logs/` alongside it. Compose files and `data-dev/`
live under `/opt/mansio-dev/src/docker`. The database file is
`data-dev/mansio.db` — with a plain `--db` deployment like this one, the
token store lives in that **same file**, not a separate `tokens.db`
(`tokens.db` is only the Maildir-backend default). All commands below use
these paths.

## What this plan does **not** do

- Does not stop, restart, reconfigure, or read secrets from `piazza-deploy`
  or any other existing container on usa3.
- Does not delete the existing `mansio-dev` database without first backing
  it up (see *Reset the dev database* below).
- Does not create an `nps-ctl host add` mapping for
  `mansio.service.oaklight.top` or any other public domain. That requires a
  separate, explicit decision once authenticated access to `mansio-dev` and
  the edge mapping itself have been tested, and TLS termination ownership
  is settled — out of scope here.
- Does not add usa3 as an NPS/NPC client.
- Does not merge or force-push anything; this lands as a reviewed PR.

## Reset the dev database

Required once, because the current `data-dev/mansio.db` already has a root
login from the earlier `--remote` deploy, and that cannot be rotated by
recreating the container. The existing dev database has 0 tokens, 0
messages and 0 namespaces (confirmed read-only against the live instance),
so there is nothing to migrate — but back it up rather than deleting it,
in case that changes before this runs. `docker compose` interpolates
`${MANSIO_DEV_ADMIN_PASSWORD:?required}` for every subcommand, including
`down` — not just `up` — so this must happen **after** the password is
exported, not before. It is folded into *Remote commands* as steps 4a–4c
below, in that order, rather than given as a separate command block here,
precisely so the order can't be gotten wrong by running this section on
its own ahead of exporting the password.

## Remote commands (for LocalMCP)

```bash
# 1. Confirm no collision with the existing piazza-deploy project.
docker ps -a --filter name=mansio
ss -ltnp | grep -E ':(18741|18742)\b' || true   # only these must be free; 8741/8742 are already in use by piazza-deploy

# 2. Update the dev clone to this branch at its current head. The clone
#    was left with a local, uncommitted edit to docker-compose.dev.yaml
#    (the old "sed the image to mansio-dev:local" hack from before this
#    file took an image variable) — check for that before touching
#    anything, and preserve it instead of overwriting it:
cd /opt/mansio-dev/src
git status --short
git diff --quiet -- docker/docker-compose.dev.yaml ||   cp docker/docker-compose.dev.yaml      "docker/docker-compose.dev.yaml.local-$(date -u +%Y%m%dT%H%M%SZ).bak"
git fetch origin
git checkout agent/coordinator/usa3-dev-instance
git pull --ff-only origin agent/coordinator/usa3-dev-instance
# `pull --ff-only` fails if the dirty file conflicts with the incoming
# version — if so, inspect the backup above, confirm the committed
# ${MANSIO_DEV_IMAGE} variable already covers whatever the local edit was
# doing, and only then `git checkout -- docker/docker-compose.dev.yaml`
# to take the tracked version. Do not discard the backup.
# To track current master instead of this PR's branch once merged:
#   git checkout master && git pull --ff-only origin master

# 3. Build the image locally (same Dockerfile production uses) rather than
#    pulling a registry tag, so this exercises current origin/master.
#    Check for an existing build-start.sh first (it lives alongside the
#    clone at /opt/mansio-dev/, not inside docker/) and read it before
#    running it, since it may already do this:
test -x /opt/mansio-dev/build-start.sh && cat /opt/mansio-dev/build-start.sh
# Otherwise, do not assume the `build` PyPI package (python3 -m build) is
# installed system-wide — it was missing on usa3. `pip wheel` builds a
# wheel from a pyproject.toml project using pip alone, so a throwaway venv
# is enough, with nothing left behind on the system interpreter:
cd /opt/mansio-dev/src
python3 -m venv /tmp/mansio-dev-build-venv
. /tmp/mansio-dev-build-venv/bin/activate
pip install -q --upgrade pip
pip wheel --no-deps -w packages/mansio-core/dist packages/mansio-core
pip wheel --no-deps -w packages/mansio/dist packages/mansio
deactivate
rm -rf /tmp/mansio-dev-build-venv
docker build -f docker/Dockerfile -t mansio-dev:local \
  --build-arg LOCAL_CORE_WHEEL="$(basename packages/mansio-core/dist/*.whl)" \
  --build-arg LOCAL_WHEEL="$(basename packages/mansio/dist/*.whl)" .

# 4. Export the password BEFORE any `docker compose` command, including
#    `down` — compose validates ${MANSIO_DEV_ADMIN_PASSWORD:?required} for
#    every subcommand. Generate a fresh dev-only password, do not reuse
#    any production credential, and do not write it to a file in the repo.
export MANSIO_DEV_IMAGE=mansio-dev:local
#    Keep the password in a mode-0600 file outside the repo and never print
#    it (no echo, no shell history, no chat or log paste).
umask 077
install -d -m 700 /root/.mansio-dev
[ -e /root/.mansio-dev/admin-password ] && { echo "password file exists, refusing to overwrite" >&2; exit 1; }
openssl rand -base64 24 > /root/.mansio-dev/admin-password
chmod 600 /root/.mansio-dev/admin-password
MANSIO_DEV_ADMIN_PASSWORD="$(cat /root/.mansio-dev/admin-password)"
export MANSIO_DEV_ADMIN_PASSWORD
cd /opt/mansio-dev/src/docker

# 4a. One-time reset: data-dev/mansio.db already has a root login from an
#     earlier deploy (it does, as of this writing), which the export above
#     alone cannot rotate. Skip 4a-4b on a genuinely fresh data-dev.
docker compose -f docker-compose.dev.yaml -p mansio-dev down
docker ps --filter name=mansio-dev --filter status=running -q | grep -q . && { echo "mansio-dev still running, aborting reset" >&2; exit 1; }
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mv data-dev "data-dev.bak-$TS"   # preserves the old DB; never deleted

# 4b. Recreate data-dev with the same 0700 mode as the directory it
#     replaces (mkdir's default umask would leave it group/world-readable).
install -d -m 700 data-dev

# 4c. Bring the isolated dev instance up with the password exported in
#     step 4 (fresh data-dev means it bootstraps the root login with it,
#     instead of the export being silently ignored).
docker compose -f docker-compose.dev.yaml -p mansio-dev up -d

# 5. Verify health, container isolation, and that both projects coexist.
docker ps --filter name=mansio-dev
docker inspect mansio-dev --format '{{json .NetworkSettings.Ports}}'   # expect 127.0.0.1-only
docker ps --filter name=piazza-deploy   # confirm it is still Up, untouched
curl -fsS http://127.0.0.1:18742/health
```

## Run the test suite

```bash
cd /opt/mansio-dev/src/docker/dev-smoke-test
./roundtrip.sh           # test 1: two-agent channel publish/query roundtrip
./dm_session.sh          # test 2: session-scoped directed DM
./presence_heartbeat.sh  # test 3: presence + heartbeat visibility
```

`MANSIO_DEV_ADMIN_PASSWORD` must already be exported (step 4 set it in the
same shell). In a fresh shell, load it from the mode-0600 file without
printing it: `MANSIO_DEV_ADMIN_PASSWORD="$(cat /root/.mansio-dev/admin-password)"; export MANSIO_DEV_ADMIN_PASSWORD`.
It is not retrievable from the container otherwise, and resetting it again
requires another database reset. Each script logs in
to the admin panel (`POST /api/login`), mints the dev agent token(s) it
needs (`POST /api/tokens`), exercises the real `/v1/publish`, `/v1/query`,
`/v1/presence/heartbeat` and `/v1/presence/<user_id>` endpoints against
`http://127.0.0.1:18742` (override with `MANSIO_DEV_API_URL` /
`MANSIO_DEV_ADMIN_URL` if run through an SSH tunnel instead of on-host),
and prints `PASS`/`FAIL` with a non-zero exit on failure.

## Rollback

Same required-variable caveat as the reset section above: `down` still
needs a value for `${MANSIO_DEV_ADMIN_PASSWORD}` even just to tear down.
Export it (the real one if you still have it, any non-empty value
otherwise) before running this.

```bash
cd /opt/mansio-dev/src/docker
docker compose -f docker-compose.dev.yaml -p mansio-dev down
# data-dev/ (and any data-dev.bak-* from a reset) is left on disk; remove
# explicitly only when the user confirms the dev instance is no longer
# needed:
#   rm -rf /opt/mansio-dev/src/docker/data-dev
#   rm -rf /opt/mansio-dev/src/docker/data-dev.bak-*
# build-start.sh and logs/ live alongside the clone at /opt/mansio-dev/,
# not inside docker/; remove them in the same cleanup pass if retiring
# the instance entirely:
#   rm -f /opt/mansio-dev/build-start.sh
#   rm -rf /opt/mansio-dev/logs
```

This never touches `piazza-deploy`, its compose project, or its
`/srv/agent/piazza-deploy/data` volume — they are a distinct compose
project and volume path on the same host, not something `-p mansio-dev`
commands can address.

## Security notes

- The admin panel and HTTP API are loopback-only; reaching them from outside
  usa3 requires an SSH tunnel, by design, until a public mapping is a
  deliberate, approved decision.
- `piazza-deploy` on this same host is **publicly** bound
  (`0.0.0.0:8741`/`8742`). That is a pre-existing condition, not introduced
  or changed by this plan — flagged here for visibility, not remediated in
  this PR.
- The admin password is passed to the container as the
  `MANSIO_ADMIN_PASSWORD` **environment variable** (read by `mansio serve`
  itself), not a CLI flag — it no longer appears in `ps`/`docker top`
  process-argument listings on the host. `docker inspect`'s `Config.Env`
  still shows it to anyone with Docker API access to this container, which
  is the same level of access already required to run any of the commands
  in this doc; this is accepted as a dev-only, loopback-only tradeoff, not
  treated as a production-grade secret store.
- A root login is permanent once created (see *Reset the dev database*).
  Rotating the dev admin password is not a "recreate the container" action
  — it requires backing up and clearing `data-dev/` first.
- Dev tokens and the dev admin password must be distinct from any
  production credential, and must not be committed. The smoke scripts never
  hardcode a token or password — they read `MANSIO_DEV_ADMIN_PASSWORD` from
  the environment and mint short-lived dev tokens via the admin API on each
  run.
- `/opt/mansio-dev` is a dedicated clone, not a copy of another agent's
  worktree (`mansio-wt-555-retention`, `mansio-wt-coord-l4fix`, etc. stay
  untouched — this plan does not read from or write to them).

## Pending before any public mapping

Do **not** run `nps-ctl host add -d mansio.service.oaklight.top ...` until:

1. The dev instance's auth story (who can get a token, admin password
   rotation) is decided — the bootstrap above is for operator use, not a
   permanent credential-management story.
2. Authenticated access to the dev instance through a candidate edge mapping
   has actually been tested (not just assumed to work the same as
   `piazza-deploy`'s), and TLS and ownership of that edge are confirmed
   with the user.
3. The user has explicitly approved adding the public mapping, having seen
   points 1–2 addressed.

## Agent integration test plan (3 tests)

These are persistent, repeatable tests that exercise the dev instance as a
real multi-agent bus, not unit tests against `MemoryBackend`. They run
against `http://127.0.0.1:18742` (or through an SSH tunnel), using dev-only
tokens minted per run. Implemented as `docker/dev-smoke-test/roundtrip.sh`,
`dm_session.sh` and `presence_heartbeat.sh` (shared helpers in `lib.sh`),
and verified end to end against a disposable local instance built from this
same Dockerfile (not usa3, not any production container) before this
revision was pushed:

1. **Two-agent channel roundtrip** (`roundtrip.sh`). Agent A publishes to a
   `broadcast:` channel via `POST /v1/publish`; Agent B reads it back via
   `GET /v1/query`. Exercises the full publish/query path on a real
   SQLite-backed server, not a mock. (`broadcast:` is used because a fresh
   instance has no registered custom prefixes or namespaces yet — plain or
   arbitrary `foo:` channel names are rejected until a prefix is
   registered or a `project:`/`self:`/`tenant:` namespace is created.)
2. **Directed DM across sessions** (`dm_session.sh`). Sender DMs one
   `session_id` of the recipient (`dm:<a>:<b>:<session>`); a different
   session of the same recipient must not see it (verified by expecting a
   failed/empty read), while the sender reads it back from any of its own
   sessions, including a session-less request. Pins the session-scoped DM
   behavior against a live server.
3. **Presence + heartbeat visibility** (`presence_heartbeat.sh`). Agent A
   heartbeats with metadata; Agent B reads the roster via
   `GET /v1/presence/<user_id>` and confirms the metadata is visible.
   Exercises the SQLite presence path end to end.
