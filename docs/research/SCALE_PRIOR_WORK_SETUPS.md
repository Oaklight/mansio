# Prior-work experiment setups: Agensh, ScaleMAS, DeLM

Extracted on 2026-12-22 from the primary arXiv HTML full text (fetched with curl, HTTP 200 for every
page). Quotes are verbatim (<=25 words). "UNVERIFIED" means the paper text does not state it or I
could not confirm it. Nothing here is from memory.

## 0. Verdict on the coordinator's leads

| Lead | Verdict |
| --- | --- |
| Agensh: GPT-5.6-sol high, Copilot, five hardest ProgramBench tasks, 6 h, 1/8/32/128, 1024 on pandoc only, stagger 30 s then 3 s | CORRECT. Detail the lead lacked: the 30 s stagger lasts the first hour, then 3 s; the stagger applies to ALL experiments; 1024 agents ran on 16 nodes. |
| ScaleMAS: 128 Qwen3.5-9B on FATE-M and Contradiction Audit | CORRECT, with the split x4 (not x8) for the 128-agent study. |
| ScaleMAS: "4 repeats(?)" | WRONG / not supported. Table 6 lists `Random seed | 0,1,2` (three seeds). No text says results are averaged over seeds, and no variance is reported for the main curves. The "4" in the paper is the number of tasks and the number of GPT-5.6 judges. |
| ScaleMAS: "separate Sonnet study" | CORRECT in outline. The model is printed "Claude-5-Sonnet". It runs on BrowseComp-Plus, FATE-H and Contradiction Audit x8 with 1 to 8 agents only (not 128). |
| DeLM: "verify which version is latest" | v3 (4 Oct 2026) is the latest listed on the abs page. v1 (9 Jun 2026) is a different paper (see 3.1). Numbers below are v3. |
| DeLM: implied large agent count | NOT SO. DeLM tests only n = 2 and n = 4 agents per task. |

## 1. Agensh (arXiv 2609.26781v1)

### 1.1 Sources and versions
- Abs: https://arxiv.org/abs/2609.26781 . Title "Agensh: Scaling Organizational Intelligence to 1,024 Agents".
- HTML: https://arxiv.org/html/2609.26781v1 . Submission history: `[v1] Tue, 22 Sep 2026 17:56:25 UTC`. Only v1 listed. "13 pages, 6 figures".
- Authors: Microsoft Research (Zhan, Song, Dong, Huang, Lian, Xia, Wei). Code: https://github.com/microsoft/Agensh (not inspected).

### 1.2 Task and benchmark
- ProgramBench (Sec. 3, App. C). Agents rebuild reference software from a compiled binary, offline. Quote: "reproduce the behavior of reference software without Internet access given a 6h budget".
- Five tasks, "the five most difficult tasks among ProgramBench's 200 instances", chosen by mean pass rate of SOTA models (App. C "Task selection": from programbench.com/extended).
- Table 1 (reference repo sizes): FFmpeg 10,090 files / 1,549,005 LOC; gromacs 8,982 / 815,539; pandoc 2,767 / 104,336; PHP-src 26,266 / 2,812,757; ctags 7,313 / 246,228.
- Metric: "run the official evaluation, and report the canonical-kept pass rate" (App. C "Experiment setup"). Hidden tests.

### 1.3 Model, reasoning, harness
- Model: "gpt-5.6-sol with high reasoning effort" (App. C "Agent configuration"). Same model in every configuration.
- Underlying single-agent harness: Copilot, "maximal input token limit of 272,000 and a maximal output token limit of 128,000" (App. C).
- Agensh sits above the single-agent harness (Sec. 2.3). It also claims adapters for Claude Code; only Copilot is reported.
- Worker prompt is identical across workers except worker ID (App. A, Sec. 2.3). The prompt is task-specific (App. A "Current task: ProgramBench reverse rebuild").

