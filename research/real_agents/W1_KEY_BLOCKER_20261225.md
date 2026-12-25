# W1 operator-key blocker (2026-12-25)

- Slot tag: `real-agents-smoke-8272a4aa`; launched by Core at `2026-12-25T21:22:17Z`.
- Result: rc=1 in `research.real_agents.health_probe` before any model call:
  `ROSETTA_API_KEY missing or invalid (value not shown)`.
- Evidence: `/var/tmp/pding/real-agents/out/real-agents-smoke-8272a4aa/window.log` and pin files. No result or ledger
  was produced. Preserve this root unchanged; no same-window retry.
- Cause: operator key was not provisioned in the launch environment. This is not a provider response, model-quality
  result, or runner correctness verdict.
- Additional correction: use `/homes/pding/ml_lab/envs/pyco/bin/python3.12`; lambda10's default `python` is 3.10 and
  the repository requires Python >=3.11.

## Required provisioning

The sanctioned prior mechanism is an operator-held key supplied over `ssh -T` stdin to a one-shot mode-600 FIFO on
lambda10. The launch wrapper reads one line with a bounded timeout, exports `MANSIO_ROSETTA_API_KEY` only in the child
process environment, unsets the shell variable, and removes the FIFO. See
`docs/research/SNUGPY_P1_PROTOCOL_20261223.md` and `research/v1_scale/stage_c/queue_c0b2.sh`.

No key may appear in arguments, repo files, logs, output metadata, or chat. No agent-readable key source is currently
sanctioned; do not search for one. Core/coordinators confirmed all their local and lambda10 shell variables are unset.

## W2 hold

A future `real-agents-smoke-8272a4aa-w2` requires all of the following:

1. Operator explicitly confirms key provisioning through the stdin/FIFO mechanism (or another explicitly sanctioned
   env-only mechanism); agents must not request the key in chat.
2. Core explicitly allocates a fresh exclusive A7 window after N3A/other Core windows; no overlap.
3. Fresh output `/var/tmp/pding/real-agents/out/real-agents-smoke-8272a4aa-w2`, fresh health/smoke ledgers, and fresh
   `/dev/shm/real-agents-smoke-8272a4aa-w2` scratch. Never reuse or clobber w1 artifacts.
4. Same merged head and scientific gates unless a new reviewed pin is supplied; `pyco python3.12`, flash only,
   no fallback, no price flags, positive token/call/time/backoff caps, complete raw metrics.

Until all four hold, **do not queue or launch w2**.
