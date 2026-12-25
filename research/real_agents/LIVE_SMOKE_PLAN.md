# Live smoke plan (held offline)

Status 2026-12-25: `未开始`. No model call has been made by this track. Hold until the A7 owner explicitly releases the
lambda10 lane and scale-eval confirms the shared free-inference window. The runtime is pinned to merged PR #684,
commit `ea6d5a928d09cec0bdbd2e70035bca7d007abd9b`; do not substitute an older PR head or a dirty tree.

## Preconditions (all required)
1. Explicit lane release from the A7 owner and agreement with scale-eval (owner of the shared free-inference budget):
   window, cores, and `MANSIO_STAGE_D_APPROVAL=1` supplied by them. No other live run may use the same budget.
2. Upstream healthy: a re-probe of exactly `mansio/nemochonk-flash` (at most 6 calls, ledger on) must complete with no
   429/5xx, transport error, empty response, or anomaly. **Offline tooling blocker:** `lane_probe.py` at the pinned head
   makes 15 calls per model by default and has `CALL_CAP = 60`; it is not eligible for this prerequisite until a strict
   capped sequential mode is merged and this plan is re-pinned. Do not run the existing probe as a substitute.
3. Existing cap only: `--limit` 1 or 2, exactly `mansio/nemochonk-flash`, and an owner-verified zero-rate price file.
   The current `/var/tmp/pding/snugpy-flagship/free-zero-rates.json` is zero-rate but not marked `verified`; the owner
   must supply/verify the file. No paid route, excluded model, silent fallback, or self-certified price entry.
4. Cores 36-47 only when no SnugPy build/timing run is active; `nice 19`. x1 is offline and must not be used.

## Smoke (smallest run that exercises the track)
On lambda10, create a detached clean worktree at the pinned merge commit. Stage D records this HEAD in its result
provenance. Set `PRICE_FILE` to the owner-verified zero-rate file and `OUT` to a fresh directory before running:
```
SHA=ea6d5a928d09cec0bdbd2e70035bca7d007abd9b
BASE=/var/tmp/pding/mansio-base-4bed0dd4
TREE=/var/tmp/pding/real-agents-ea6d5a92
OUT=/var/tmp/pding/real-agents/out/smoke-ea6d5a92
git -C "$BASE" worktree add --detach "$TREE" "$SHA"
test "$(git -C "$TREE" rev-parse HEAD)" = "$SHA"
test -z "$(git -C "$TREE" status --porcelain)"
test ! -e "$OUT" && mkdir -p "$OUT"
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
and the postcheck report unmodified in `$OUT`, including for failed or halted runs. Result label: request-limited,
tmpfs queue, free route; not capacity evidence.