### 1.4 Agent counts and configuration
- Main sweep (Fig. 5, Sec. 3.1): 1, 8, 32, 128 agents on all five tasks. Quote: "increases from 19.31% with 1 agent to 20.68%, 26.52%, and 28.78% with 8, 32, and 128 agents".
- Extension (Fig. 1, Sec. 3.1): pandoc only, 1024 agents. Quote: "rises from 33.89% with 1 agent to 50.94% with 128 agents and 55.06% with 1,024 agents".
- No other counts (e.g., 2, 4, 16, 64, 256, 512) are reported. UNVERIFIED whether they were run.

### 1.5 Time / token / cost budget
- 6 h wall clock per run. Reminders: "At T-45min" (stop dispatching new features, land PRs) and "At T-5min" (merge and confirm `bash compile.sh && ./executable`). All agents terminated at T = t + 6 h, where t is the activation time of the first agent (App. C).
- Per-call token caps as in 1.3. No total token or dollar cost reported. UNVERIFIED / not stated.

### 1.6 Active concurrency versus total launched
- Staggered launch (App. C "Large-scale deployment"). Quote: "launching one agent every 30 seconds during the first hour and one every 3 seconds thereafter".
- Inference from that rule (mine, not stated): 120 agents start in hour 1; the 1024 run reaches full launch about 45 min later (904 x 3 s = 45.2 min), so about 1 h 45 min in. The 128-agent run is fully launched at about 1 h 24 s (8 x 3 s after hour 1).
- Quote on deployment: "we distribute workers across 16 nodes, with 64 agents per node" (1024 run only). Node hardware (CPU, RAM) is NOT stated. UNVERIFIED.
- Workers are event-driven and may idle: "If a worker remains idle for 10 minutes, an idle detector sends a prompt" (App. B.1). So "launched" is not the same as "actively inferencing"; the paper reports no time series of active model calls.
- API rate limits / provider quota / throttling: NOT stated. UNVERIFIED.
- Whether the 1 / 8 / 32 / 128 runs shared nodes or ran at the same time: NOT stated.

### 1.7 Failures, crashes, recovery, fault injection
- No fault injection. No count of crashed workers or failed runs is reported.
- Built-in recovery (App. B.1): "Failed deliveries are retried after progressively longer waiting periods"; "after a router restart, unfinished events return to the queue and the worker's prior session is restored when possible"; events have unique IDs for dedup; the idle detector above.
- Emergent recovery at 1024 (Sec. 3.2): "Workers specializing in the same technical area can also recover and take over the work after another worker's attempt fails." Qualitative only, pandoc.
- Merge failure is routine and expected: "If the merge is blocked by a conflict, the worker incorporates the latest peer progress" (Sec. 2.1 step 5).
- Single-agent baseline needed a stop hook because "a single-agent run can rarely sustain the full 6-hour runtime" (App. C). This means the baseline is also prodded to keep working.

### 1.8 Coordination substrate
- Shared workspace: a Git platform (Gitea). "Workers modify private checkouts and branches and integrate their contributions into a main branch" (Sec. 2.2). Issues and PRs carry claims and review. Issue #1 is the task (App. A).
- Message interface: Mattermost. A task channel (low priority, delivered at turn start) and direct messages (high priority, delivered "at the end of each infrastructure tool call").
- Shared context board: append-only log with typed entries OBSERVED, FACT, FAIL, CLAIM, PATCH_SUMMARY, adopted from DeLM. Entries capped at 100 chars (300 for PATCH_SUMMARY). `board_grep` searches the full history; `board_read` returns the latest 2000 entries (App. A).
- Claims are advisory: a CLAIM is "appended to the shared context"; collisions are "resolved ... through direct messages" (Sec. 2.1). No exclusive lock.
- Artifacts exchanged: source code through git branches, PRs and merges to `main`. Dependencies are negotiated by chat ("negotiate dependencies", Sec. 2.2).
- Each worker runs in its own container; Gitea is reached at `http://gitea:3000` (App. A).

