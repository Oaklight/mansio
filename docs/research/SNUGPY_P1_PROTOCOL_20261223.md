# SnugPy flagship — P1 free-model pilot: matrix, budgets, gates, operating procedure (2026-12-23)

Status: design and offline-tested code `已完成` (dry runs only); no P1 cell has run, no model call has been made, nothing here is
`已验证` on lambda10. Frozen with this commit: `snugpy/p1_matrix.py` (its sha256 goes into every cell manifest). Any change after
the first P1 cell needs an amendment and a new label. This extends `SNUGPY_FLAGSHIP_PROTOCOL.md` section 10 and
`SNUGPY_AMENDMENT1_20261223.md`; it changes no verdict definition.

## 1. What is new in this phase
- **Process-per-agent live mode** (`snugpy/live_agent.py`, `run_snugpy.Cfg(agent_mode="process")`): each agent is one OS process
  and one persistent identity. It claims `explore` tasks from the shared Mansio queue (SQLite WAL, own fence), runs multi-turn
  tool loops (`list`, `read_file`, `read_evidence`, `write_patch`, `propose`, `submit`), shares positive and negative evidence
  through the evidence store and claim registry (arm rules A1-A4 unchanged), and acks its own result. A failed model call
  releases the task (never an empty ack). `Cfg.memory` (off by default) lets an identity carry a short outcome memory across its
  own tasks; it is reported as a separate option, not mixed into the arms.
- **Governed model path**: Governor ledger (zero-rate free routes only; a route with a non-zero price is refused), exact route ids
  from an allow-list, cross-process in-flight limiter (FileSlots) with **at most 2 requests in flight over all agents**, a 429/5xx/any
  non-200 burst halt (3 within 60 s -> `halt.flag`, all agents stop), anomaly halt (3 consecutive or 8 total 200s without usage).
  No fallback between routes: a failing call fails.
- **Launcher** `snugpy/protocol/p1_launch.sh` (lambda10 only; `MANSIO_STAGE_D_APPROVAL=1`; key through a mode-600 FIFO; pinned Mansio
  runtime SHA; persistent baseline-ref step; session-wide cleanup; `/dev/shm` cap watcher).
- **Runner** `snugpy/run_p1.py` (one cell per call, never into an existing directory; manifest written before the run),
  **report** `snugpy/p1_report.py`, **matrix and gates** `snugpy/p1_matrix.py`.

## 2. Matrix
Topology `intra` only (no hybrid/mixed in phase 1). Arms: A1 single context-managed agent, A2 independent parallel (private
evidence, one final merge), A3 shared Mansio (evidence store, claim registry, dynamic spawn), A4 A3 without negative evidence.
Agents 1/4/8; difficulty D0/D1/D2 (families, counted dimensions and finalists in `p1_matrix.DIFFICULTY`). A1 exists only at 1 agent
and is the matched baseline for the 4/8-agent cells: 30 cells in total (`p1_matrix.cells()`), run in the order 1, 4, 8 agents,
D0 first. Seeds: one mandatory (11); a second (12) only if the first shows usable variance. Routes: `mansio/nemochonk-flash`
(homogeneous baseline), `mansio/ergo` (secondary, needs a clean re-probe first: it answered 503 3/3 earlier), `mansio/nemochonk-nano`
(auxiliary/independent capability control only). Refused: `inkling-2-small`, `muse-spark-open`, `subq-savant-1.4-free`, anything not
on the allow-list.

## 3. Budgets (per cell; `p1_matrix.CELL`)
| | 1 agent | 4 agents | 8 agents |
|---|---|---|---|
| explore wall cap | 5400 s | 5400 s | 5400 s |
| max explore tasks | 24 | 48 | 72 |
| request cap (design bound) | 400 | 800 | 1200 |
Common: token budget 4 000 000 (in+out), drain 1800 s, 6 turns per task, 3 oracle workers, finalists D0/D1 1, D2 2, in-flight
limit 2, paid cap 0 USD. T4 (full regression + held-out) takes the phase lock exclusively (SMT siblings: timing cores 12-15 share
physical cores with build cores 36-39), so finalists run serially after the drain.
**Comparisons.** *Equal wall:* hypervolume at the smallest wall time reached among the arms of one (difficulty, agents, seed) group.
*Equal budget:* hypervolume at the smallest common value of tokens, and separately of oracle seconds. Both come from cutting the
same event log (`p1_report`). Fixed-wall and fixed-budget are reported side by side, never merged.

