# Stage D: complex, verifiable, multi-turn agent workloads at scale (design and pilot preregistration)

Status 2026-12-23: design `已完成`; pilot code `未开始`; no model call made for this document. Nothing here changes Stage A, B, C0, C0b2 results or their claims.

## 0. Why Stage D, and what is not repeated
Stage B and C0b2 used single-shot function generation (12 to 48 tiny tasks, static 4-step chains). They show that the queue, leases and fencing work with real models. They do not show collaboration on complex work, dynamic dependencies, a scarce verifier, or scale. Stage D does not repeat them: no new serial or parallel run on the same function-generation tasks, no new crash-reclaim microbenchmark, no new A6-style queue sweep.

Source of the design questions: the supervisor deck `agents_1e5_deck_1.pdf` (read in full, 40 slides). Concepts used: verify-to-generate ratio V/G, fan-out vs serial depth (critical path), oracle grades (a) deductive, (b) numerical, (c) proxy, gentle pruning and audit of rejects, load-balance the oracle not the agents, verified yield, duplication rate, agreement is not evidence, no free-text chat (typed records through stores), five patterns P1-P5. The deck's scenarios are thought experiments; we run an engineering analogue we can verify, not the science cases.

## 1. Definitions: intra-project, inter-project, hybrid (names aligned with the paper draft)
A *project* is one Mansio queue partition (`project_id`) with its own workspace (one generated repository). Dependencies are `requires` edges between task ids.
- **Intra-project:** one project, one repository of several packages, one DAG. All agents claim from the same partition. Stresses: claim contention in one partition, shared workspace, dependency waiting, integration, critical path C, verifier capacity.
- **Inter-project:** M independent projects sharing one agent pool and one oracle; **no dependency edges between projects**. Stresses: fairness and isolation (delay one project inflicts on another), shared oracle and model-service capacity.
- **Hybrid:** agents belong to several projects, each project has its own DAG. Two pool modes are compared: `overlapping` (agents may claim from several projects) and `disjoint` (each project has its own agents). Variant **hybrid + release edges**: cross-project dependencies through released artifacts (a content-addressed, oracle-verified artifact published by project i that a task of project j `requires`), plus one shared `platform` project consumed by all and a final system build. Plain inter has no such edges.
Every run reports the intra/inter edge share and the composition of the critical path by edge type. No claim about one regime is made from a run of another.
**Engine check (code read, `scheduler.py` `MailboxQueue.claim`, `mailbox.py` `acked_ids`):** dependency gating looks up `requires` ids with `acked_ids`, a primary-key lookup on status `acked` that does not filter by recipient. Cross-project edges therefore work today with no engine change, provided task ids are globally unique (Stage B already used cross-project edges). `claim` itself is per `project_id`; an overlapping pool is a client policy (an agent polls several partitions), not an engine feature. Not covered by the engine: fairness between projects (a per-partition FIFO only), an oracle-slot resource, admission control.

