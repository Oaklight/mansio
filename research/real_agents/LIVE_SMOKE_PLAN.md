# Live smoke plan (not started)

Status 2026-12-24: `未开始`. No model call has been made by this track. Prerequisites below are not met yet.

## Preconditions (all required)
1. Lane agreed with scale-eval (owner of the shared free-inference budget): window, cores, `MANSIO_STAGE_D_APPROVAL` set by them.
2. Upstream healthy: last SnugPy P1 cell (`p1b-cells5`) halted on `error_burst` (502 and transport errors, 2026-12-24 ~05:54 local); a
   re-probe of `mansio/nemochonk-flash` (<= 6 calls, ledger on) must pass with no 429/5xx first.
3. Existing cap only: `--limit` 1 or 2 (run_d refuses live runs outside 1..2), zero-rate routes only (run_d refuses non-zero prices),
   no paid route, no fallback. No other live run at the same time (SnugPy takes the same budget).

## Smoke (smallest run that exercises the track)
Host lambda10, cores 36-47 only when no SnugPy build/timing runs, `nice 19`, scratch `/dev/shm/real-agents-*`, output dir named in advance:
`/var/tmp/pding/real-agents/out/smoke-<sha>`.
```
cd <tree of #667 head>; PYTHONPATH=src:. MANSIO_STAGE_D_APPROVAL=1 python -m research.real_agents.run --group 4 \
  --out /var/tmp/pding/real-agents/out/smoke-<sha> --price-file <free price file> --models mansio/nemochonk-flash \
  --topology intra --k 6 --agents 4 --limit 2 --wall-cap 900 --max-in-tokens 60000 --max-out-tokens 20000 \
  --scratch /dev/shm/real-agents-smoke --cores 36-47 --nice 19
```
4 identities in 1 shard, limit 2, so identities exceed in-flight requests. Next only if it is clean: N=16 G=8, then 32, 64.

## Pass/stop
Pass: 0 identity_error, 0 empty acks, checker `check(events, 2)` == [], every claimed task verified/failed/blocked or released, no key leak
(run_d scan), tokens complete. Stop on any 429/5xx burst (run_d halt flag), the token cap, or the wall cap. A stopped run is reported as stopped.
Raw traces (per-agent `*.agent*.jsonl`, controller log, `errors.jsonl`, `halt.flag`) are copied unmodified to the output dir and kept,
including for failed or halted runs. Result label: request-limited, tmpfs queue, free routes; not capacity evidence.