### 1.9 Metrics and headline results
- Final test-pass rate per task (Fig. 5), pass rate over the first 2 h (Fig. 6), and qualitative traces (Sec. 3.2).
- Headline: mean over five tasks 19.31% (1) to 28.78% (128), "approximately 49% relative improvement"; pandoc 33.89% (1) to 55.06% (1024). pandoc at 128 agents is 50.94%, so 128 to 1024 adds 4.12 points.
- Latency: "on pandoc, 128 agents exceed a 30% test-pass rate at the 30-minute checkpoint", 32 agents at 60 min, 8 agents at 90 min; 1 agent never in the first 2 h.
- Per-task final scores appear only in the figure (not extracted as text). UNVERIFIED per-task values.
- No cost-per-point or token-efficiency metric. No measurement of coordination overhead (merge conflicts, PR counts, rejected merges). Not reported.

### 1.10 Repeats / variance
- No statement of repeats or seeds. Every number appears to be a single run per (task, N). No error bars, CIs or std in the text. Treat as n = 1. (Absence of a statement; I did not see the figures as images.)

### 1.11 Comparability note
- A no-LLM storage/scheduler workload CAN be compared on: the substrate load of a claim / merge / message / board-append stream at 8 to 1024 clients, staggered ramp (30 s then 3 s), event delivery with dedup and retry, router-restart recovery. It CANNOT reproduce: the model-driven work distribution, real merge-conflict rates, or the pass-rate gains. Agensh reports no substrate throughput or latency numbers, so there is nothing numeric to match.
- Free small-model real-agent runs CANNOT be compared on pass rate or on "agent count as a scaling dimension": different model class, different task (6 h reconstruction of a 100K to 2.8M LOC system), no hardware or API-limit detail to match. They CAN be compared qualitatively on emergent protocols (reviewer selection, integrator roles) only if the same typed-board, git and chat structure is used.
- Quotas: 1024 agents x 6 h of a frontier reasoning model is the unaffordable part; the paper gives no cost figure.

## 2. ScaleMAS (arXiv 2610.16120v1)

### 2.1 Sources and versions
- Abs: https://arxiv.org/abs/2610.16120 . Title "Scaling Multi-Agent Intelligence with Substrate-Centric Coordination". Submitted 12 Oct 2026, only v1 listed.
- HTML: https://arxiv.org/html/2610.16120v1 . Authors include Qi, Zhao, Shao, Oktar, Yao, Lakkaraju, Yih, Ni, Paranjape, Du ("Work done at Meta" is printed for the first author).
- Caveat on figures: the text cites "Figure 7" for the 128-agent study, but the caption "Scaling to 128 agents" is Figure 6 and Figure 7 is the dropout figure. Figure numbering in the HTML is inconsistent; I cite by caption content.

### 2.2 Tasks and benchmarks (Sec. 3.1, 3.2, App. C.3)
- Four tasks: BrowseComp-Plus (first 100 questions), FATE (Lean 4 proofs; FATE-M first 100 of 150, FATE-H all 100), SWE-bench Verified (first 100 instances), and Contradiction Audit (new, built by the authors).
- Contradiction Audit: docs from 16 OSS projects; "Each corpus receives twenty injected contradictions over forty distinct snippets"; level xn pads to 40n snippets ("x8" means 320 snippets, 280 distractors). Score: "fraction of the twenty found, averaged over 16 corpora". Relaxed metric, extra reports not penalised.
- Metric for third-party benchmarks is Pass@N: "we report Pass@N accuracy (where N is the number of agents)" (App. C.3). This is the best of N independent answers, not a committed group answer. It is the same for all baselines.

### 2.3 Models and harness
- Qwen3.5-9B on all four tasks (FATE-M and Contradiction Audit x4). Claude-5-Sonnet (name as printed) on all but SWE-bench Verified, with the harder splits FATE-H and Contradiction Audit x8. Quote: "The stronger model gets the harder benchmark splits".
- Reasoning/thinking setting: NOT stated for either model. UNVERIFIED. Temperature 1.0, generation limit 16,384 tokens per call, native tool calling, random seed 0,1,2 (Table 6).
- Harness: smolagents ReAct for BrowseComp-Plus, FATE, Contradiction Audit; mini-SWE-agent for SWE-bench Verified (Sec. 3.2).
- How Qwen3.5-9B is served (vLLM, hosted API, GPUs) and how Claude-5-Sonnet is accessed: NOT stated. UNVERIFIED.

