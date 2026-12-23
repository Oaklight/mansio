# Stage D: complex, verifiable, multi-turn agent workloads at scale (design and pilot preregistration)

Status 2026-12-23: design `已完成`; pilot code `未开始`; no model call made for this document. Nothing here changes Stage A, B, C0, C0b2 results or their claims.

## 0. Why Stage D, and what is not repeated
Stage B and C0b2 used single-shot function generation (12 to 48 tiny tasks, static 4-step chains). They show that the queue, leases and fencing work with real models. They do not show collaboration on complex work, dynamic dependencies, a scarce verifier, or scale. Stage D does not repeat them: no new serial or parallel run on the same function-generation tasks, no new crash-reclaim microbenchmark, no new A6-style queue sweep.

Source of the design questions: the supervisor deck `agents_1e5_deck_1.pdf` (read in full, 40 slides). Concepts used: verify-to-generate ratio V/G, fan-out vs serial depth (critical path), oracle grades (a) deductive, (b) numerical, (c) proxy, gentle pruning and audit of rejects, load-balance the oracle not the agents, oracle-attested yield (OAY), duplication rate, agreement is not evidence, no free-text chat (typed records through stores), five patterns P1-P5. The deck's scenarios are thought experiments; we run an engineering analogue we can verify, not the science cases.

## 1. Definitions: intra-project, inter-project, mixed
A *project* is one Mansio queue partition (`project_id`) with its own workspace (one generated repository). Task dependencies are `requires` edges.
- **Intra-project (I):** one project, one repository of several packages. All agents claim from the same partition. Dependencies are inside the repository (build order, interfaces, integration). Stresses: claim contention in one partition, shared workspace, dependency waiting, integration conflicts.
- **Inter-project (X):** M independent projects (M repositories, M partitions) that are coupled only through *released artifacts*: project j may depend on a package that project i has released. A release is a content-addressed, oracle-verified artifact (hash and version) in a verified-result store; a consumer task has a `requires` edge to the producer's `release` task in another partition. Agents have a home project (affinity policy A) or roam across projects (policy R); both are reported.
- **Mixed (M):** M projects, each with its own internal DAG (I) and cross-project release edges (X), plus one shared `platform` project consumed by all (fan-in) and a final system build across projects (fan-out then join).
Every run reports the share of edges that are intra vs inter and the composition of the critical path by edge type. No claim about "inter-project" is made from an I run and vice versa.

## 2. Workload: RepoForge (generated, seeded, verifiable)
Each project is generated from a seed (no network, no external data). Package count K=6 (pilot), up to 12 (later). Per package: spec text, typed interface (function signatures, a small data model), public examples, a hidden oracle.
**Task kinds**
1. `impl(pkg)`: implement the package from spec. Multi-turn: the agent works in a workspace with tools `read_file`, `write_file`, `list`, `run_public_tests`, `run_lint`, `submit` (max 6 turns, max N public-test runs, per-call token cap). Tool results are real (sandboxed execution), not simulated.
2. `integrate(a,b,...)`: wire packages (depends on their `impl` tasks); the contract oracle checks cross-package behaviour.
3. `repair(task)`: spawned dynamically when verification fails with a diagnosable failure class (see 3).
4. `adapter(pkg)`: spawned dynamically when an integration contract test fails and names the package whose interface deviates.
5. `release(project)`: verifies the whole repository and publishes the artifact (hash, version).
**Difficulty.** Calibrated by pilot so that the cheap tier verifies about 40-70% of `impl` tasks on first submit (Stage B was 48/48, no signal). Difficulty knobs: number of interacting rules in the spec, interface width, hidden edge cases, size of cross-package contracts. Calibration is done before any arm is frozen, and the calibration runs are reported, not hidden.
**Skeleton DAG** (I, K=6): 3 leaf packages -> 2 mid packages -> 1 app package -> 2 integrate tasks -> release. Depth 5 on the critical path, maximum static fan-out 3. X/M add `release` edges between projects.

## 3. Dynamic DAG (deterministic rules, driven by oracle outcomes)
- R1 repair: a failed `impl` or `integrate` verification with class in {syntax/import, wrong result, timeout} spawns `repair` (depends on the failed task) at most twice per task; the third failure marks the task `failed`, and its dependents are `blocked` (reported, not hidden).
- R2 adapter: a contract failure naming package P spawns `adapter(P)` and re-queues the integrate task depending on it.
- R3 (optional, gated on pilot results): a `decompose(pkg)` task by the larger model proposes a split into two sub-packages, validated against a schema; invalid proposals are discarded.
All spawns go through `MailboxQueue.add` at run time by the controller (not by agents), so the realized DAG is the log of adds. Agents never chat; they exchange typed records (task, result, failure class, artifact hash) through the queue and the verified-result store.

## 4. Verification as a measured, scarce resource
- Oracle = sandboxed runner (network off, rlimits, empty env) executing hidden tests, property tests with fixed seeds, and the contract suite. It is CPU-real: cost per verification calibrated to 1-4 s CPU (V/G measured, not assumed; generation cost measured in tokens and seconds).
- **Oracle slots S** (pilot S=2): verifications queue FIFO for slots. Reported: oracle utilization, queue wait per verification, agent time blocked on the oracle.
- **Timeout audit:** a random 20% of oracle *rejects* (and every timeout) is re-run with 5x time limit and idle host. The difference is the oracle's false-reject rate under load (deck test 3). Primary verdicts use the first oracle result; the audit rate is reported next to every yield number.
- **Proxy gap:** public tests are a proxy, hidden tests the oracle. Report the rate "public pass, hidden fail".
- Agreement is not evidence: duplicated accepted artifacts (same content hash from different agents) count once; duplication rate is reported.

