# Stage B step 0 — capacity probe preregistration (real models via Rosetta)

Status: **FROZEN BEFORE THE PROBE RUNS** (2026-12-22). The Stage B experiments themselves
(scale ladder, continuity, parallel decomposition) are preregistered separately, *after*
this probe, because their size is gated on the capacity measured here. Nothing in this
file measures model quality.

## Scope and permissions

- Gateway: Rosetta `https://rosetta.service.oaklight.top/v1`. Credential: environment
  variable `ROSETTA_API_KEY`, read in-process, never printed, logged, written to a file or
  put in a command line. Result files contain no header values.
- Models: only the free/approved set recorded for earlier Mansio experiments:
  `inkling-2-small`, `nemochonk-nano`, `nemochonk-flash`, `ergo`, `muse-spark-open` (the first
  four hosted by the ALCF-owned endpoints named in `/v1/models` `owned_by`; no GPT, Claude
  or other paid-route model is called). `subq-savant-1.4-free` is named "free" but was never
  approved in earlier sessions and is not used without the owner's confirmation. The
  gateway exposes no price/cost fields, so `cost_usd` stays unavailable; "free" rests on the
  prior approval, not on gateway data.
- Respect for shared infrastructure: the endpoints are shared research services. The probe
  ramps slowly, stops at the first sign of throttling, and never retries a 429/5xx.

## Protocol (fixed)

Request: one chat completion, `max_tokens=64`, `temperature=0`, prompt
"Reply with the single word: ok", timeout 45 s, no retries.

Per model, in order:
1. Baseline: 3 sequential calls (c=1). `base_p50` = median latency.
2. Ramp: waves of c ∈ {2, 4, 8, 12, 16} simultaneous requests, **two waves per level** (2c
   requests), 5 s pause between waves. A level is *clean* if all 2c requests return HTTP 200
   with non-empty content and p95 latency ≤ max(3 × base_p50, 3 s) for non-reasoning models
   (≤ max(3 × base_p50, 20 s) for `muse-spark-open`).
3. Stop the model's ramp at the first non-clean level (that level is recorded) or after c=16.
   `verified_concurrency(model)` = largest clean level. Caps: ≤ 60 calls per model, ≤ 400 per
   probe run.
4. Actual overlap check: from request start/end timestamps compute the maximum number of
   simultaneously in-flight requests in each wave ("achieved") next to the requested c.
5. Aggregate test (only if the sum of per-model verified levels ≥ 32): one wave in which every
   model runs at its verified level at once; clean/non-clean by the same rule. Stop on
   non-clean; do not go beyond the sum of per-model verified levels.

Recorded per request: model, wave id, start/end (epoch), HTTP status or exception class,
latency, usage tokens, finish reason, whether `retry-after`/rate-limit header names were
present (names only). Per model: counts of 200/429/5xx/timeouts, p50/p95 latency, tokens,
verified_concurrency, achieved overlap.

## Decision rule for Stage B size (frozen)

- The largest number of *simultaneously active real agents* Stage B may launch is
  `A = min(Σ_models verified_concurrency, aggregate-test-clean level)`, rounded down to a
  value in {8, 32, 128}. If `A < 8`, Stage B scale ladder is reported **blocked** with the
  measured reason and capacity; only the small continuity/decomposition scenarios may run at
  their own (smaller) sizes.
- A scale step N is attempted only if `A ≥ N`; the ladder is 8 → 32 → 128 and each step is
  bounded by a per-step call/token cap set in the experiment preregistration.
- 1,024 real agents is *not* attempted unless `A ≥ 128` and a separate approval/plan exists.
- Capacity measured here is a point-in-time observation of a shared service, valid for the
  probe's time window only.