### 2.4 Agent counts and configuration
- Main sweeps: 1 to 16 (Qwen) and 1 to 8 (Sonnet; Fig. 4 "scaled from 1 to 2, 4, and 8 agents").
- Large-scale study: "Figure 7 extends the sweep to N=128 agents with Qwen3.5-9B" on FATE-M and Contradiction Audit x4 only (Fig. 6 caption: "Scaling to 128 agents with Qwen3.5-9B on FATE-M and Contradiction Audit x4"). Baselines at 128: DeLM and MAD only (not AOrchestra, not parallel ReAct, per the caption).
- Per-agent limits (Table 6): actions per agent 300 / 250 / 100 / 300 and steps per run 400 / 250 / 120 / 400 for BrowseComp-Plus / Contradiction Audit / FATE / SWE-bench Verified. Search returns k = 8. Citation weight alpha 0.3, gamma 0.98.
- The conclusion states the cap: "Due to limited compute, our experiments scale groups up to 128 agents".

### 2.5 Budget
- No wall-clock budget. The budget is the action and step caps above. Compute is reported as tokens per example. Examples: "8 ScaleMAS agents reach 60.0% while 16 DeLM agents reach 26.0%" at about 20 M tokens per example on BrowseComp-Plus (Qwen3.5-9B); SWE-bench Verified: 4 ScaleMAS agents match 8 ReAct agents "with about half the tokens (15.3 M against 28.3 M)". No dollar cost.
- Tokens per example for the 128-agent runs: not given in the text. UNVERIFIED.

### 2.6 Active concurrency versus total launched
- Paper says "agents run asynchronously" and N agents run "the same harness under the same prompt" (Sec. 2). It does NOT state how many agents run at once, whether all N start together, or hardware. For parallel ReAct, MAD, DeLM and ScaleMAS, "an agent stops once it outputs a final answer, and the system stops when all agents stop". So all N are launched per example; the number simultaneously active is UNVERIFIED.
- API rate limits: NOT stated. Hardware: NOT stated.
- Total launched is large: 128 agents x examples x seeds x methods. No wall-clock numbers are reported.

### 2.7 Failures and fault injection (Sec. 3.4)
- This is simulated failure, not natural crashes. Two injections:
  1. One permanently failing agent (Fig. 11 caption: "One permanently failing agent on Contradiction Audit x4 with Qwen3.5-9B"). Definition: "an agent that fails on every step (i.e. it always returns error messages)". Result: "with seven healthy agents, for instance, both reach 19.4%"; DeLM "falls below 1% when one of its members fails".
  2. Random dropout (Fig. 7): "Each agent drops out of each step independently with probability p". FATE-M with Qwen3.5-9B and Contradiction Audit x8 with Claude-5-Sonnet, 1 to 8 agents. Result: "at p=0.8, eight agents still solve 22.0% of FATE-M problems" (vs 2.0% with one agent). AOrchestra "loses more than half of its score already at p=0.2".
- Dropout is injected at the model-step level (agent returns nothing for that step), not by killing OS processes. Recovery is "a returning agent picks up the group's progress", which works because published messages persist. There are no work-in-flight leases or claims to recover.
- Natural crashes at 128 agents: none reported.

### 2.7b Coordination substrate (Sec. 2.1 to 2.3)
- One append-only datastore of messages m = (u, a, r, R): sub-task, artifact, rationale, references. Never edited or deleted. Quote: "the references form a directed acyclic graph over D".
- Operations: `publish`, `search` (top-k, BM25 + citation weight), `visit` by address. A publish is rejected if a reference does not exist or the rationale does not name every reference.
- No claims, no task queue, no assigned roles: "No agent holds a role, sends messages to another agent, or assigns work to other agents". Dependencies are only implicit (citations). Artifacts are text in the message body (max 256 or 1,024 tokens), or references to task resources.
- No exclusive claim, so duplicated work is possible and is controlled only through search.

