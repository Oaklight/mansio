# Background literature swarm experiment (Mansio v1)

Bounded executable experiment testing whether Mansio v1 can publish one
open-ended literature/open-source architecture objective and coordinate 3+
worker agents that discover/claim/decompose dependent tasks, exchange messages
and evidence artifacts, and aggregate a final report.

## What is real vs scripted

- **Real Mansio coordination:** workers use `mansio_v1.mailbox.Mailbox` (SQLite
  WAL), typed `mansio_v1.envelope.Envelope` bodies, `claim_specific` leases,
  `renew`, fenced `ack`/`ack_with_messages`, dependency-gated claims,
  `recover_expired`, and `mansio_v1.artifacts.LocalCas` content-addressed
  artifacts with reader ACLs.
- **Real worker agents:** 3 separate OS worker processes (`worker-1`,
  `worker-2`, `worker-3`), each invoking Claude Code headless CLI (`claude -p`)
  with only the Bash tool exposed (`--tools Bash --allowedTools Bash
  --permission-mode dontAsk --safe-mode --strict-mcp-config`). This is **not**
  a filesystem/OS sandbox: Bash runs with the invoking user's full shell access
  from a temp working directory; use a container/OS sandbox for untrusted
  reruns. The environment gateway mapped the requested `--model sonnet` alias
  to reported model `muse-spark-open`; this is recorded honestly in results.
  No worker is a fake or scripted response.
- **Scripted by harness/user:** only the initial objective publication by
  `coordinator` and the final audit/report assembly outside the mailbox.
- **Autonomous by workers:** objective decomposition into 7 literature tasks +
  1 synthesis task, task claiming, web/repo research via Bash curl/git,
  evidence artifact publication, messages to coordinator, and synthesis draft.
- **Not claimed:** production deployment, crash-injection recovery (not run
  live), multi-host/distributed SQLite, statistical performance comparison, or
  fully autonomous final prose (the orchestrator corrected citation paths and
  assembled `LITERATURE_REVIEW.md` after auditing worker artifacts).

## Files

- `swarm.py`: executable harness (`run` and `worker` subcommands), event
  logging, artifact export, and JSON task protocol.
- `baseline.py`: single-agent manually dispatched baseline (same objective,
  no Mansio coordination).
- `LITERATURE_REVIEW.md`: final audited review with comparison matrix,
  citations, design lessons, and gaps.
- `SELF_ORGANIZING_SWARM_REPORT.md`: experiment report (RQ3 assessment,
  true/scripted labels, task/agent/lease/fence/ACK/event/artifact summary,
  baseline comparison, failures, limits).
- `results/`: raw live run output (`run_summary.json`, `events.jsonl`,
  `raw_calls/`, `artifacts/`), manual baseline output, citation audit, and
  explicitly archived aborted attempts.
- `tests/test_background_swarm.py`: deterministic fake-adapter test proving
  dependency gating, atomic ACK+successor enqueue, renew/ACK, messages,
  LocalCas artifacts, and export.

## Task protocol

Objective task: `kind=objective`, `prompt=<objective>`. The claiming worker
returns JSON with `subtasks` (each task_id/kind/title/prompt/dependencies) and
`messages`. The harness enqueues subtasks + messages atomically with the ACK via
`Mailbox.ack_with_messages`; `task_decompose` and `message_send` events are
logged. Literature workers publish JSON evidence to `LocalCas`, enqueue
coordinator/peer messages with the artifact reference, and return optional
follow-up subtasks. Synthesis task dependencies must all be `acked` before a
worker may claim it; it resolves every dependency artifact through `LocalCas`
and returns markdown. Claims record owner/fence/revision/attempt/lease_until_ms;
renews record fence/revision/lease_until_ms; ACKs record fence/revision/
ack_revision/ack_fence/artifact_digest; model calls record requested/reported
model, usage, tokens, cost_usd, wall_ms, and raw call file path. Follow-up
subtask ids are validated for all kinds and export filenames sanitized.
`--run-dir` must be a dedicated path (refuses repo/home/root/symlink and
unmarked existing directories). Exports preserve `config` via `run_config.json`
and record the execution source in `config.run_source`.

## Reproduce (bounded live run; requires Claude CLI auth/network)

```bash
cd /home/pding/projects/mansio-v1-background-swarm
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest \
  research/background/tests/test_background_swarm.py -o addopts='' -q

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m research.background.swarm run \
  --objective "$(cat /tmp/background-objective.txt)" \
  --run-dir /tmp/mansio-background-swarm-live \
  --out-dir research/background/results \
  --agents worker-1,worker-2,worker-3 --model sonnet \
  --max-turns 18 --max-budget-usd 1.2 --call-timeout-s 300 \
  --worker-timeout-s 1200 --parent-timeout-s 1200 \
  --lease-ms 600000 --parse-retries 2

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m research.background.baseline \
  --objective "$(cat /tmp/background-objective.txt)" \
  --out-dir /tmp/mansio-background-baseline \
  --model sonnet --max-turns 30 --max-budget-usd 2.5 --call-timeout-s 420
```

## Limits

- Local single-host SQLite WAL + LocalCas only; no multi-host claim.
- No crash/fencing injection in the live run; deterministic tests cover
  dependency gating and atomic ACK+successor semantics.
- Model usage/cost are gateway-reported (`muse-spark-open` via Claude Code CLI);
  pricing is not independently verified.
- Raw prompts and model outputs are preserved without API keys; verify with
  `scripts/scan_secrets.py --deny-env ROSETTA_API_KEY` and
  `scripts/verify_research_artifacts.py`.