## 5. Metrics (preregistered names; all computed from logs by a separate script)
- **Verified yield** VY: tasks verified by the oracle (and weighted by declared difficulty weight). VY per hour, per million tokens, per estimated USD (free runs: tokens only).
- **OAY** (oracle-attested yield): agent-time spent on tasks whose result was accepted and new (not duplicate) divided by all agent-time.
- **Critical path:** static CP (from the skeleton), realized CP (longest chain in the realized DAG, summing measured task durations including oracle wait), average parallelism W/CP where W is total task time. Bound: wall time >= realized CP. Efficiency = realized CP / wall time.
- Speedup = T_serial / T_parallel, reported next to the ideal W/CP and the oracle-limited bound (verifications serialized through S slots).
- Agent idle time split into: waiting for dependencies, waiting for oracle, waiting for the model service, claim contention.
- Tokens per verified task, retries, repair/adapter counts, escalations, handoffs and resume delay (cross-model, same harness; cross-harness is never claimed).
- Queue-side: claim latency, claim attempts, stale-fence rejections, releases, attempts consumed per task (so graceful release vs `max_attempts` can be observed).

## 6. Arms and budget matching
Same generated project set, same model(s), same prompts, same tools, same sandbox, same seeds.
- **Serial:** 1 agent, tasks in dependency order, same dynamic rules.
- **Parallel-k:** k agents (pilot k in {2, 4}; later 8, 32, 128 only after gates).
- **Budget-matched comparison:** a token budget B_tok (price-independent) and, when paid, a USD estimate cap are fixed before the run from calibration. Each arm stops at B_tok or at completion. Report (a) VY at B_tok (equal-budget yield) and the time to reach it, (b) VY at equal wall time (the serial arm is read at T_parallel), (c) tokens per verified task. Parallelism costs more tokens through duplication and retries; this shows up in (a) and (c), not hidden.
- Patterns: bag-of-tasks with verifier gate (P1+P2) is the base; hierarchical decomposition (P3) only via R3.
- Optional single-fault arm (SIGKILL one agent mid-task, cross-model resume) only after the pilot passes; not repeated if C0b2 already covers the point.

## 7. Models, budget, host policy
- **Pilot: free models only.** Which free routes exist is `未确认`: the Rosetta catalog now exposes `mansio/` routes, and the Stage B free names (`inkling-2-small`, `nemochonk-nano`, `nemochonk-flash`, `ergo`, `muse-spark-open`) must be re-probed with one tiny call each (free; recorded; shared-service capacity re-measured, not assumed from Stage B). `subq-savant-1.4-free` is not used without owner confirmation. If no free route is usable the pilot is `阻塞` and reported; it does not fall back to paid routes.
- **Paid budget is not expanded.** The only approved paid budget remains the cumulative 1.00 USD estimate (0.123 USD used by C0, C0b, C0b2). Stage D design adds no paid spend. A paid Stage D arm needs a separate owner decision, would count against the existing cap, and must be projected from pilot token counts first.
- **Hosts:** all formal runs only on lambda10 (hostguard); pding-x1 only for development, offline tests, analysis. Models are called with the key in the process environment only (never printed or stored).
- **Isolation from A7:** A7 runs on lambda10 serialized by `/var/tmp/pding/a7/slot.sh` and pins cores 0-11. The Stage D pilot is LLM-latency-bound with a small local oracle; it runs on cores 36-47 only (`taskset`, `nice -n 19`), stores its queue DB under its own directory, takes no A7 lock, and writes at most a few hundred small transactions per minute. It does not start while an A7 job of `fsync`-heavy type is running unless the A7 owners agree in writing (message) to a window. The pilot's host load (loadavg, per-core) is logged at each arm start and the result is marked `host_shared` if A7 overlapped.

## 8. Pilot (free models, small) and gates
Pilot P0 (calibration, no claim): 1 project, K=6, serial, 2 free models; goal: tune difficulty so first-submit verification is 40-70%, measure tokens/turn, oracle seconds, service latency.
Pilot P1 (intra): 1 project (seeds s1..s3), serial vs parallel-4, S=2, ≤ 8 concurrent calls total, per-arm caps: 150k tokens, 40 min wall.
Pilot P2 (inter/mixed, only if P1 gates pass): M=2 projects + platform, parallel-4 home affinity vs roaming; same caps.
**Gates (all must hold to proceed to P2 and to any larger step):** 0 harness errors; 0 empty acks; failed calls released never acked empty; every claimed task ends verified, failed (after R1) or blocked, with no silent loss; oracle audit false-reject rate measured; token counts complete; no secret in logs; host isolation holds (no overlap with A7 `fsync` jobs, or flagged).
**Stop rules:** 429 or service errors > 10% of calls -> halt; wall cap; token cap; budget never paid.
**Allowed pilot claims:** only the measured numbers for these generated projects, these free models, ≤ 4 agents; no scaling claim beyond that, no quality claim for any named commercial model.

## 9. What would count as evidence for scale (not part of the pilot)
A later run reports, at k = 8, 32, 128 on the same project set and with the oracle slot count scaled and stated: VY and OAY vs k (flat, declining or collapsing, as in the deck's pilot curve), the knee where oracle utilization approaches 1, the realized-CP efficiency, duplication rate, and the cost per verified task. A claim that Mansio helps is made only relative to the serial and to a plain shared-queue baseline on the same oracle; a claim about "1e5 agents" is never made from this harness.

## 10. Known limits of the design
Generated repositories are not real-world software; the oracle is deterministic and hidden-test based (grade a/b-like, not human review); free models are small and shared, so latency varies and cross-run comparison is only valid within one session; oracle CPU cost is calibrated, not natural; dynamic spawn rules are fixed by us, not discovered by agents.