### 2.8 Metrics and headline results
- Accuracy vs. tokens per example, turns per agent, citation-quality analyses, ablations (Table 2).
- Qwen3.5-9B, 1 to 16 agents (Sec. 3.3): "from 38.1% to 65.3% on BrowseComp-Plus, from 24.0% to 56.0% on FATE-M, and from 4.1% to 29.4% on Contradiction Audit x4".
- Contradiction Audit x4 at 128 agents: ScaleMAS "reaches 50.9% at N=128, while DeLM and MAD never exceed 7%". FATE-M: ScaleMAS "levels off just below 60%".
- Claude-5-Sonnet, Contradiction Audit x8: "from 10.6% with one agent to 57.5% with eight".
- Table 2 (4 Qwen agents): ScaleMAS 55.1 / 42.0 / 80.0 / 10.0 (BCP / FATE-M / SWE / CA x4); private substrate 46.8 / 38.0 / 71.6 / 6.6; no substrate 38.0 / 36.0 / 68.0 / 8.1. Note that without a datastore the Contradiction Audit score (8.1) is above the private-substrate score (6.6).
- Ablations: citation weight removal, "at N=8, 60.0% against 40.8%" on BrowseComp-Plus.

### 2.9 Repeats / variance
- Seeds listed: 0,1,2 (Table 6, "shared by every other baseline"). The text does not say how many runs underlie each plotted point or whether points are means. Only Fig. 8 carries error bars ("95% bootstrap CIs") and that is an analysis figure, not the scaling result. Variance for the headline scaling curves: UNVERIFIED / apparently not reported.
- Benchmarks are the first 100 items; one value is 22.0% and one is 2.0%, consistent with single-pass counts over 50 or 100 items. Small-sample noise is likely at that size (my inference).

### 2.10 Comparability note
- No-LLM storage/scheduler workload: CAN mimic the substrate: an append-only message store with references (DAG), top-k search with citation-weight ranking, bounded reads at N up to 128, dropout where agents vanish at a step and reappear. It CANNOT reproduce the accuracy findings. ScaleMAS's own advantage comes from bounded reads in an LLM context, which a no-LLM load does not test.
- Free small-model real-agent runs: closest in model class (Qwen3.5-9B, free), and the metrics are cheap (Pass@N on 100 items). A Pass@N number is NOT comparable to a committed single answer or to Agensh's pass rate. Needs same Pass@N, same caps (Table 6) and same first-100 items; the paper gives no hardware or serving detail to match throughput.
- Its tasks are mostly independent retrieval or proof problems, so reusing its score as evidence for dependency-heavy projects is not supported.

## 3. DeLM (arXiv 2606.10662)

### 3.1 Sources and versions
- Abs: https://arxiv.org/abs/2606.10662 . Title now "Decentralized Multi-Agent Systems with Shared Context" (Yuzhen Mao and 5 others). Subject cs.MA.
- Abs page: `[Submitted on 9 Jun 2026 (v1), last revised 4 Oct 2026 (this version, v3)]`. Submission history: v1 9 Jun 2026 (260 KB), v2 1 Oct 2026 (415 KB), v3 4 Oct 2026 (344 KB). `html/2606.10662v4` returned 404, so v3 is the latest.
- HTML read: https://arxiv.org/html/2606.10662v3 (all numbers below). v1 and v2 HTML were also fetched (HTTP 200) to compare.
- v1 is a different paper: abstract says "On SWE-bench Verified, DeLM achieves the best performance across Avg.@1, Pass@2, and Pass@4" and LongBench-v2 Multi-Doc QA, with a "shared verified context". v1 numbers (e.g. "up to 10.5 percentage points", "reducing cost per task by roughly 50%") must NOT be mixed with v3. v2 abstract matches the v3 framing ("bubbles"); I did not diff the v2 tables, so v2 vs v3 numeric differences are UNVERIFIED.
- Agensh cites DeLM as the origin of its shared context (Agensh Sec. 2.2).