## 4. Readouts
Primary: Pareto frontier of eligible candidates (size, startup, RSS minimised, throughput as a fourth dominance dimension),
hypervolume against baseline-ref over wall / tokens / oracle seconds, **verified yield** (finalists that pass T4 with held-out
confirmation per agent-hour; "acknowledged" is reported separately and is never "verified"), duplicate exploration, claim denials,
oracle queue wait, dev-overfit rate, false-reject audit rate, oracle queue as the bottleneck. No composite: the 30/25/35/10 mapping
is `未确认`, so Pareto is primary and no weighted number is computed until the owner supplies the mapping in an amendment.
A null result (no frontier extension in any arm) is valid and reported.

## 5. Pre-registered gates for 16/32/128 (G1-G10 in `p1_matrix.GATES`)
P1 passes only if all hold: G1 baseline reproduced (every job's patch record equals the P0 pin), G2 noise floor present with startup
control half-width <= 10% of baseline startup, G3 no lost tasks and no empty acks, G4 frozen base unchanged and every agent reported the pinned `mansio_v1` path and HEAD, G5 no held-out leakage
(scan of events, agent output, ledger and evidence store after each cell, plus each rendered prompt: prompts are NOT stored as text,
they are logged as sha256 + length + held-out-term hit count and a prompt with a hit is never sent), G6 host isolation (operator
evidence file whose CONTENT is validated: host lambda10, ISO start/end, build cores 36-47, timing cores 12-15, no forbidden core
touched, no build concurrent with timing, A7 block state idle or cores 0-11 only; the report fails closed without it),
G7 complete token/request accounting (ledger settles == model calls), G8 observed in-flight <= 2 and at most one burst-halted
cell, G9 per (arm, difficulty) family at least 5 completed T2 audits (fewer = insufficient evidence = not passed), false-reject audit
rate <= 10% and no infra error leaked into negative evidence, G10 in every A3 cell with >= 4 agents
at least 3 agents had proposals reach the oracle. A null scientific result does not fail P1 and does not unlock scale by itself:
16/32/128 also need a gateway-capacity agreement for the request limiter and the A7 lane coordination. Free-model pilots are not
capacity evidence.

## 6. Operating procedure (lambda10 only; nothing below has been run)
1. Deploy the reviewed head to `$ROOT/code`; deploy a clean checkout of Mansio main at the pinned SHA (proposal `70d87804`, no v3
   write-admission) to a separate directory outside `/var/tmp/pding/mansio-v1-scale` and A7's; `P1_STEP=baseline` first (no key, no
   model call; compares the patched `profiles.toml` hash with the P0 pin).
2. `P1_STEP=cells P1_CELLS="A1:1:D0 ..." MANSIO_SHA=<sha> MANSIO_REPO=<dir>` in the background (`nohup`, output to a log file);
   the script prints `WAITING_FOR_KEY`; the operator pipes the single variable `ROSETTA_API_KEY` from the env file over `ssh -T`
   stdin into `$RUN/.keyfifo`. The key is never in an argument list, file or log. `ROSETTA_CONNECT_TO=127.0.0.1:18443`.
3. Announce the start and the finalist timing windows to the A7 coordinator before they begin (CPUs 12-15, <= 30 min each, A7 holds
   new jobs); A7 otherwise runs on CPUs 0-11. Stop at the first halted cell. Never run two launchers.
