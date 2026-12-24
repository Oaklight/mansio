# Self-hosted Mansio engineering workload: minimal protocol (draft, not yet reviewed for budget)

Status: protocol and offline smoke-tested adapter only. No lambda10 run, no model call, no paid spend has been made with it. Any run needs a protocol/budget review first. Stage D harness is merged to main as `2bbbe3de` (PR #666); this adapter does not import it. The reuse point below (`verified_yield_per_agent_hour`) is defined in `research/v1_scale/stage_d/analyze_d.py` at that commit; conversion of adapter rows to it is `未开始`.

## Roles and isolation
- **Frozen runtime**: a pinned Mansio source tree (commit + `runtime_guard.src_tree_hash`) runs the queue. It is read-only and never a candidate worktree. `assert_frozen_runtime` fails on a hash change or when a target worktree overlaps the runtime.
- **Target**: the code under improvement, in one isolated worktree per task (`TaskSpec.worktree`, `base_sha`, `allowed_paths`). Candidate code is imported only inside its own measurement process, never in the coordinator (A7 lesson: the v1_scale runner resets shard `PYTHONPATH`, so each arm needs its own tree and recorded head/src hash).
- **Independent baseline arm**: same graph, executor interface, validator and ledger, no Mansio queue (`run_baseline`). Same budget cap, run in the same session, interleaved with the Mansio arm.

## Task and evidence handoff
- Tasks are declared in a graph (`protocol.load_graph`): id, `requires`, worktree, base SHA, allowed paths, acceptance.
- Messages carry pointers only. Ack happens after the oracle accepts the evidence at the exact head (fence/lease/ack contract of the queue is unchanged).
- Oracle tiers (`oracle.py`): T1 recompute raw-data hashes against a manifest; T2 independent review record naming exactly this head with PASS; T3 CI success at this head. A mismatch at any tier is invalid. Agents never certify themselves.
- Invalid attempts are released for retry (bounded) and recorded `valid=false`; a task that exhausts retries is acked as failed and its dependants are skipped.

## Ledger and score
- `ledger.py`: append-only JSONL, one row per attempt: timestamp, arm, task, head SHA, valid, score, cost. `best_valid_curve(arm)` gives timestamped best-valid score vs cumulative cost; only valid rows move it.
- Verified throughput follows scale's definition (`verified_yield_per_agent_hour`: oracle-accepted new results by content hash / agent-hours; acked is reported separately). Adapter rows can be converted to that format; the conversion is not implemented yet (`未开始`).

## Shared lambda10 slot
- Formal runs go only through `/var/tmp/pding/a7/slot.sh <tag> -- <cmd>` (a7.lock then the gateway team's disk.lock). The adapter does not take locks itself and does not start runs. The executor of a task that needs lambda10 submits through slot.sh.
- pding-x1 runs only the offline smoke tests (`tests/test_self_hosted_adapter.py`).

## Claims and limits
- Observational archive of existing A7 work (`research/a7_perf/ARCHIVE.md`) is not evidence that Mansio coordinated that work: it was coordinated through tmux sessions.
- A prospective run is needed for any claim about Mansio-coordinated engineering. R1 (recursive self-improvement) is conditional on a validated improvement under the preregistered criteria; no RSI claim is made.
- No exactly-once claim. Free/paid model use is out of scope until budget review.
