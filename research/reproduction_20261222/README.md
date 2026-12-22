# Bounded post-merge reproduction — 2026-12-22

This directory records a bounded, matched-parameter reproduction of two
existing studies after #628 merged.  It adds no new coordination mechanism or
architectural claim; it re-runs the existing #628 live model-worker recovery
runner and the existing #626 cross-host PostgreSQL/TCP-cut study with the same
predeclared parameters and preserves raw outputs plus hashes.

## Scope and limits

- **Live model recovery:** local single-host (`pding-x1`) reproduction on
  merged main `9479dde`, using `research/background_swarm/model_recovery_experiment.py`
  with the same predeclared task, seed, lease, and model limits as
  `results/model_recovery_live/`.
- **Multi-host coordination:** live two-host study on `oaklight.monolith`
  (PostgreSQL server container; no PG client) and `oaklight.buttercup` (all
  PostgreSQL clients + TCP proxy) using #626 branch head `7e06b41` (merged to
  main by `ead4139`), same seeds, lease ranges, server-clock synchronization,
  image, hosts, and fault scenarios as the committed #626 study.
- Both runs are bounded **n=1** reproductions.  The live model run is
  nondeterministic (tokens/cost/wall/artifact content differ); this is not a
  performance comparison.  No distributed consensus, network partition,
  failover, replication, split-brain, NFS SQLite WAL, or production guarantee
  is claimed; the multi-host run is the bounded shared-PostgreSQL contract
  subset only.

## Live model-worker SIGKILL recovery reproduction

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m \
  research.background_swarm.model_recovery_experiment \
  --outdir /tmp/mansio-bg-swarm-adapter-recovery-repro-20261222 \
  --task-file research/background_swarm/MODEL_RECOVERY_TASK.md \
  --lease-ms 180000 --timeout 600 --model sonnet --model-max-turns 8 \
  --max-budget-usd 0.8 --call-timeout-s 180 --parse-retries 2 --seed 20261221
```

Result: `ok=true`, 10 events, same event breakdown as `model_recovery_live`
(1 enqueue, 2 claims, 1 release, 1 model_call, 1 renew, 1 artifact_publish,
1 ACK, 2 message_sends), 0 error/stale events, raw output root mode 0700 /
files 0600.  Killed in-flight `claude -p` child observed; SIGKILL worker
process group `returncode=-9`; claim 1 attempt 1 / fence 1 / rev 2; lease
expiry wait 181.377 s (original 181.438 s); reclaim attempt 2 / fence 2 /
rev 4 by fresh agent-2; model wall 144.602 s, 27,015 tokens, $0.168975
(original 78.607 s, 32,848 tokens, $0.198480); artifact digest
`sha256:f2f164addbbdbccd741d47dcfe28d0c1f836a06926a418824c4b26fa08800831`;
single ACK rev 6 / fence 2 / attempt 2; killed-attempt cost/tokens remain
`unknown` (null, not zero).  Source clean `9479dde` at start/end.  Files:
`background_swarm/model_recovery_live_reproduction/`.

## Multi-host PostgreSQL/TCP-cut reproduction (Monolith / Buttercup)

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m \
  research.backend_contract.run_replay_study \
  --out /tmp/mansio-replay-repro-20261222b.json \
  --host-a oaklight.monolith --host-a-ip 192.168.99.1 \
  --host-b oaklight.buttercup --host-b-ip 192.168.99.2 \
  --pg-port 55433 --proxy-port 55440 \
  --seeds 20261230,20261231,20270101
```

Result: `all_ok=true`, 7/7 scenarios, 6/6 SIGKILL commit-before-kill markers,
3/3 TCP-cut rounds, same seeds/leases/image digest/server+client host roles as
the committed `replay_fault_study.json`; cleanup `container_absent=true`,
both work roots absent; `password_recorded=false`; both remote checkouts
clean at `7e06b41`.  Race winners differ due concurrency (original
`["renew","ack_with_messages","ack_with_messages"]`; reproduction
`["ack_with_messages","renew","renew"]`), while all rounds satisfy the
exactly-one-winner and fencing validators.  Setup durations were 23.11 s vs
12.80 s (SSH/VPN handshake timing); race synchronization remains PostgreSQL
server-clock +4000 ms and leases are unchanged.  Files:
`backend_contract/replay_fault_study_reproduction.json` and structured
`comparison.json`.

**Negative setup evidence preserved:** the first attempt failed before any
scenario because both SSH connections timed out (`all_ok=false`, 0/7
scenarios, cleanup still passed); raw artifact is preserved as
`backend_contract/replay_fault_study_reproduction_attempt1_ssh_timeout.json`.
The retry succeeded after hosts became reachable; the failed attempt was not
discarded or rewritten.

All committed files are covered by `SHA256SUMS` in this directory.
