# Review record for PR #647 and PR #649 (GitHub shows 0 reviews and 0 comments on both)

The reviews were run in the author's Claude Code session with the `code-review` skill (medium) as a forked subagent. They are **not** GitHub reviews, they are **not independent of the author's tooling**, and neither covered the exact head that was merged.

| PR | reviewed content | reviewed head (by time) | merged head | change after the review |
|---|---|---|---|---|
| #647 | `gh pr diff 647` | `ef3fad0` (PR head until 23:17:28Z) | `bcef97a` | README only: disclosure of the findings |
| #649 | `gh pr diff 649` | `3625316` (PR head from 07:22:07Z; review ran 07:22:13Z-07:23:38Z) | `6bc9d6d` (07:25:00Z) | 8 files, +31/-10: `shard.py`, `stage_c/{agent_c.py,queue_c0b.sh,run_c0.py}`, `verdicts_a6.py`, one test, two README notes |

The subagent transcripts do not print a commit SHA (they read `gh pr diff`); the reviewed head is inferred from the transcript timestamps against the push times above. Transcripts (local, outside git): `~/.claude-school/projects/-home-pding-projects-mansio-v1-scale/cc7d9e27-2891-48d7-8378-93848b860e3d/subagents/agent-a5395fbb9bfc8b63f.jsonl` (#647) and `.../agent-a0d000027669df24a.jsonl` (#649). Their final reports are summarized below.

## Findings and dispositions
- **#647 (9 findings):** crash reclaim loss, `Cell.id` collision, Stage B empty ack, Stage B arm runner without `finally`, and five minor items. Disclosed in the README before merge; fixes landed in #649 (reclaim log, `Cell.id`) and later code (`agent_c.py`, `run_arm_c.py` for the Stage C agent). The Stage B agent and arm runner themselves were not changed (not reused).
- **#649 (8 findings):** (important) repair call after an anomalous 200; anomaly halt counted cumulatively; queue script continued after abnormal A6/probe end. (minor) claim-log path derivation; reclaim pairs not restricted to lease expiries; `history_independent` with a missing ceiling; `-C` id stripping in the verdict loader; 429 handling in `run_c0.py`. All except the reclaim-pair concern were fixed in `6bc9d6d`; for that one, the A6 data were checked instead (the shard workload never releases tasks, 24 fault cells, smallest median reclaim delay 0.07 s).

## What was verified for the post-review delta (author check, not independent)
`pytest research/v1_scale/tests` (28 tests) passed; `verdicts_a6.py` regenerated an output with content identical to the committed `a6_verdicts.json`; `ruff` clean apart from the known `stage_b/agent.py` F841.

## Remaining gap
No independent review of the exact merged heads (`bcef97a`, `6bc9d6d`) exists. The A6 results do not depend on that gap for correctness of the numbers: `verify_a6_independent.py` (separate implementation) reproduces O1-O5 and the overlap sensitivity from the raw cells (`results/a6_independent_verification.txt`, 14 checks pass). The post-review code changes affect only Stage C and the queue script, not the A6 data.
