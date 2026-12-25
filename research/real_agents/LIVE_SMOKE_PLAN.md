# Live real-agent smoke plan (eligible; A7 allocation required)

Status 2026-12-25: offline implementation/readiness only; **no live model call has been made by this track**. Owner
directive recorded in #693/#723 prospectively supersedes fee/rate certification and commercial budget approval. Do not
write rates or secrets into the repo and do not alter historical evidence or verdicts. Native unpriced scientific mode
is provided by merged PR #729 (`0c42360e8dfd38e6cc8d18d507b4ea33eb97cabc`). This plan still requires an **explicit
exclusive Core A7 allocation**; eligibility is not a launch authorization.


## First-window outcome and key provisioning (2026-12-25)

Window `real-agents-smoke-8272a4aa` stopped at `2026-12-25T21:22:17Z` with rc=1 **before any model call** because
neither `ROSETTA_API_KEY` nor `MANSIO_ROSETTA_API_KEY` was provisioned. This is an operator provisioning blocker, not
a model/provider result. Evidence is preserved under
`/var/tmp/pding/real-agents/out/real-agents-smoke-8272a4aa/`; do not retry that window or overwrite its output.

The sanctioned mechanism documented in `docs/research/SNUGPY_P1_PROTOCOL_20261223.md` and
`research/v1_scale/stage_c/queue_c0b2.sh` is operator-held input over `ssh -T` stdin into a mode-600, one-shot FIFO
on lambda10 (for example `/dev/shm/pding-real-agents-w2-key.fifo`). The wrapper reads one line with a bounded timeout,
exports it only as `MANSIO_ROSETTA_API_KEY` in the child process environment, unsets the shell variable, and removes
the FIFO. The key must never appear in command arguments, repository files, output metadata, or logs. No agent-readable
key path is currently sanctioned; coordinators must not hunt for secret files. A future w2 launch remains held until
the operator explicitly confirms provisioning and Core explicitly allocates a non-overlapping A7 window.

All launch commands must use `/homes/pding/ml_lab/envs/pyco/bin/python3.12`, not lambda10's default Python 3.10.
A future request must use a fresh tag such as `real-agents-smoke-8272a4aa-w2`, a fresh output root such as
`/var/tmp/pding/real-agents/out/real-agents-smoke-8272a4aa-w2`, fresh health/smoke ledger paths, and fresh scratch.
The failed w1 root must remain unchanged. N3A and later Core windows take priority; no concurrent live run is allowed.

## Fixed scientific gates

- Host lambda10 only, through the Core-assigned A7 slot; x1 is offline. No concurrent live run or duplicate output.
- Model exactly `mansio/nemochonk-flash`; no fallback. Excluded models remain excluded. `MANSIO_STAGE_D_APPROVAL=1`
  must come from the assigned window.
- Omit `--price-file`, `--estimated-rates`, and `--preload-usd`. Expect `usd_basis='unpriced_scientific'`, no price
  path/hash, `ledger.unpriced=true`, and `ledger.usd_budget_enforced=false`. Never invent a zero-rate file.
- Health probe: exactly 6 sequential calls, positive token caps, wall cap 900 s, provider backoff, stop on transport/
  5xx/error burst/token cap. Smoke: 4 identities in one shard, `--limit 2`, `--max-calls 200`, token caps
  60000 input / 20000 output, per-call token cap 2048, max 6 turns, wall cap 900 s, positive backoff.
- Preserve complete call/token/reasoning/latency/status/wall metrics and provider usage. Stop on any provider error,
  empty/anomalous response, cap, identity error, empty/duplicate ACK, key leak, or postcheck failure. A stopped run is
  reported as stopped, never as a pass or capacity result.

## 1. Health probe (only inside the allocated window)

Use a clean detached worktree at the merged launch head recorded by the coordinator. `SHA`, `TREE`, and `OUT` below
must be replaced with that exact head and fresh paths; do not reuse old smoke pins that lack native unpriced mode.