### 3.2 Tasks and benchmarks (Sec. 3, App. B)
- Terminal-Bench 4.0: 10 tasks chosen by Codex latency "between 15 minutes and 1 hour". DeepSWE v1.1: 10 tasks "with latency of at least 10 minutes". Selection used Codex with GPT-6-Astra latency (App. B Table 7).
- SWE-bench Verified (Table 5): subset size NOT stated in the text I read. UNVERIFIED. The 0.1 point resolution of accuracies suggests more than 100 instances, but that is inference.
- ProgramBench (Sec. 3.4): two tasks only, ctags and pandoc, "120-minute budget".
- Extra (App. C): LongBench-v2 multi-doc QA, 125 samples, with GPT-5.4, Claude Sonnet 4.6, Gemini 3 Flash, DeepSeek-V4-Pro. Not an agent-scale experiment.
- Task selection is biased toward long tasks, and the paper says so: "On short tasks, a single agent often finishes before any coordination can pay off" (App. B).

### 3.3 Models, reasoning, harness
- Terminal-Bench 4.0 and DeepSWE v1.1: GPT-6-Astra (on Codex v0.153.4) and Claude Opus 5.5 (on Claude Code v2.1.280), "both with xhigh reasoning effort".
- DeepSWE low-cost run (Table 4): DeepSeek-V4.1-Flash with Codex, 10 DeepSWE tasks, n = 2 only.
- SWE-bench Verified: "all methods use Gemini 3 Flash ... accessed through OpenRouter with default reasoning and sampling parameters"; DeLM built on the AOrchestra harness.
- ProgramBench: Claude Opus 5.5 xhigh on Claude Code.
- Baselines: Codex, Claude Code, each with native subagents ("Use [Codex/Claude Code]'s native subagents ..."), AOrchestra, mini-SWE-agent (SWE-bench only).

### 3.4 Agent counts
- Quote: "For every task, we evaluate DeLM with n in {2,4} parallel agents." So n = 2 and n = 4 only. No larger group size appears anywhere in v3 (a text search for n=8/16/32 found nothing).
- Each agent produces its own complete solution, "scored independently" (Sec. 3 Metrics). This means Avg. Acc is a per-agent score, not a best-of-n.

### 3.5 Budget
- Terminal-Bench / DeepSWE: no wall-clock cap stated in the text I read; latency is an outcome. UNVERIFIED whether the benchmark's own timeouts apply.
- ProgramBench: 120 minutes.
- Cost: "Cost/Task is the total API cost of all agents in a single run." Example (Terminal-Bench, GPT-6-Astra): Codex $9.01, DeLM n=2 $13.65, n=4 $23.90 (Table 2). Cost reported in dollars. Token counts: not reported in the text I read.
- Latency: "time from the first API call to the last generated token".

### 3.6 Active concurrency versus total launched
- n is both the launched and the active count (2 or 4), "n agents concurrently, each with its own persistent session and workspace" (Sec. 2). Prompt: "Each worker has a separate container" (App. E).
- The framework tracks session state (starting / running / ended) and shows it to peers (Sec. 2.2).
- API rate limits: NOT stated. Hardware: NOT stated. No tens-of-agents concurrency is exercised, so these matter little here.

### 3.7 Failures and recovery
- No fault injection and no crash counts.
- Design-level recovery (Sec. 2.2): "If the owner of an item has ended without completing it, this does not block progress: an agent that needs the result builds it in its own workspace". A claim is exclusive ("the first claim wins, and each agent holds at most one unfinished claim"). Bounded waits on peers; if the first agent ends before the initial handoff, "the next running agent takes over".
- Failure observed in a baseline, not DeLM (Sec. 3.2): Claude Code with subagents fell from 71.67% to 50.00% on DeepSWE; "most of its failed runs ended with an empty patch or a benchmark timeout", caused by a "600-second limit on continuous idle waiting for background subagents".
- DeLM-internal "fail" entries are task-level (falsified hypotheses), not process failures.

### 3.8 Coordination substrate (Sec. 2.1, 2.2)
- Shared context: append-only log of typed entries (fact, fail, completion summary) with scope and evidence; files attachable by reference, inspectable as diffs (`expand`) and copyable (`apply`), where `apply` "refuses to overwrite local changes it cannot account for". Entries are immutable; a defect is corrected with a new `fail` entry plus a repair subtask. Reads show only what is new since the agent's last read.
- Task queue: items have subject plus free-text detail naming "the earliest partial result it depends on". Status open / claimed / done with owner. Exclusive claims. No planner. The first agent seeds the queue.
- Dependencies are therefore explicit in free text and enforced only by agents' judgment plus bounded waits; no machine-checked DAG.
- Agents do not share a filesystem: each has its own container and workspace; artifacts move through the board.

