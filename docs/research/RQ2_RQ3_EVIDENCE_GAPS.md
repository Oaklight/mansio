# RQ2/RQ3 remaining evidence-gap audit (2026-12-22)

Scope: audit of merged evidence through `main` `62f5bd7` (including #631,
#632, #633/#634) plus fixes/preregistration on branch
`research/rq3-recovery-evidence-gaps`. This document records what is still
unproven; it adds no new empirical claims and does not rerun live areas.

## RQ2 remaining gaps

| Gap | Current evidence / limitation | Actionable next step (not a claim) |
| --- | --- | --- |
| Fairness advantage (H2) not supported | `research/overlap_fairness/`, `model_overlap/`, `overlap_contention/`, `overlap_arrival_skew/`: Jain/Gini ties or CIs spanning zero; CPU overhead, mixed waits; no consistent Mansio advantage | Keep as bounded negative/mixed result; do not run further large overlapping-fairness sweeps unless a predeclared hypothesis changes |
| Real-model task realism | 2-stage arithmetic/oracle chains; network stalls observed (API p95 >5 s in arrival-skew trials); `cost_usd=null` in live overlap studies | Preregister small deterministic local tasks only if isolating a specific mechanism; record cost provenance/unknown flags |
| Scale/topology | Single-host local SQLite WAL; Lambda10 1-CPU ext4 results site-owner approval unconfirmed; no multi-host L1/L2 deployment | Do not load Lambda10 without approval; multi-host L1/L2 remains planned, not evidenced |
| Fairness metric coverage | Completion-order Jain/Gini/wait95/starvation proxies; starvation pre-completion-gap proxy caveat; 3/5 seeds, two hosts | Document metric limits; any new study needs predeclared seeds/shapes and provider-stall sensitivity |
| Backend generality | Storage-contract two-host study is core contract only; SQLite WAL is a local backend; no partition/failover/production | Separate backend contract vs topology claim; future multi-host core work only after approval |

## RQ3 remaining gaps

| Gap | Current evidence / limitation | Actionable next step |
| --- | --- | --- |
| Typed record design boundary | ADR 0002 design only; not implemented/tested | Treat as design-only; implementation requires typed stores/escalation adapters token buckets (planned) |
| Long-horizon self-hosting collaboration | Not executed at task scale; PLANNED | Requires real multi-turn agents, independent oracles, cost/token/latency accounting, isolated worktrees |
| rq3_longhorizon / rq3_dialogue | Simulated after-ACK crash (longhorizon) or bounded real SIGKILL (dialogue): single host, one model, 6-turn/27-call bounded oracles, shared local CAS, negative/equivalence | Preserve as bounded; no long-horizon benefit claim |
| Background self-organizing swarm | Prototype: no live crash/fault injection, harness-side dependency gating, no live peer-to-peer exchange, n=1 baseline, auditor-edited final review | Any extension needs predeclared crash/message protocol and independent audit |
| Claude-native A/B/C comparison | Bounded n=1 fixed T1..T8 workload, not open-ended autonomy; A quality defects, B no report (cap), C did not use durable publish/ACK; native costs partly unknown/flagged | Preserve negative/mixed classifications; do not rerun full suite as a priority |
| R1 recovery methodology (now fixed in harness for future runs) | Old R1: substring claim heuristic, C fallback kill before claim, B killed pre-call/new worker vs A/C same-session resume, network/API retry confound in A, no cross-session messaging, cost unknown killed phase | Structured claim parsing + explicit `kill_reason`/`probe_valid`/`resume_mode`/`session_continuity` fields added in `recovery_method.py`; old results unchanged |
| Native cross-session messaging recovery | Not yet tested in any arm (only in-process teammates or same-session resume) | Preregistered small matched comparison in `research/claude_native_compare/iteration3/RECOVERY_COMPARISON_PROTOCOL.md`: arms N native ListAgents/SendMessage vs M Mansio mailbox, local deterministic task, 2 kill phases, 2 seeds, ≤8 bounded trials; **live run attempted, BLOCKED: 4 Buttercup starts environment-invalid (Bash permission harness defect), 4/8 starts remain; no valid comparison result; see `results_iteration3/ITERATION3_REPORT.md`** |
| R1 evidence-budget/environment separation | Old runs had API retry timeouts and unknown interrupted cost; probe validity not a field | New protocol has no external network requirement, records unknown cost/tokens explicitly, no fallback kill without claim, invalid probes not counted as success |

## Schema/validator fixes included in this branch

- `evidence_contract.py`: requires finding `accessed`, requires repository URL
  to be `http(s)` (not merely non-empty), and guards malformed non-string
  `task_id`/recipient values so validation returns errors instead of raising
  `TypeError` on unhashable JSON values. Existing old results are untouched.
- Tests cover malformed container types, required fields and structured claim
  observation (`test_recovery_method.py`), plus preregistration invariants
  (`test_recovery_protocol.py`).
- The stricter contract is forward-looking: old committed iteration-1 evidence
  includes 4 findings without `accessed` and is intentionally not rewritten;
  old results remain immutable and any new run must pass the new contract.

## Prioritized non-costly next actions

1. Independent exact-head review of this branch and preregistered protocol
   before any live trial.
2. If approved, run only the small 8-trial bounded recovery comparison; no
   full A/B/C rerun.
3. Keep RQ2 negative/mixed results and RQ3 bounded evidence as published;
   address long-horizon/self-hosting only with a separate predeclared plan.