```bash
SHA=0123456789abcdef0123456789abcdef01234567  # replace with merged launch head
BASE=/var/tmp/pding/mansio-base-4bed0dd4
TREE=/var/tmp/pding/real-agents-unpriced-$SHA
OUT=/var/tmp/pding/real-agents/out/health-$SHA-window1
git -C "$BASE" worktree add --detach "$TREE" "$SHA"
test "$(git -C "$TREE" rev-parse HEAD)" = "$SHA"
test -z "$(git -C "$TREE" status --porcelain)"
test ! -e "$OUT" && mkdir -p "$OUT"
git -C "$TREE" rev-parse HEAD > "$OUT/SOURCE_SHA"
cd "$TREE"
PYTHONPATH=src:. MANSIO_STAGE_D_APPROVAL=1 /homes/pding/ml_lab/envs/pyco/bin/python3.12 -m research.real_agents.health_probe \
  --models mansio/nemochonk-flash --calls 6 --out "$OUT/result.json" --ledger "$OUT/ledger.jsonl" \
  --max-in-tokens 20000 --max-out-tokens 20000 --wall-cap-s 900 --backoff-s 0.25
python -I - "$OUT/result.json" <<'PY'
import json
import sys
with open(sys.argv[1]) as f:
    r = json.load(f)
assert r["passed"] is True and r["halt"] is None
assert r["models"] == ["mansio/nemochonk-flash"]
assert r["calls"] == r["clean_calls"] == r["requested_calls"] == 6
assert r["usd_basis"] == "unpriced_scientific"
m = r["scientific_metrics"]
assert m["metrics_complete"] and m["unpriced"] and not m["usd_budget_enforced"]
assert m["calls"] == 6 and m["tokens_in"] > 0 and m["tokens_out"] > 0
PY
```

Any nonzero exit/assertion stops the sequence. Do not retry in the same window or fall back. Preserve result, ledger,
and `SOURCE_SHA` unmodified, including failures.

## 2. Four-identity smoke (only after a clean health probe)

Use another fresh output root and the same exact launch head:

```bash
OUT=/var/tmp/pding/real-agents/out/smoke-$SHA-window1
test ! -e "$OUT" && mkdir -p "$OUT"
git -C "$TREE" rev-parse HEAD > "$OUT/SOURCE_SHA"
cd "$TREE"
PYTHONPATH=src:. MANSIO_STAGE_D_APPROVAL=1 /homes/pding/ml_lab/envs/pyco/bin/python3.12 -m research.real_agents.run --group 4 \
  --label smoke-$SHA --out "$OUT" --models mansio/nemochonk-flash \
  --topology intra --k 6 --agents 4 --limit 2 --max-calls 200 --cap 0 \
  --wall-cap 900 --max-in-tokens 60000 --max-out-tokens 20000 --max-tokens 2048 --max-turns 6 \
  --backoff-s 0.25 --poll-s 0.05 --est-call-s 30 --ledger "$OUT/ledger.jsonl" \
  --scratch /dev/shm/real-agents-smoke-$SHA --cores 36-47 --nice 19
```

No `--price-file` is supplied. Four identities share one shard with limit 2, so identities exceed in-flight requests.
Do not scale to N=16/32/64 without a new clean result and explicit A7 allocation.

## Pass/evidence

Pass only if the process exits zero, `smoke-$SHA.real_agents.postcheck.json` has `"passed": true`, all generated units
are closed with positive oracle-verified work, call count is within the scientific cap, ledger/call/token/status metrics
reconcile, there are 0 identity errors and 0 empty/duplicate ACKs, and no key leak is found. Preserve raw agent and
controller logs, queue/result JSON, ledger, call-budget file, `errors.jsonl`, `halt.flag`, checkpoint events, and
`SOURCE_SHA` unmodified in `$OUT`, including failed/halted runs. Label the result request-limited, single-shard,
native-unpriced scientific smoke—not capacity, model-quality, or production-readiness evidence.

## Slot request

After the focused PR merges and offline readiness is green, send Core/coordinators: merged head, this plan, proposed
tag `real-agents-smoke-<sha>`, estimated **15 minutes** total (6-call health probe plus four-identity smoke), output
root `/var/tmp/pding/real-agents/out/`, model `mansio/nemochonk-flash`, limit 2, and the caps above. **Do not launch
until Core replies with the explicit exclusive slot allocation.**