### 3.9 Metrics and headline results (v3)
- Accuracy, latency, Cost/Task, Cost/Submission. "All results are averaged over three runs and reported as mean +- standard deviation" (Sec. 3 Metrics).
- Terminal-Bench 4.0 (Table 2), GPT-6-Astra: Codex 71.67 +- 11.55%, 26.91 min; DeLM n=2 85.00 +- 13.23%, 17.47 min (1.54x); n=4 81.67%, 13.16 min (2.05x). Claude Opus 5.5: Claude Code 81.67%, 130.75 min; DeLM n=2 93.33%, 64.77 min (2.02x); n=4 89.17%, 52.51 min (2.49x).
- DeepSWE v1.1 (Table 3): GPT-6-Astra DeLM n=2 98.33% vs Codex 88.33%; Opus 5.5 DeLM n=4 90.83% vs AOrchestra 73.33%.
- SWE-bench Verified (Table 5), Gemini 3 Flash: DeLM n=4 66.08 +- 1.86% in 61.01 s vs AOrchestra 55.26%. Note the Claude Code cost of about $1 per task is flagged as cache-affected.
- ProgramBench (Sec. 3.4, Fig. 5): Opus 5.5, 120 min. Final: ctags Claude Code 34.32%, n=2 41.05%, n=4 53.28%; pandoc Claude Code 30.09%, n=2 38.26%, n=4 50.00%. Abstract: "up to 19.9 points higher".
- Ablation (Fig. 6, n=2, Terminal-Bench): removing peer status, early sharing, or the shared context drops speedup to 0.82 to 1.09x. Quote: "Two parallel agents are thus no faster than one unless they coordinate effectively".

### 3.10 Repeats / variance
- Tables 2 to 5: three repeats, mean +- std. Variance is large on 10-task sets (e.g. 85.00 +- 13.23, with 10 tasks and 3 repeats, so differences of a few points are within noise). ProgramBench curves (Fig. 5): whether the three repeats and error bands apply is UNVERIFIED; the section text gives single final numbers.
- Accuracy for n=4 is 3 to 4 points below n=2 on Terminal-Bench (Sec. 3.1), which the authors attribute to integration risk. So even at 2 to 4 agents, more agents do not monotonically help accuracy.

### 3.11 Comparability note
- No-LLM storage/scheduler workload: CAN mimic a task queue with exclusive first-claim-wins, open/claimed/done, owner-ended recovery, an append-only typed log with by-reference attachments, bounded waits. It CANNOT reproduce latency speedups (those come from model parallelism and avoided duplicate exploration) or accuracy.
- Free small-model real-agent runs: not comparable on absolute numbers (frontier models at xhigh, paid harnesses). DeLM runs only 2 or 4 agents, so any experiment at 8 to 128 agents is outside its evidence; use it only for n = 2 / 4 mechanism checks (ablation design: remove early sharing, peer status, shared context).
- Its ProgramBench setup (120 min, two tasks) is the cheapest to imitate, but pass rates are tied to Opus 5.5.

## 4. Task structure implications for a system with overlapping projects, real dependencies, artifact exchange, failure/recovery, and independent OS processes

Legend: YES = stated in the paper; NO = paper's workload lacks it or paper does not state it; PARTIAL.

