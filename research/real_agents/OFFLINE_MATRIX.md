# Offline real-agent matrix and evidence definitions

Status 2026-12-25: dry/fake-transport harness mechanics only. No live model, probe, smoke, capacity, model-quality, or
recursive-self-improvement claim. Live pins remain smoke `ea6d5a928d09cec0bdbd2e70035bca7d007abd9b` and probe
`e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f`; the owner hold and verified-price-file prerequisite are unchanged.

## Shared dimensions

- **N**: configured logical identities (`--agents`), not the number that performed work.
- **G**: identities per OS process (`--group`); expected shards are `ceil(N/G)`.
- **L**: cross-process model-call cap (`--limit`), independent of N and G.
- **M/K**: project count/package graph size. Workload must be reported with N; a large N with four units is mostly idle.
- **active_identities**: identities with at least one claim event.
- **productive_identities**: identities with an acknowledged, non-duplicate verified verdict. This is not per-agent yield.
- **productive work**: at least one oracle-verified unit and one recorded model call. Scripted dry source is reference
  output, so this validates plumbing only, never model quality.

## Topology and heterogeneity definitions

- **intra**: one project DAG and a shared agent pool.
- **inter**: M independent project DAGs and a shared pool; expected inter-project dependency edges are zero.
- **mixed**: Stage D `hybrid` with `--release-edges`, adding cross-project/platform/system dependencies. Pool mode is
  reported separately as `overlapping` or `disjoint`; mixed does not imply either pool mode.
- **heterogeneous (current limited meaning)**: more than one exact model ID assigned round-robin and observed in
  `agent_start`/`call` events. The dry transport does not yet model per-model latency, failures, quality, roles,
  capabilities, prompts, or tool sets. Do not label this provider heterogeneity or heterogeneous collaboration quality.

These definitions use the existing Stage D `run_start.topology`, `pool_mode`, `release_edges`, `allowed`, `units`,
`edges`, and agent `model` fields; no parallel schema is introduced.

## Recovery and optimization limits

- A shard SIGKILL fault domain includes every identity in that OS process. Faults carry task, agent, queue `attempt`,
  `fence`, and shard. Recovery matching uses attempt/fence, not cross-process timestamp order. Only the intentional
  recorded SIGKILL is accepted by postcheck; shutdown SIGKILL remains a failure.
- Versioned atomic checkpoints preserve writable files, transcript, protocol-error count, turn, and public-test
  count after each turn. Fingerprints include task/spec/attempt and accepted-content hashes. Close is claim-fenced
  and happens only after ACK/release; stale workers cannot delete a newer claimant's state. A reclaim makes one
  bounded model-contact call without executing its tool, atomically adopts the old claim's checkpoint, then continues
  at the next turn (or verifies an already-submitted workspace). Lease expiry remains
  distinct from crash recovery.
- Offline subprocess tests cover one SIGKILL/checkpoint-resume and SIGSTOP/SIGCONT with unchanged shard PIDs.
  There is no multi-crash campaign, cross-machine checkpoint transfer, checkpointing during an individual model
  call/tool/oracle invocation, or guaranteed exactly-once side effect. A crash before the first completed turn has
  no checkpoint and starts fresh. Pause durations must fit lease/deadline budgets.
- `research.self_hosted.optimization` provides bounded deterministic executor retries, exact-head validation,
  task-completion versus unique-content accounting, measured durations, and equal-token/time comparisons. Duplicate
  content may complete an oracle-valid task but cannot increase unique verified yield or the best-valid curve.
  It is not an autonomous optimization loop or evidence of self-improvement.
