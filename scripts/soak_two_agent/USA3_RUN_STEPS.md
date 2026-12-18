# Running the soak harness against the usa3 dev instance

Scope: this file is for whoever has SSH access to `cloud.usa3` (this
session does not). It describes the exact steps to run
`scripts/soak_two_agent/run.py` against the usa3 dev instance at
`127.0.0.1:18742` (the server is loopback-only; run these commands on the
usa3 host itself, or over an SSH tunnel to that loopback port).

## Blocker: no token can be minted yet

Per `docs/USA3_DEV_DEPLOY.md` on PR #581 (`agent/coordinator/usa3-dev-instance`,
head `36324d8`): the usa3 dev instance's root admin login was already
bootstrapped once, with a password nobody has anymore. `AccountLoginStore.bootstrap_root`
is a no-op once a root login exists — restarting the container with a new
`MANSIO_ADMIN_PASSWORD` does **not** rotate it. There is currently no way to
log in to that instance's admin panel, and therefore **no way to mint the
two agent tokens this harness needs.**

This must be resolved first, using the backup-and-reset procedure already
documented in `docs/USA3_DEV_DEPLOY.md` (steps 4a–4c on PR #581): stop the
dev container, move `data-dev` aside (never delete it), recreate it, and
bring the container back up with a freshly exported `MANSIO_DEV_ADMIN_PASSWORD`
so root bootstraps cleanly. **This harness does not do that reset itself**,
and neither should it — that is a separate, already-reviewed procedure
scoped to PR #581, and this PR does not touch it.

## Steps, once the admin panel is reachable with a known password

1. Confirm the target is in fact the isolated dev instance, not the
   pre-existing `piazza-deploy` production-ish container also on usa3:
   ```bash
   curl -fsS http://127.0.0.1:18742/health; echo
   docker inspect mansio-dev --format '{{.Config.Image}} {{.State.Status}}'
   ```
2. Log in to the admin panel and mint exactly two tokens — do this in the
   same shell you will run the harness from, so the tokens never touch a
   file:
   ```bash
   JAR=$(mktemp)
   curl -fsS -c "$JAR" -X POST http://127.0.0.1:18741/api/login \
     -H 'Content-Type: application/json' \
     -d "$(MANSIO_DEV_ADMIN_PASSWORD="$MANSIO_DEV_ADMIN_PASSWORD" python3 -c \
          'import json,os; print(json.dumps({"password": os.environ["MANSIO_DEV_ADMIN_PASSWORD"]}))')"

   export MANSIO_TOKEN_A=$(curl -fsS -b "$JAR" -X POST http://127.0.0.1:18741/api/tokens \
     -H 'Content-Type: application/json' \
     -d '{"user_id":"soak-agent-a","label":"soak e2e harness a"}' \
     | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"]["token"])')

   export MANSIO_TOKEN_B=$(curl -fsS -b "$JAR" -X POST http://127.0.0.1:18741/api/tokens \
     -H 'Content-Type: application/json' \
     -d '{"user_id":"soak-agent-b","label":"soak e2e harness b"}' \
     | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"]["token"])')

   rm -f "$JAR"
   ```
   Do not `echo "$MANSIO_TOKEN_A"` or write either token to a file. If you
   need to confirm they were set, check only that the variable is non-empty
   (`[ -n "$MANSIO_TOKEN_A" ] && echo set`), never its value.
3. Run the harness from a checkout of this branch
   (`agent/coordinator/soak-e2e-harness`) or the merged commit, against the
   loopback port:
   ```bash
   export MANSIO_API_URL=http://127.0.0.1:18742
   python3 scripts/soak_two_agent/run.py
   ```
   Default run is ~2 minutes (30 iterations). For a ~5 minute run:
   `SOAK_ITERATIONS=75 python3 scripts/soak_two_agent/run.py`.
4. Report back the real output: the exit code, the `PASS`/`FAILED` summary
   lines, and the wall-clock duration the script itself printed
   (`soak run complete in <n>s`). Do not report success unless the script's
   own exit code was 0 — a human paraphrase of the output is not a
   substitute for it.
5. After the run, the two tokens remain valid on the dev instance (they are
   ordinary agent tokens, not single-use). Revoke them via the admin panel
   (`DELETE` on the token, or `POST /api/accounts/.../keys` flow per
   `docs/USA3_DEV_DEPLOY.md`) if the dev instance should not keep standing
   credentials for `soak-agent-a`/`soak-agent-b` around.

## What this harness will never do against usa3

- It will not touch the `piazza-deploy` container or any production
  instance.
- It will not create or modify any NPS/NPC mapping.
- It will not attempt the root-password reset itself — that stays in
  `docs/USA3_DEV_DEPLOY.md` on PR #581.
