# Review record for PR #647 and PR #649 (GitHub shows 0 reviews and 0 comments on both)

The reviews were run in the author's Claude Code session with the `code-review` skill (medium) as a forked subagent. They are **not** GitHub reviews, they are **not independent of the author's tooling**, and neither covered the exact head that was merged.

| PR | reviewed content | reviewed head (by time) | merged head | change after the review |
|---|---|---|---|---|
| #647 | `gh pr diff 647` | `ef3fad0` (PR head until 23:17:28Z) | `bcef97a` | README only: disclosure of the findings |
| #649 | `gh pr diff 649` | `3625316` (PR head from 07:22:07Z; review ran 07:22:13Z-07:23:38Z) | `6bc9d6d` (07:25:00Z) | 8 files, +31/-10: `shard.py`, `stage_c/{agent_c.py,queue_c0b.sh,run_c0.py}`, `verdicts_a6.py`, one test, review notes in `A6_RESULTS.md` and `stage_c/c0b/README.md` |

The subagent transcripts do not print a commit SHA (they read `gh pr diff`); the reviewed head is inferred from the transcript timestamps against the push times above. Transcripts (local, outside git): `~/.claude-school/projects/-home-pding-projects-mansio-v1-scale/cc7d9e27-2891-48d7-8378-93848b860e3d/subagents/agent-a5395fbb9bfc8b63f.jsonl` (#647) and `.../agent-a0d000027669df24a.jsonl` (#649). Their final reports are summarized below.

## Findings and dispositions
- **#647 (9 findings):** crash reclaim loss, `Cell.id` collision, Stage B empty ack, Stage B arm runner without `finally`, and five minor items. Disclosed in the README before merge; fixes landed in #649 (reclaim log, `Cell.id`) and later code (`agent_c.py`, `run_arm_c.py` for the Stage C agent). The Stage B agent and arm runner themselves were not changed (not reused).
- **#649 (8 findings):** (important) repair call after an anomalous 200; anomaly halt counted cumulatively; queue script continued after abnormal A6/probe end. (minor) claim-log path derivation; reclaim pairs not restricted to lease expiries; `history_independent` with a missing ceiling; `-C` id stripping in the verdict loader; 429 handling in `run_c0.py`. All except the reclaim-pair concern were fixed in `6bc9d6d`; for that one, the A6 data were checked instead (the shard workload never releases tasks, 24 fault cells, smallest median reclaim delay 0.07 s).

## What was verified for the post-review delta (author check, not independent)
`pytest research/v1_scale/tests` (28 tests) passed; `verdicts_a6.py` regenerated an output with content identical to the committed `a6_verdicts.json`; `ruff` clean apart from the known `stage_b/agent.py` F841.

## Remaining gap
No independent review of the exact merged heads (`bcef97a`, `6bc9d6d`) exists. The A6 results do not depend on that gap for correctness of the numbers: `verify_a6_independent.py` (a second implementation written by the same author, with thresholds re-typed from the same spec; some checks only read committed output) reproduces O1-O5 and the overlap sensitivity from the raw cells (`results/a6_independent_verification.txt`, 14 checks pass). The post-review changes touched `shard.py` (claim-log path) and `verdicts_a6.py` (loader) as well as Stage C and the queue script. The A6 verdicts were regenerated identically after the change, but the `shard.py` change was never run on A6 data (A6 ran from the earlier frozen `opt`/`ctrl` trees), so it is unvalidated there; the A6 numbers do not depend on it.


## Independent review of the exact heads (2026-12-23, owner-approved)
Three read-only reviewers (forked subagents, each given only the exact head) reviewed `bcef97a` (#647), `6bc9d6d` (#649) and `f8006aa` (#650). They are still agents run from the author's session, not GitHub reviews; the exact reviewed SHAs are stated in each report. Findings and dispositions:

**#647 `bcef97a`**
- (important) `raw_sha256` and `S1.dead_tasks_cells` collide on `Cell.id` for poll250 vs main cells (120 hashes for 144 cells; 6 listed dead-task cells vs 10 actual). Disclosed; A6 data are unaffected (A6 ids are unique). Left as is, noted in `ERRATA_20261223.md`.
- (important) README "worse in every seed on all four metrics at N>=128" does not hold at N=1024; NaN-as-no-difference (unregistered) decides the S3 headline at N=1024; the Stage B capacity-gate explanation ("latency inflation, not throttling") is wrong for ergo and muse-spark-open (empty replies at the 64-token cap) so Sigma=29 is a lower bound set by probe artefacts; the measured `mansio` is the pre-optimisation code (branch cut from `3bd4c64`); S1/S4 oracle checks and `verdicts.py` have no failure-injection tests; `runner.py` has no try/finally around spawned shards. All recorded in `ERRATA_20261223.md`; no result was changed.
- (nit) sandbox does not isolate `/proc` environ; ready-wait p95 for cells with unclaimed tasks understates; wall-clock ratio range rounding.

**#649 `6bc9d6d`**
- (important) O3 "not competitive" counts the host-limited N=1024 cells as "worse"; without N=1024 the 2-of-3 rule is not met at H=0/20 ms and H=20N/250 ms (it is still met at H=0/250 ms; see the corrected `ERRATA_20261223.md` item 6). Stated in `ERRATA_20261223.md`; the verdict is unchanged but must not be read as a scheduler-performance finding for N=1024.
- (important) Reasoning tokens are not priced in the ledger USD, and the promised "USD both ways" figure is missing from the C0b result files. C0b2 reports both ways from the ledger settle rows (Amendment C0b-A2 item 7).
- (nit) partial-usage 200 without `completion_tokens` charged 0 output; `_rows()` skips a torn line; `queue_c0b.sh` FIFO `read -t` does not time out without a writer (fixed in `queue_c0b2.sh` by a read-write open); overlap-sensitivity groups reduced to n=1 seeds; a false-abort window in the queue loop.

**#650 `f8006aa`**
- (important) C0b README scope/accounting errors (11 vs 12 anomalous calls in S, 45,056 vs 49,152 phantom tokens, P4 refusal inferred) - corrected in `c0b/README.md`; the "independent" label of `verify_a6_independent.py` - qualified above; the "post-review changes do not touch A6" sentence - corrected above.
- (nit) stale SHAs in `SESSION_HANDOFF_20261223.md` - corrected.
- Not verifiable by the reviewers: lambda10 state, raw archives, per-agent logs, test count.
