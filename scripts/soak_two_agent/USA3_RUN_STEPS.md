# Running the soak harness against the usa3 dev instance

Scope: this file is for whoever has SSH access to `cloud.usa3` (this
session does not — confirmed again: no SSH config entry for the host here,
and a direct connection attempt times out).

**Run only the reviewed wrapper below. Do not construct ad-hoc commands
that read the admin password file, call `/api/login` directly, or echo a
token — a direct secret-reading command was already blocked once by
LocalMCP's security check.**

## Current state (per the usa3 operator, 2026-12-18 15:52 UTC)

The dev DB was already backed up and reset: `/opt/mansio-dev/src/docker/data-dev`
is mode `0700`, and `data-dev.bak-20261218T155250Z` exists alongside it. A
dev-only admin password file exists at `/root/.mansio-dev/admin-password`
on usa3. **Do not reset the database again.**

## The one command to run

```bash
scripts/soak_two_agent/usa3_dev_run.sh /path/to/a/PR-581-checkout
```

`scripts/soak_two_agent/usa3_dev_run.sh` (this PR, run from a checkout of
the exact head this doc ships with) is the single reviewed entry point.
It, in order:

1. Refuses to run unless `GET /health` succeeds and `docker inspect` shows
   the `mansio-dev` container actually running — and refuses
   unconditionally if pointed at `piazza-deploy`.
2. Reads `/root/.mansio-dev/admin-password` into a shell variable itself.
   The password is never put on a command line, never echoed/printed, and
   never written to a file.
3. Sources `docker/dev-smoke-test/lib.sh` from the PR #581 checkout path
   given as its one argument, logs in, then runs `roundtrip.sh`,
   `dm_session.sh`, and `presence_heartbeat.sh` from that same checkout.
4. Mints the soak harness's two tokens in-process (never written to a
   file) and runs `scripts/soak_two_agent/run.py` (this PR) against them.
5. Prints only step names, exit codes, and PASS/FAIL per step, plus the
   soak harness's own duration line. There is no output filter — none of
   that printed output is derived from the password or a minted token, so
   there is nothing to filter.
6. Stops at the first failed step (non-zero exit). A login failure prints
   only the HTTP status (e.g. `HTTP 401`) and does **not** attempt a
   reset — report that status back rather than guessing or retrying with
   a different password source.

PR #581's smoke-test files and this PR's harness are on different
branches; the wrapper's one argument is wherever PR #581
(`agent/coordinator/usa3-dev-instance`) is checked out on usa3.

The script defaults to and strictly binds to the real usa3 values
(loopback `:18741`/`:18742`, container `mansio-dev`, the password file
above) and refuses to run against anything else. **On usa3 itself, do not
set any `MANSIO_DEV_*` override** — plain env drift is refused outright.
Those overrides, plus `USA3_DEV_RUN_ALLOW_OVERRIDE=1` (required for any of
them to take effect), exist only so this script can be validated against
a disposable local instance first; see the script's own header comment.
`piazza-deploy` is refused as a target unconditionally, override flag or
not. `MANSIO_USER_A`/`MANSIO_USER_B` and
`SOAK_ITERATIONS`/`SOAK_INTERVAL_SECONDS` are not gated — they only
change the soak harness's own agent names and run length.

## Reporting back

Report the exact output and the wrapper's own final exit code — a human
paraphrase of stdout is not a substitute for it. The two minted tokens
remain valid afterward (ordinary agent tokens, not single-use); revoke
them via the admin panel if the dev instance should not keep standing
credentials for `soak-agent-a`/`soak-agent-b` around.

## Known residual exposure

Neither this wrapper nor PR #581's `docker/dev-smoke-test/lib.sh` (as of
its reviewed head, `aef1192`) puts the password or a token on a command
line, but they use different stdin routes. This wrapper pipes the request
body to curl with `--data-binary @-`. `lib.sh` pipes a curl config to
`curl -K -` (the `Authorization` header and the login body). Neither uses
`-d`/`-H` argv for a secret. The remaining exposure is narrower: this wrapper's own
password variable, and the two minted tokens it exports for the smoke
scripts and the soak harness, are readable from `/proc/<pid>/environ` of
the processes that hold them (same-privilege/root only); separately,
`docker inspect mansio-dev` shows the admin password the container was
started with, since `docker-compose.dev.yaml` passes it as a container
environment variable. Nothing here claims to close either of those.

## Verified usa3 runs

This wrapper, at this PR's head `9134427`, run against PR #581's head
`aef1192`, has completed successfully on the real usa3 dev instance
twice: a 30-iteration run and a 75-iteration run, both exit code `0`,
all steps PASS.

## What this will never do against usa3

- It will not touch the `piazza-deploy` container or any production
  instance.
- It will not create or modify any NPS/NPC mapping.
- It will not reset the dev database. The existing backup
  (`data-dev.bak-20261218T155250Z`) and password file stay as the single
  source of truth; nothing here duplicates or re-runs that reset.
