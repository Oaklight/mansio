# Running the soak harness against the usa3 dev instance

Scope: this file is for whoever has SSH access to `cloud.usa3` (this
session does not — confirmed again: no SSH config entry for the host here,
and a direct connection attempt times out). It describes the exact steps
to run `scripts/soak_two_agent/run.py`, plus the three existing smoke
scripts from PR #581, against the usa3 dev instance at `127.0.0.1:18742`
(loopback-only; run these on the usa3 host itself, or over an SSH tunnel to
that loopback port).

## Current state (per the usa3 operator, 2026-12-18 15:52 UTC)

The dev DB was already backed up and reset: `/opt/mansio-dev/src/docker/data-dev`
is mode `0700`, and `data-dev.bak-20261218T155250Z` exists alongside it. A
dev-only admin password file exists at `/root/.mansio-dev/admin-password`
on usa3.

**Do not reset the database again.** Use the existing password file as-is.
If login with it fails, diagnose (wrong path, stale/rotated file, wrong
instance) — do not fall back to another reset.

## What to check out on usa3

Two branches' content is needed, since the smoke scripts live on PR #581
and the soak harness lives on this PR:

- PR #581 (`agent/coordinator/usa3-dev-instance`, latest reviewed head) for
  `docker/dev-smoke-test/{lib.sh,roundtrip.sh,dm_session.sh,presence_heartbeat.sh}`
  and `docker/docker-compose.dev.yaml`.
- This PR (`agent/coordinator/soak-e2e-harness`) for
  `scripts/soak_two_agent/run.py`.

Either check out both branches into separate directories, or merge/cherry
whichever files are missing into the working tree you run from — just
don't mix in anything else from either branch's unrelated changes.

## Steps

1. Confirm the target is the isolated dev instance, not the pre-existing
   `piazza-deploy` container also on usa3:
   ```bash
   curl -fsS http://127.0.0.1:18742/health; echo
   docker inspect mansio-dev --format '{{.Config.Image}} {{.State.Status}}'
   ```
2. Read the admin password from the existing file into an environment
   variable only — never echo it, never copy it into another file:
   ```bash
   export MANSIO_DEV_ADMIN_PASSWORD="$(cat /root/.mansio-dev/admin-password)"
   ```
3. Verify login works, using the existing helper (from the PR #581
   checkout) rather than a one-off curl:
   ```bash
   cd /path/to/pr-581-checkout
   . docker/dev-smoke-test/lib.sh
   admin_login && echo "admin_login: ok"
   ```
   If this fails: do **not** reset the database. Instead check (a) the
   password file's content has no trailing newline/whitespace issue, (b)
   `mansio-dev` is actually the container this password was set on (not a
   container recreated since), (c) the admin port really is `18741` on
   this host. Report the exact curl/HTTP error back rather than guessing.
4. Run the three existing smoke scripts (PR #581), still with
   `MANSIO_DEV_ADMIN_PASSWORD` exported from step 2:
   ```bash
   cd /path/to/pr-581-checkout/docker/dev-smoke-test
   ./roundtrip.sh
   ./dm_session.sh
   ./presence_heartbeat.sh
   ```
5. Mint exactly two tokens for the soak harness, in the same shell, so they
   never touch a file:
   ```bash
   . /path/to/pr-581-checkout/docker/dev-smoke-test/lib.sh
   admin_login
   export MANSIO_TOKEN_A=$(create_dev_token "soak-agent-a")
   export MANSIO_TOKEN_B=$(create_dev_token "soak-agent-b")
   ```
   Do not `echo "$MANSIO_TOKEN_A"` or write either token to a file. To
   confirm they were set, check only that the variable is non-empty
   (`[ -n "$MANSIO_TOKEN_A" ] && echo set`), never its value.
6. Run the soak harness (this PR), against the loopback port:
   ```bash
   cd /path/to/pr-583-checkout
   export MANSIO_API_URL=http://127.0.0.1:18742
   export MANSIO_USER_A=soak-agent-a
   export MANSIO_USER_B=soak-agent-b
   python3 scripts/soak_two_agent/run.py
   ```
   Default run is ~2 minutes (30 iterations). For a ~5 minute run:
   `SOAK_ITERATIONS=75 python3 scripts/soak_two_agent/run.py`.
7. Report back the real output for every script run in steps 4 and 6: the
   exit code and, for the soak harness, its own `PASS`/`FAILED` summary
   lines and the wall-clock duration it printed (`soak run complete in
   <n>s`). Do not report success unless the script's own exit code was 0 —
   a human paraphrase of stdout is not a substitute for it.
8. The two soak-harness tokens remain valid afterward (ordinary agent
   tokens, not single-use). Revoke them via the admin panel if the dev
   instance should not keep standing credentials for
   `soak-agent-a`/`soak-agent-b` around.

## What this harness will never do against usa3

- It will not touch the `piazza-deploy` container or any production
  instance.
- It will not create or modify any NPS/NPC mapping.
- It will not reset the dev database. The existing backup
  (`data-dev.bak-20261218T155250Z`) and password file stay as the single
  source of truth; nothing here duplicates or re-runs that reset.