| Feature | Agensh | ScaleMAS | DeLM |
| --- | --- | --- | --- |
| One shared artifact all agents extend (single project) | YES: one repo, one `main`, one task per run | NO: independent examples; each example has its own datastore | YES inside a task, but each agent submits its own complete solution |
| Overlapping concurrent projects sharing one substrate | NO: one task per cluster per run | NO: one example at a time (datastore per example, UNVERIFIED if shared across examples) | NO: one task per run |
| Real dependencies between work items | YES but emergent: interface agreements, PR review, integration; no declared DAG | PARTIAL: citation DAG over messages, but a reference is a stated dependency of knowledge, not a work precondition | PARTIAL: queue items name "the earliest partial result it depends on" in free text; waits are bounded |
| Dependencies machine-checked or scheduled | NO | NO (only that referenced messages exist) | NO (free text; session state is tracked by the framework) |
| Artifact exchange | YES: git branches, PRs, merges; real conflict resolution | PARTIAL: text artifacts <= 256 or 1,024 tokens, or references to task resources | YES: file attachments by reference, diff and apply with conflict guard |
| Exclusive claims / leases | NO: CLAIM is advisory, resolved by DM | NO: none | YES: first claim wins, one unfinished claim per agent; no timeout or lease expiry stated |
| Claim recovery when an owner dies | PARTIAL: queued events, session restore, idle prompt; takeover is emergent | n/a (no claims); "a failing agent simply publishes nothing" | YES by design: owner-ended items are rebuilt by the needing agent |
| Fault injection | NO | YES but simulated at step level (always-fail agent; dropout p up to 0.8) | NO |
| Natural process crash / kill counts reported | NO | NO | NO |
| Agents are independent OS processes | PARTIAL: per-worker container plus router and session; 64 per node on 16 nodes; process-level details UNVERIFIED | UNVERIFIED: described as asynchronous agents on a harness; process model not stated | PARTIAL: "its own persistent session and workspace", separate container |
| Exercises concurrent writers on a shared store | YES, up to 1024 writers to Gitea and Mattermost; no storage-level metrics reported | YES in principle up to 128 writers; no storage metrics | Only 2 to 4 writers |
| Large N with staggered ramp | YES (30 s then 3 s) | NO ramp stated | NO |
| Long horizon (hours) | YES 6 h | NO (action and step caps) | PARTIAL: 13 to 131 min runs |
| Repeats and variance | NO (apparently n = 1) | seeds 0,1,2 listed; variance not shown for scaling | YES: 3 repeats, mean +- std on Tables 2 to 5 |

Implications (what a study of overlapping, dependent, recoverable, multi-process work must add):

1. No paper runs several overlapping projects against one shared substrate. All three run one task (or one independent example) per substrate instance. Cross-project contention, namespace isolation and fairness are unmeasured by the prior work. (Agensh: one task per run; ScaleMAS and DeLM: one task per run.)
2. Real dependencies are weakly present. Agensh's repo integration is the only workload where an incomplete upstream really blocks downstream compilation, but dependencies are negotiated in chat, not declared. DeLM's dependency field is free text. ScaleMAS has none besides citation. A system with declared dependencies cannot be validated against any prior numeric result.
3. Artifact exchange differs by size and kind: git commits and PRs (Agensh), short text messages (ScaleMAS), attached files with by-reference snapshot (DeLM). Report artifact bytes per exchange if matching any of them.
4. Failure semantics are mostly absent or synthetic. Only ScaleMAS injects faults, and only as model-step dropout or an always-erroring agent, where persistence of an append-only store makes recovery trivial. Process kill, lease expiry, duplicate claim after recovery, and partial writes are not tested by any of the three. A crash-recovery experiment is therefore new, not a replication.
5. "N agents" is ambiguous in all three. Agensh counts launched workers with a stagger and 10-minute idle prompts, ScaleMAS counts agents per example with no concurrency data, DeLM counts parallel sessions (2 or 4). A new study should report launched, simultaneously active (in-flight model call), and idle counts over time, plus provider rate limits and node hardware, none of which these papers give.
6. The metric families differ: Agensh pass rate of the merged repo, ScaleMAS Pass@N (best of N), DeLM mean per-agent accuracy plus latency and cost. Results from the three are not on a common scale; do not pool them.
7. Variance control is weak (Agensh none, ScaleMAS unclear, DeLM three repeats on 10 tasks with std up to 13 points). Plan at least three repeats and report std for any comparison against them.
8. Scale of the no-LLM comparison: only Agensh's ramp (to 1024 workers, stagger 30 s then 3 s, 64 per node, 16 nodes) and ScaleMAS's 128 give counts worth matching for substrate load. DeLM contributes mechanism designs (exclusive claim, owner-ended recovery, immutable log with corrections), not scale.