4. Reserve the exact run id and use a SID-handoff/start-gate wrapper around `setsid -w` so the actual new-session ID is written from inside the session and the launcher waits before executing work. Do not assume the background `$!` is the SID when `setsid` forks. Start the sampler **outside** that target session and before releasing the start gate, with `P1_RUNID`, the actual `P1_SID`, and a new `P1_SAMPLER_OUT` JSONL path. It follows the whole session until the leader and every live worker exit; window expiry or a remaining worker is an error.
5. After session exit, obtain the A7 coordinator's attestation covering the whole sampler window, then run `python3 research/v1_scale/snugpy/protocol/isolation_sampler.py analyze --run-id <exact-id> --sid <exact-sid> --sampler-log <jsonl> --a7-attestation <json> --output <new-json>`. The attestation is an external coordinator record, not self-certification, with `run_id`, `host`, `started`, `ended`, `state` (`idle` or `running_cores_0-11_only`), and `source`. The analyzer fails closed on wrong/unobserved worker affinities, unknown processes, build/timing overlap, missing/deleted/reordered samples, incomplete records, identity/window mismatches, or missing/contradictory A7 attestation.
6. Generate a new-run report only through `python -m research.v1_scale.snugpy.protocol.isolation_report --runs-dir <exact-run-dir> --heldout-record <P0-record> --evidence <new-json> --sampler-log <jsonl> --a7-attestation <json> --run-id <exact-id> --sid <exact-sid> --output <new-report>`. This unpinned wrapper recomputes the analysis, requires valid/complete evidence and exact run/SID, and verifies both input hashes and the analyzer hash. Direct `p1_report` or a hand-written eight-key JSON is not a valid new-run G6 path; the frozen matrix and adapter remain unchanged.

### Amendment 9 — owner-authorized unpriced scientific launch (offline implementation)
See `SNUGPY_AMENDMENT9_20261225.md`. New runs use `p1d-…` and matrix SHA-256 `c1a9491b1aa8364cf3369e86a1e395de1a3cb5b064adcc14fd0a3799146d2c2b`. No rate file is read/created/required; manifests forbid price path/hash and carry `unpriced=true`, `usd_basis="unpriced_scientific"`, and positive scientific call caps. Core #729/#737 unpriced Governor preserves provider usage while token/wall/oracle-time/call caps and provider backoff remain authoritative. Historical protocols/pins/evidence are unchanged. Live launch still requires operator key provisioning and an explicit Core A7 slot.

### Amendment 8 — approved prospective G9 census (offline implementation; no new run authorized)
See `SNUGPY_AMENDMENT8_20261225.md` for the complete owner-approved rule and validation boundary. New runs use top-level labels `p1c-…`, manifest protocol `p1c`, census sampling marker `census_eligible_noninfra_t2_rejections_v1`, and matrix SHA-256 `98056ac620fe34e48394773a0245a28231170779df411b769eeb1fe4e80fbcf2`. Every eligible final non-infrastructure T2 rejection receives exactly one completed non-infrastructure audit; missing/duplicate/orphaned/infra-only links fail closed and stop the launcher. The completed-non-infra-audit unit, five-audit minimum, A1 exception, <=10% false-reject rule, and all historical `p1`/`p1b` results and pins remain unchanged. The new report refuses legacy/mixed manifests rather than re-scoring them. No new cell or model call is authorized by this offline amendment.


## 7. Known limits / decisions for the owner
- Isolation sampling is polling operator evidence, not continuous proof: short-lived workers can be missed and a process calling `setsid` leaves the observed SID. Unknown same-SID processes fail closed. The analyzer validates the external attestation's fields and coverage but cannot authenticate its origin; the A7 coordinator must provide an attributable, retained source record.
- D0/D1 finalists run T4 (full CPython regression, up to 2 h worst case each). Choose finalists 1/1/2 (as set) or skip T4 for D0.
- `ergo` cells wait for a clean re-probe; if it stays at 503 the secondary route is not used (no fallback, reported).
- Prompt text is not stored (leak surface). Each prompt is logged as a hash + length + held-out-term count (amendment after the
  review of 3b1ab60); audits can match hashes, not read prompts.
- Equal-budget cuts use the smallest common budget, which can be small when one arm stops early (reported with the cut values).
- The sim universe and `FakeModel` behind the dry mode say nothing about real model quality.

