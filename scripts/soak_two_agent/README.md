# 2-agent soak/E2E harness

`run.py` is a deterministic soak/E2E test against a *running* Mansio HTTP
instance, between two already-provisioned agent tokens. It is a standalone
operational script (stdlib only, no deps), not a pytest test — it runs for
minutes against real wall-clock time and a real network target, which
doesn't fit the unit/integration suites under `packages/mansio/tests/`.

It checks, in one run:

- **ordering** — publish N messages on a channel, confirm the final read
  returns them in exact publish order.
- **cursor_reconnect** — agent B consumes the channel incrementally via the
  `after` cursor (`GET /v1/query?after=<id>`) instead of re-reading from
  scratch each time; the harness asserts each incremental read returns
  exactly the new messages, no more and no fewer.
- **recovery** — partway through the run, B simulates a connectivity outage
  by skipping several reads while A keeps publishing. B then "reconnects"
  by resuming from its last cursor and must catch up with exactly the
  backlog, no loss and no duplicates.
- **dm** — a session-scoped directed DM (`dm:<a>:<b>:<session>`) from A to
  B, read back through the same incremental-cursor pattern.
- **presence** — both agents heartbeat every iteration; the harness asserts
  B can see A's latest heartbeat metadata.

## Running it

```bash
export MANSIO_API_URL=http://127.0.0.1:18742   # default shown
export MANSIO_TOKEN_A=mst-...                  # pre-minted; never echo this
export MANSIO_TOKEN_B=mst-...
python3 scripts/soak_two_agent/run.py
```

Optional:

- `MANSIO_USER_A` / `MANSIO_USER_B` — must match the `user_id` each token
  was minted for (default `soak-agent-a` / `soak-agent-b`).
- `SOAK_ITERATIONS` (default 30) / `SOAK_INTERVAL_SECONDS` (default 4) —
  30 x 4s ≈ 2 minutes; for a ~5 minute run use `SOAK_ITERATIONS=75`.

Exit code 0 and a `PASS:` line per scenario on success; exit code 1 and a
`FAILED after <n>s: ...` line naming the exact assertion that broke,
otherwise.

## What it deliberately does not do

- **It never logs in as admin and never mints a token.** `MANSIO_TOKEN_A`
  and `MANSIO_TOKEN_B` must already exist. Whoever runs this harness against
  a given instance is responsible for provisioning those tokens safely
  (e.g. via that instance's own admin panel, with the admin password kept
  out of the harness's environment).
- **It never prints or logs a token value.** Only counts, message ids,
  payload tags (`tick-<n>`, `dm-<n>`) and pass/fail lines are printed.
- It does not touch, restart, or reconfigure the target instance. It is
  read/write only through the public `/v1/*` API surface with the tokens
  it's given.

## Provisioning tokens for a target instance

This harness has no way to mint tokens itself, by design (see above). On a
target instance reachable only through someone else's admin session (e.g.
the usa3 dev instance, reachable only via SSH by a separate operator), that
operator mints the two tokens out-of-band and exports them into the shell
that runs `run.py` — they are never passed as a command-line argument and
never written to a file this script reads.
