# Live smoke plan (held offline)

Status 2026-12-25: `未开始`. No model call has been made by this track. Hold until the A7 owner explicitly assigns a
later window after the current no-model harness validation and scale-eval confirms the shared free-inference budget.
The smoke runtime remains pinned to merged PR #684, commit
`ea6d5a928d09cec0bdbd2e70035bca7d007abd9b`. The strict health-probe tooling is pinned separately to merged PR #688,
commit `e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f`. Do not substitute older heads or dirty trees.

## Preconditions (all required)
1. Explicit later-window assignment from the A7 owner and agreement with scale-eval: window, cores, and
   `MANSIO_STAGE_D_APPROVAL=1` supplied by them. No other live run may use the same budget.
2. The six-call health probe below exits zero and its independent JSON check passes: exactly
   `mansio/nemochonk-flash`, no 429/5xx, transport error, empty response, or anomaly. The former tooling gap is
   resolved by PR #688; the old 15-call default is not eligible for this health check.
3. An owner-verified zero-rate price file. At the 2026-12-25 offline preflight,
   `/var/tmp/pding/snugpy-flagship/free-zero-rates.json` had zero prices but was not marked `verified`; do not use it
   unless the owner has since supplied or verified it. Never self-certify the entry. Both the probe and smoke reject
   unverified or non-zero routes. No paid route, excluded model, or silent fallback.
4. Cores 36-47 only when no SnugPy build/timing run is active; `nice 19` for the smoke. x1 is offline and must not be
   used. Set `PRICE_FILE` to the owner-verified file and use fresh output paths for each assigned window.

## Health probe (only in the assigned window)
Create a detached clean worktree at the probe merge commit and record its HEAD beside the evidence:

```bash
PROBE_SHA=e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f
BASE=/var/tmp/pding/mansio-base-4bed0dd4
PROBE_TREE=/var/tmp/pding/real-agents-health-e8d5a5e
HEALTH_OUT=/var/tmp/pding/real-agents/out/health-e8d5a5e-window1
git -C "$BASE" worktree add --detach "$PROBE_TREE" "$PROBE_SHA"
test "$(git -C "$PROBE_TREE" rev-parse HEAD)" = "$PROBE_SHA"
test -z "$(git -C "$PROBE_TREE" status --porcelain)"
test ! -e "$HEALTH_OUT" && mkdir -p "$HEALTH_OUT"
git -C "$PROBE_TREE" rev-parse HEAD > "$HEALTH_OUT/SOURCE_SHA"
cd "$PROBE_TREE"
PYTHONPATH=src:. MANSIO_STAGE_D_APPROVAL=1 python -m research.v1_scale.lane_probe \
  --models mansio/nemochonk-flash --sequential-only --call-cap 6 \
  --out "$HEALTH_OUT/result.json" --ledger "$HEALTH_OUT/ledger.jsonl" --price-file "$PRICE_FILE"
python -I - "$HEALTH_OUT/result.json" <<'PY'
import json
import sys
with open(sys.argv[1]) as f:
    r = json.load(f)
assert r["passed"] is True and r["halt"] is None
assert r["models"] == ["mansio/nemochonk-flash"]
assert r["sequential_only"] is True and r["call_cap"] == 6
assert r["calls"] == len(r["records"]) == 6
assert all(x["status"] == 200 and not x["empty"] and not x["anomaly"] for x in r["records"])
PY
```

Any nonzero exit or assertion failure stops the sequence; do not retry within the same window or fall back to another
model. Preserve the result, ledger, and `SOURCE_SHA` unmodified, including after failure.

## Smoke (only after the health probe passes)
On lambda10, create a separate detached clean worktree at the pinned smoke runtime. Stage D records this HEAD in its
result provenance. `OUT` must be fresh:

```bash
SHA=ea6d5a928d09cec0bdbd2e70035bca7d007abd9b
TREE=/var/tmp/pding/real-agents-ea6d5a92
OUT=/var/tmp/pding/real-agents/out/smoke-ea6d5a92-window1
git -C "$BASE" worktree add --detach "$TREE" "$SHA"
test "$(git -C "$TREE" rev-parse HEAD)" = "$SHA"
test -z "$(git -C "$TREE" status --porcelain)"
test ! -e "$OUT" && mkdir -p "$OUT"
git -C "$TREE" rev-parse HEAD > "$OUT/SOURCE_SHA"
cd "$TREE"
PYTHONPATH=src:. MANSIO_STAGE_D_APPROVAL=1 python -m research.real_agents.run --group 4 \
  --out "$OUT" --price-file "$PRICE_FILE" --models mansio/nemochonk-flash \
  --topology intra --k 6 --agents 4 --limit 2 --wall-cap 900 --max-in-tokens 60000 --max-out-tokens 20000 \
  --scratch /dev/shm/real-agents-smoke-ea6d5a92 --cores 36-47 --nice 19
```

Four identities run in one shard with limit 2, so identities exceed in-flight requests. Do not scale to N=16 G=8,
then 32 or 64, unless this run and a new explicit lane approval are clean.

## Pass/stop
Pass only if the process exits zero, `*.real_agents.postcheck.json` has `"passed": true`, there are 0 identity errors
and 0 empty acks, `check(events, 2) == []`, every claimed task is verified/failed/blocked or released, no key leak is
found, and tokens are complete. Stop on any 429/5xx burst, transport error, token cap, wall cap, or postcheck failure;
report a stopped/failed run as such, never as a pass. Preserve raw traces, controller log, `errors.jsonl`, `halt.flag`,
`SOURCE_SHA`, and the postcheck report unmodified in `$OUT`, including for failed or halted runs. Result label:
request-limited, tmpfs queue, free route; not capacity evidence.
