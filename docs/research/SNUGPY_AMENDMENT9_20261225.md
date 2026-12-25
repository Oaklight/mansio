# SnugPy Amendment 9 — unpriced scientific launch (2026-12-25)

Status: **owner-authorized prospective policy; offline implementation**. No live launch is authorized without operator key provisioning through the sanctioned stdin/FIFO path and an explicit Core A7 slot. Historical evidence and verdicts are unchanged. No rate file is read, created, verified, or committed; no commercial budget approval is managed.

## Protocol identity

- New run family: `p1d-…`; cell labels remain `p1-<difficulty>-<arm>-n<agents>-s<seed>`.
- Matrix SHA-256: `c1a9491b1aa8364cf3369e86a1e395de1a3cb5b064adcc14fd0a3799146d2c2b`.
- Historical `p1c` pin remains `98056ac620fe34e48394773a0245a28231170779df411b769eeb1fe4e80fbcf2`; `p1`/`p1b` pin remains `dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed`.
- Manifest protocol is `p1d`, with `unpriced=true`, `usd_basis="unpriced_scientific"`, and a positive `max_model_calls`. Price path/hash fields are forbidden. `p1c` and `p1d` reports are never mixed.

## Scientific controls retained

The merged Core #729/#737 native unpriced Governor is used directly with `prices={}` and `unpriced=True`: no model-price lookup or USD cap, while provider usage, status, cached/reasoning tokens, latency, and reserve/settle rows remain. Existing token input/output caps, wall and oracle-second budgets, route allow-list, two-request in-flight limiter, anomaly detection, and 429/5xx backoff are unchanged.

The existing matrix `max_requests` values (400/800/1200 for 1/4/8 agents) become hard cross-process model-call caps. Smaller offline topologies use the next formal tier; unsupported larger counts are refused. Every attempted call, including failures, consumes one atomic flock-protected ticket. Exhaustion releases the current task and produces normal `call_budget` stop/drain behavior; it is not a transport failure or lost task. Token/call/time metrics remain scientific evidence, not fee evidence.

Only `mansio/nemochonk-flash`, `mansio/ergo`, and `mansio/nemochonk-nano` are allowed. `inkling-2-small`, `muse-spark-open`, unknown routes, and silent fallback remain refused. No expanded paid budget is authorized.

## Evidence and readiness boundaries

Amendment 8's 100% eligible non-infrastructure T2-rejection census, completed-non-infra-audit unit, five-audit minimum, A1 exception, <=10% false-reject rule, G1-G10 gates, P0/held-out/adapter pins, and G6 isolation wrapper remain in force. `p1d` scheduling emits the same rejection/audit provenance. Historical `p1`/`p1b`/`p1c` artifacts are not re-scored or rewritten.

Reports validate manifests against their declared protocol pin, while active reports additionally require the current matrix and `p1d`. Readiness recomputes raw census/G10/run identity, applies historical rules to `p1c` and unpriced/call-cap rules to `p1d`, and always returns `launch_authorized=false`. Capacity/A7 records remain external attestations, not self-certification. Real-agent mixed/heterogeneous definitions remain separate.

The preserve-only cleanup pilot remains excluded. No cleanup artifact, rate, secret, or new live result is included in this amendment.

## Operator provisioning and slot boundary

Both coordinator and lambda10 login shells currently report the API key unset (boolean only). The sanctioned method is the operator-held value via `ssh -T` stdin into the run's mode-600 `.keyfifo`, read by shell builtin and exported only inside the launcher. No key value may appear in args, logs, or the repo. A live request is made only after boolean presence is confirmed and Core assigns an exclusive window.

Proposed first live smoke after green merge and provisioning: tag `snugpy-p1d-smoke-20261225`, fresh output `/var/tmp/pding/snugpy-flagship/runs/p1d-smoke-20261225`, one A1 n=1 D0 cell, `mansio/nemochonk-flash` only, 15-minute outer A7 bound, matrix call cap 400, existing wall/token/oracle caps, stop on first failure/non-clean result, no retries or fallback. This is a proposal, not a launch or a claim of readiness/P1 pass.