## 8. Pin of the gate table (pre-registered, review of 3b1ab60)
`p1_matrix.py` holds the gate table, every threshold (`MIN_T2_AUDITS`, `NOISE_MAX_FRAC`, the 2-request cap, budgets), `noise_ok`,
`isolation_ok`, `leak_terms` and the route allow-list. Its sha256 is pinned here and in `p1_report.PINNED_MATRIX_SHA256`:

Historical `p1`/`p1b` pin: `dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed`.
Amendment-8 `p1c` pin: `98056ac620fe34e48394773a0245a28231170779df411b769eeb1fe4e80fbcf2` (historical reports use their preserved pin).
Amendment-9 `p1d` pin: `c1a9491b1aa8364cf3369e86a1e395de1a3cb5b064adcc14fd0a3799146d2c2b` (active unpriced scientific protocol).

Every cell manifest records the hash of the file it ran under. `p1_report` fails closed (`PIN_MISMATCH:p1_matrix.py`, pass = false)
if the live file or any manifest differs from the pin. A change after the first cell has run needs a protocol amendment, a new
pin and a new run label; it cannot be applied to data already collected.

**Pin revised before any P1 data (review of 498dc54).** The previous pin was `67a22a83ede82805a52f3e6c0285ed0924470e9050e8ba9f6fffbcfc9cd0ae04`.
The only change in `p1_matrix.py` is the G9 rule below. No cell has been run, no model has been called, so this revision cannot have been
influenced by data. Any later change needs a new amendment and run label.

**G9 and families that cannot reach the audit minimum (pre-registered).** Only the single-agent arm A1 (n=1: few explore tasks, few T2
failures to sample) may fall short of `MIN_T2_AUDITS` completed T2 audits. Such a family is listed in `g9_insufficient_families` as
"insufficient evidence": it is not a pass and it does not block. Every other (arm, difficulty) family must reach the minimum, at least one
family must be evaluable, every evaluable family needs a false-reject rate <= 10%, and any infra_error leaked into negative evidence
fails G9 whatever the audit count.

**Further pins (round 3).** `p1_report` fails closed (`PIN_MISMATCH:adapter_sources`) unless every manifest carries the same
`adapter_sources` hashes and they equal the live files (`snugpy/*.py`, so also `p1_report.py`, `run_p1.py`, `run_snugpy.py`,
`live_agent.py`). `p1_report.report` REQUIRES the P0 held-out record (it refuses to run without it) and scans EVERY file under each cell
directory except raw oracle tier logs (`oracle-out/**/*.log`; the oracle itself runs the held-out harness and agents never get those
logs). The launcher verifies `prefix.sha256` and `interpreter.sha256` (written at baseline-build time) at the start of every cell and
passes the interpreter hash to `run_p1`, which refuses a different interpreter and records it in the manifest.

## 9. Other hardening after the review of 3b1ab60
- API key: the launcher accepts only `^[A-Za-z0-9._-]+$` (a trailing CR is refused, value not shown); transport errors are logged by
  class name only; after each cell every output file is scanned for the key VALUE (in memory only; file names reported; a hit
  writes `SECRET_LEAK.txt`, fails G5 and the launcher stops the matrix).
- Agents inherit the launcher's `PYTHONPATH` (pinned Mansio checkout first), verify the imported `mansio_v1` path and HEAD, write
  `runtime.<aid>.json`; the controller halts a cell on a mismatch.
- Baseline step: the rebuilt interpreter is measured with the P0 measure path; `core_stripped_bytes` must equal the P0 pin;
  its sha256 is recorded.
- A timeout is retried once before it is shared as negative evidence (label `timeout:<step>|retries=1`); `infra_failed_rate` is in
  the report rows; the report has an A1-vs-n comparison at equal wall, tokens and oracle seconds.
- Launcher: `ROOT` pinned, `setsid -w`, session-leader assertion, fail-closed `summary.json` check.