## 2. Workload: RepoForge (generated, seeded, verifiable)
Each project is generated from a seed (no network, no external data). Package count K=6 (pilot), up to 12 (later). Per package: spec text, typed interface (function signatures, a small data model), public examples, a hidden oracle.
**Task kinds**
1. `impl(pkg)`: implement the package from spec. Multi-turn: the agent works in a workspace with tools `read_file`, `write_file`, `list`, `run_public_tests`, `run_lint`, `submit` (max 6 turns, max N public-test runs, per-call token cap). Tool results are real (sandboxed execution), not simulated.
2. `integrate(a,b,...)`: wire packages (depends on their `impl` tasks); the contract oracle checks cross-package behaviour.
3. `repair(task)`: spawned dynamically when verification fails with a diagnosable failure class (see 3).
4. `adapter(pkg)`: spawned dynamically when an integration contract test fails and names the package whose interface deviates.
5. `release(project)`: verifies the whole repository and publishes the artifact (hash, version).
**Difficulty.** Calibrated by pilot so that the cheap tier verifies about 40-70% of `impl` tasks on first submit (Stage B was 48/48, no signal). Difficulty knobs: number of interacting rules in the spec, interface width, hidden edge cases, size of cross-package contracts. Calibration is done before any arm is frozen, and the calibration runs are reported, not hidden.
**Skeleton DAG** (intra, K=6): 3 leaf packages -> 2 mid packages -> 1 app package -> 2 integrate tasks -> release. Depth 5 on the critical path, maximum static fan-out 3. Hybrid + release edges add cross-project `release` edges.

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
- **Verified yield:** oracle-accepted new results per agent-hour (duplicates by content hash count once); also per million tokens and per estimated USD (free runs: tokens only), and difficulty-weighted. **Acknowledged is not verified:** the number of tasks acknowledged by the queue is reported next to the number the oracle accepted. (The deck's acronym OAY is not used.)
- **Critical path:** static CP (from the skeleton), realized C (longest chain in the realized DAG from traces, summing measured task durations including oracle wait), total work W from traces, ideal W/C vs realized speedup. Bound: wall time >= max(W/p, C, V/s) where V is total verification time and s the oracle slots; report measured wall time against this bound and the pre-declared overhead.
- Speedup = T_serial / T_parallel, reported next to the ideal W/CP and the oracle-limited bound (verifications serialized through S slots).
- Agent idle time split into: waiting for dependencies, waiting for oracle, waiting for the model service, claim contention.
- Tokens per verified task, retries, repair/adapter counts, escalations, handoffs and resume delay (cross-model, same harness; cross-harness is never claimed).
- Queue-side: claim latency, claim attempts, stale-fence rejections, releases, attempts consumed per task (so graceful release vs `max_attempts` can be observed).

## 6. Arms and budget matching
Same generated project set, same model(s), same prompts, same tools, same sandbox, same seeds.
- **Serial (context-managed):** 1 agent, tasks in dependency order, same dynamic rules. Each task prompt is the task spec plus typed upstream records (artifact hashes, interfaces, public-test summaries of finished dependencies), fresh context per task, exactly what a parallel agent sees; no cumulative transcript, so the serial arm is not handicapped by context growth. An optional secondary serial arm with a cumulative transcript is off by default.
- **Parallel-k:** k agents (pilot k = 2; k = 4 only request-limited; later 8, 32, 128 only after gates and a gateway-capacity agreement).
- **Budget-matched comparison:** a token budget B_tok (price-independent) and, when paid, a USD estimate cap are fixed before the run from calibration. Each arm stops at B_tok or at completion. Report (a) verified yield at B_tok (equal-budget yield) and the time to reach it, (b) VY at equal wall time (the serial arm is read at T_parallel), (c) tokens per verified task. Parallelism costs more tokens through duplication and retries; this shows up in (a) and (c), not hidden.
- Patterns: bag-of-tasks with verifier gate (P1+P2) is the base; hierarchical decomposition (P3) only via R3.
- Optional single-fault arm (SIGKILL one agent mid-task, cross-model resume) only after the pilot passes; not repeated if C0b2 already covers the point.

## 7. Models, budget, host policy
- **Pilot: free models only.** Which free routes exist is `未确认`: the Rosetta catalog now exposes `mansio/` routes, and the Stage B free names (`inkling-2-small`, `nemochonk-nano`, `nemochonk-flash`, `ergo`, `muse-spark-open`) must be re-probed with one tiny call each (free; recorded; shared-service capacity re-measured, not assumed from Stage B). `subq-savant-1.4-free` is not used without owner confirmation. If no free route is usable the pilot is `阻塞` and reported; it does not fall back to paid routes.
- **Paid budget is not expanded.** The only approved paid budget remains the cumulative 1.00 USD estimate (0.123 USD used by C0, C0b, C0b2). Stage D design adds no paid spend. A paid Stage D arm needs a separate owner decision, would count against the existing cap, and must be projected from pilot token counts first.
- **Hosts:** all formal runs only on lambda10 (hostguard); pding-x1 only for development, offline tests, analysis. Models are called with the key in the process environment only (never printed or stored).
- **Isolation from A7 (coordinator answer 2026-12-23, conditions recorded):** no reserved window needed. Cores 36-47 only (at most 12 busy cores), `nice -n 19`; queue/WAL and sandbox scratch on `/dev/shm` (cap a few GB, cleaned up at the end; results labelled "tmpfs queue, durability not measured" and never paired with A6 or A7 numbers); no A7 lock. Stay off cores 0-11, `/var/tmp/pding/a7`, `/var/tmp/pding/mansio-v1-scale`, `/tmp/pding-gwbench-phase2`. Host load is already 40-70 from other users, so the pilot stays small and its host load is logged per arm. The gateway tunnel is shared with a team we do not coordinate: **at most 2 concurrent model requests**, backoff on errors, stop on a 429/5xx burst. This is a coordinator-level answer, not an owner approval of anything new.
- **Consequence for the pilot:** with at most 2 concurrent requests, a parallel arm of 4 agents is request-limited, not agent-limited. The pilot therefore uses parallel-2 (agents = concurrent requests) for the speedup comparison; a 4-agent run is allowed only with a global in-flight request limiter of 2 and is then labelled request-limited, and its speedup is not read as agent scaling.

## 8. Pilot (free models, small) and gates
Pilot P0 (calibration, no claim): 1 project, K=6, serial, 2 free models; goal: tune difficulty so first-submit verification is 40-70%, measure tokens/turn, oracle seconds, service latency.
Pilot P1 (intra): 1 project (seeds s1..s3), serial vs parallel-2, S=2, ≤ 2 concurrent model requests total, per-arm caps: 150k tokens, 40 min wall.
Pilot P2 (inter/mixed, only if P1 gates pass): M=2 projects + platform, parallel-4 home affinity vs roaming; same caps.
**Gates (all must hold to proceed to P2 and to any larger step):** 0 harness errors; 0 empty acks; failed calls released never acked empty; every claimed task ends verified, failed (after R1) or blocked, with no silent loss; oracle audit false-reject rate measured; token counts complete; no secret in logs; host isolation holds (no overlap with A7 `fsync` jobs, or flagged).
**Stop rules:** 429 or service errors > 10% of calls -> halt; wall cap; token cap; budget never paid.
**Allowed pilot claims (see 8b):** only the measured numbers for these generated projects, these free models, ≤ 4 agents; no scaling claim beyond that, no quality claim for any named commercial model.

## 8b. Preregistered claims and falsifiers (fixed before the pilot; map to the paper RQs)
| Paper RQ | Stage D arm | Falsified if |
|---|---|---|
| RQ1 intra | context-managed serial vs parallel-p at equal token budget, and separately at equal wall time | time ratio <= 1 at p=4 on a generated project with C <= W/4, or measured wall time exceeds max(W/p, C, V/s) by more than a pre-declared overhead (set from P0, recorded before P1) |
| RQ2 inter | M independent projects, shared pool and oracle, no edges | no fairness gain over a minimal per-project queue is the paper's question; Stage D only records per-project delay and isolation violations, no gain claim |
| RQ3 hybrid | overlapping vs disjoint pools, each project its own DAG; optional release-edge variant | makespan degrades beyond a pre-declared factor (1.25x of the disjoint arm) or any isolation violation |
| RQ4 | observational: oracle utilization and queue wait vs agent utilization at s slots | no admission arm unless an admission gate exists; a client-side wrapper is a flagged option, not used in the pilot; otherwise the result is stated as observational |
| RQ5 | kill arm: SIGKILL one agent mid-task, resume by another (cross-model, same harness) | duplicate ack, lost task, or reclaim later than lease + poll bound; duplicate-ack count reported |
Free-model pilots are not capacity evidence. Stage B concurrency was a lower bound and is not extended here.

## 9. What would count as evidence for scale (not part of the pilot)
A later run reports, at k = 8, 32, 128 on the same project set and with the oracle slot count scaled and stated: verified yield vs k (flat, declining or collapsing, as in the deck's pilot curve), the knee where oracle utilization approaches 1, the realized-CP efficiency, duplication rate, and the cost per verified task. A claim that Mansio helps is made only relative to the serial and to a plain shared-queue baseline on the same oracle; a claim about "1e5 agents" is never made from this harness.

## 10. Known limits of the design
Generated repositories are not real-world software; the oracle is deterministic and hidden-test based (grade a/b-like, not human review); free models are small and shared, so latency varies and cross-run comparison is only valid within one session; oracle CPU cost is calibrated, not natural; dynamic spawn rules are fixed by us, not discovered by agents.
