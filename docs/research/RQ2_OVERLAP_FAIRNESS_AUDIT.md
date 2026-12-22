# RQ2 overlap/fairness evidence audit (2026-12-22)

Scope: read-only audit of committed RQ2 overlap/fairness experiments on
`main` `c9eb470`, before the new deterministic matched-baseline study in
`research/rq2_matched_baseline/`. No existing result is modified.

## Existing experiments and findings

| Study (path) | Design | Key committed result | Limitation/gap |
| --- | --- | --- | --- |
| `research/fairness/` (PR #594/#598) | lambda10 one-CPU mailbox fairness diagnosis; barrier-separated spawn vs drain; 1/2/4/8 consumers; 5 ms work; pre/post lock-retry fix | 0/64 zero-task workers after bounded jittered BEGIN IMMEDIATE retry vs 33/64 before; FIFO/zero duplicates preserved; fix is reduced-convoy participation, not strict guarantee | Single mailbox queue, no project membership/isolation; shared-host noise; model-assisted cells (`inkling-2-small`) 2 repeats, no USD price (`usd=null`) |
| `research/overlap_fairness/` (PR #614, deterministic) | 8 agents × 3 projects, 96 tasks (4 stages × 8 chains/project), 4 protocols, 5 seeds, local/Buttercup/Monolith | 3 isolated protocols 480/480 verified, 0 membership leaks; `minimal_global` expected leaks (150-173 claims); H2 Mansio superiority **falsified** (Jain/Gini ties/mixed; Mansio higher starvation on all hosts, lower throughput, higher CPU); H2.1 supported for isolated protocols; H2.3 favors baselines | Membership graph `membership_matrix` is irregular: project member counts 5/6/5, pair counts 3/3/2 → unequal per-project worker capacity; all tasks complete so total service share is trivially equal; no explicit per-project starvation/service-share metric; single CPU; small n=5 |
| `research/minqueue_baseline/` (PR #612) | Deterministic minimal queue A/B vs Mansio; DAG/stale/crash; 3 seeds; 1-8 workers; local btrfs | 45/45 DAG trials, 567/567 tasks verified; no Mansio benefit; baselines modestly faster; crash/stale invariants pass | Sequential project workloads, no overlapping multi-project membership or per-project service/starvation |
| `research/model_overlap/` (PR #617, real model) | 8-agent × 3-project correct 4-chain workload; 2 protocols; 3 seeds (monolith 2); overlap ratios 0.25/0.5/1 | 15 cells; zero-work 0 all cells; Jain/Gini deltas 0/CI-spanning; Mansio CPU higher; mixed wait/starvation/throughput; no consistent fairness advantage | Shared gateway/provider variance; 2-stage arithmetic oracle not agent tasks; `cost_usd=null`; small paired cells; no multi-host topology claim |
| `research/overlap_contention/` (PR #620, real model) | Varying shapes/overlap/queue depth; 2 protocols; 3 seeds; 48 trials | H2 fairness advantage not supported (Jain/Gini medians mostly tie); throughput near zero/mixed; CPU overhead robustly against Mansio (Buttercup 24/24, Monolith 23/24) | Provider/gateway stalls and rate limits confound tail latency; unknown dollar cost; no deterministic mechanism isolation |
| `research/overlap_arrival_skew/` (PR #623/#625/#627, real model) | 2×2×2 arrival × service × overlap factorial; 24 tasks/trial; 2 protocols; 3 seeds; Buttercup/Monolith | H1 verified; H2 unsupported: predeclared fairness interactions zero/mixed/CI-spanning, outlier-sensitive; CPU overhead consistently against Mansio | Provider stalls (post-hoc >5 s exclusion removes 2/24 BC and 11/24 mono cells); small n=3; arrival waves not stochastic; no model/task quality claim |

## Evidence conclusion and prioritized gap

Existing evidence supports **correctness/isolation of project-gated
protocols** and documents **negative/mixed fairness outcomes for Mansio**
(no consistent Jain/Gini, wait, starvation, or throughput advantage; higher
CPU overhead). The deterministic `overlap_fairness` baseline is the cleanest
mechanism isolation, but its membership graph is not capacity-balanced and it
lacks an explicit per-project service/starvation metric. Real-model overlap
studies cannot isolate scheduler mechanisms from provider stalls and unknown
costs.

New predeclared study (`research/rq2_matched_baseline/`): regular bipartite
membership graph (6 agents, 3 projects, agent degree 2, project degree 4,
pair edges 2 each), equal per-project task/work capacity, two deterministic
workloads (`uniform`, `stage_skew`), 5 fixed seeds, four matched protocols
(including `minimal_global` positive isolation control), explicit isolation
violation taxonomy, per-project service share/wait/starvation, agent
starvation, throughput, latency, and CPU, with falsifiable H1/H2/H3 and
same-commit Buttercup/Monolith replication. No paid model calls; raw JSON and
hashes are preserved.