## 10. Amendments
- **Amendment 2 (2026-12-24, before any P1 gate or readout was evaluated):** `docs/research/SNUGPY_AMENDMENT2_20261224.md`.
  Adapter-only fixes from the independent review of `03298f02` and the first live cell (`docs/research/SNUGPY_P1_E2E_20261224.md`):
  report integrity (recomputed checks, matrix completeness, no dry/crashed/abnormal-stop pass, committed held-out record),
  pinned T2 module list / held-out kit / held-out record in every manifest, final-phase budget covering serial T4 finalists,
  key-leak class-name errors in Stage D/lane_probe, no smoke-flag bypass of the lambda10 guard, Stage D live limit {1,2} and
  free routes only, failed transport calls logged for G7, candidate-profile member order. `p1_matrix.py` is unchanged
  (pin `dcec2b00…`). Cells after this amendment use the run label `p1b-…`; the first live cell `p1-D0-A1-n1-s11` is pilot
  evidence only (adapter pin mismatch under the fixed code, by design).
- **Amendment 3 (2026-12-24, before any P1 matrix cell):** `docs/research/SNUGPY_AMENDMENT3_20261224.md`. Adds the leak-safe
  `propose_result` event (`accepted` / `already_claimed` / `family_not_allowed` / `proposal_limit` / `t0:<fixed code>`) so a
  T0-rejected proposal can be diagnosed without storing prompts or model text. No gate, budget, arm, prompt or verdict change;
  `p1_matrix.py` unchanged.
- **Amendment 4 (2026-12-24, before any accepted proposal or gate evaluation):** `docs/research/SNUGPY_AMENDMENT4_20261224.md`.
  Prompt v2 includes T0's per-family `config_delta` allow-list (`ALLOWED_KEYS`), the F3/F4 op sets, whitelisted flag shapes and
  configure-option form, with short examples. Prompt-v1 cells (`p1-cells2`, `p1b-cells1`) are old-prompt pilot evidence only.
  No gate, threshold, budget, arm, allow-list or verdict change; `p1_matrix.py` unchanged.
- **Amendment 5 (2026-12-24, before any gate evaluation):** `docs/research/SNUGPY_AMENDMENT5_20261224.md`. The oracle
  TMPDIR becomes a short `/dev/shm/sn-<8hex>` path (the deep workspace TMPDIR made `test_re` fail with `AF_UNIX path too
  long` in the full 42-module parallel T2 dev list, reproduced with baseline-ref) and that environment error is classified
  `host:path_too_long` (infra, never negative evidence). `p1b-cells3` is pre-amendment; rerun as `p1b-cells4`.
- **Amendment 6 (2026-12-24, before any gate evaluation):** `docs/research/SNUGPY_AMENDMENT6_20261224.md`. Explore-task
  lease 120 s -> 300 s; a `PermissionError` for an expired claim on release/ack is logged (`stale_release`/`stale_ack`) and the
  agent continues instead of exiting (found live in `p1b-cells4` A2: a 502 plus a long task expired the lease). Group rerun as
  `p1b-cells5`.
- **Amendment 9 (2026-12-25, prospective unpriced scientific mode):** `docs/research/SNUGPY_AMENDMENT9_20261225.md`. New `p1d-…` label/pin, no rate files or USD gate, scientific token/call/time/wall caps and provider backoff retained. Live launch requires operator key and Core A7 allocation.
- **Amendment 8 (2026-12-25, prospective only):** `docs/research/SNUGPY_AMENDMENT8_20261225.md`. Owner-approved 100% census of eligible non-infrastructure T2 rejections for new `p1c-…` runs, new matrix pin and manifest/run-label separation, fail-closed rejection/audit linkage, and non-authorizing G10/16/32/128 readiness checks. Historical data are not re-evaluated; no live run is authorized.
- **Amendment 7 (2026-12-24, before any gate evaluation as PASS):** `docs/research/SNUGPY_AMENDMENT7_20261224.md`.
  Process-mode `agN.cfg.json` no longer carries `leak_terms` (found live: G5 false on `p1b-cells11` although every
  `prompt_leaks` was 0; the terms were in the agent-readable cfg file). The agent recomputes the same term set inside
  its own process from the committed P0 record. `leak_scan` skips only the harness-written `MANIFEST_P1.json` pin file
  (which must name held-out files to pin them) and keeps every agent-facing file in scope. Pre-amendment cells keep
  their files and are disclosed as carrying terms in cfg; post-amendment cells use new run ids.
