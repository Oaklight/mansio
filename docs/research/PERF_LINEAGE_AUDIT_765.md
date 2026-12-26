# Performance lineage audit — minimal queues and N2/Core paths

Status: **DRAFT for joint Core + Science review; docs-only; no fresh formal cells**.  Prepared 2026-12-26 for #765.  Base examined: `main` `5042e3ed86c52383824e985ee44268752313f002` (tree `98078da568e8e46bd21085e7089abc721673004d`).  This audit does not authorize a run, retune, rewrite, or paper edit.

## 1. Required reading and evidence rule

The authoritative machine-readable records and per-file content hashes are in `research/perf_lineage/lineage.json`.  Historical numbers are context, not a new matched experiment.  A path is called merged only when its commit is on `main`; research-only N2 code is identified separately from production `src/mansio_v1`.  Draft/side-branch optimization commits are not silently included in a current arm.

## 2. Lineage and exact configurations

### B0

- Status: merged historical run; current file unchanged
- Commit/tree: `99f8be840e34e30b6e64570054c686b54611ad41` / `9ee62484af2c08d2f617195fcbe1d5dd94c40264`
- Configuration: minimal_global; 8 agents x 3 projects; 96 tasks; lease_ms=5000; max_attempts=3; poll_idle_ms=20; timeout_s=20; work_ms=10; drain_idle_s=0.2; taskset -c 0 nice -n 19
- Semantic boundary: global project-ignoring claims; global ACKed dependency lookup; no durable membership/single-flight/release-edge/resource authority

  - `research/overlap_fairness/protocols.py`: SHA-256 `136753907ac391b2393e4c0308c37ab8c209559214381629ab677b93ef34e7fd` (20918 bytes)

### B1

- Status: merged historical run; current file unchanged
- Commit/tree: `99f8be840e34e30b6e64570054c686b54611ad41` / `9ee62484af2c08d2f617195fcbe1d5dd94c40264`
- Configuration: minimal_project; same 8x3/96-task overlap config; MinimalQueueB project filter and dependency SQL; lease_ms=5000; max_attempts=3; poll_idle_ms=20; timeout_s=20; work_ms=10
- Semantic boundary: project-filtered claims; dependencies checked in claim transaction but cross-project ACKed ID is sufficient; no durable membership/single-flight/release-edge/resource authority

  - `research/overlap_fairness/protocols.py`: SHA-256 `136753907ac391b2393e4c0308c37ab8c209559214381629ab677b93ef34e7fd` (20918 bytes)
  - `research/minqueue_baseline/baseline_queue.py`: SHA-256 `ff0bc3b9c8192886b36f22296a4ad482f7f6deebf03a6b84da440cd57aec1a35` (14261 bytes)
  - `research/minqueue_baseline/protocols.py`: SHA-256 `09e6162da69cbf2294017b48f1d91c34465f54f2ce279c15146b128957d8a78a` (8535 bytes)

### B2

- Status: merged historical run; current file unchanged
- Commit/tree: `99f8be840e34e30b6e64570054c686b54611ad41` / `9ee62484af2c08d2f617195fcbe1d5dd94c40264`
- Configuration: fair_sqlite; independent per-thread SQLite WAL connections; same 8x3/96-task config; lease_ms=5000; max_attempts=3; poll_idle_ms=20; timeout_s=20; work_ms=10
- Semantic boundary: project-filtered atomic claims with owner/fence/revision/lease; global ACKed dependency lookup; no durable membership/single-flight/release-edge/resource authority

  - `research/overlap_fairness/fair_sqlite.py`: SHA-256 `949d209875570566806543112a47a900e5f0623931e58c4ac85412e69c8fe2a8` (12997 bytes)

### M0

- Status: merged historical original path
- Commit/tree: `99f8be840e34e30b6e64570054c686b54611ad41` / `9ee62484af2c08d2f617195fcbe1d5dd94c40264`
- Configuration: mansio in the same 8x3/96-task overlap run; MailboxQueue + BipartiteScheduler; lease_ms=5000; max_attempts=3; poll_idle_ms=20; timeout_s=20; work_ms=10; local_write_admission default false
- Semantic boundary: project recipients/static scheduler assignments; process-local duplicate-ID single-flight; global ACKed dependency lookup; durable task lease/fence/revision; no durable membership/release-edge/resource authority

  - `src/mansio_v1/scheduler.py`: SHA-256 `ecb527e0f0e02801d022343873529dbe6befac42f1e4ff8958cc8aa762bc5383` (8959 bytes)
  - `src/mansio_v1/mailbox.py`: SHA-256 `358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd` (36258 bytes)

### M1

- Status: merged current production composition; canonical arm mapping requires Core confirmation; no unified run
- Commit/tree: `5042e3ed86c52383824e985ee44268752313f002` / `98078da568e8e46bd21085e7089abc721673004d`
- Configuration: current main defaults: local_write_admission=false; busy_timeout_ms=10000; max_attempts=3; claim_first_of up to 8 candidates; page=64/chunk=8/groups=8; optional group commit is not on main
- Semantic boundary: optimized production mailbox/scheduler; retains static project routing and process-local single-flight; no durable membership/release-edge/resource authority; performance effects must be separated from semantic drift

  - `src/mansio_v1/scheduler.py`: SHA-256 `1e876067a71406aeda616884847445466e2b047f4e2734b214380d74446edbe4` (12639 bytes)
  - `src/mansio_v1/mailbox.py`: SHA-256 `b697a55dfe175df3af8174102dda2af7bad80dc69d8a75cfab598b196e3dee8e` (51922 bytes)

### M2

- Status: merged current elastic/readiness composition; canonical arm mapping requires Core confirmation; no unified run
- Commit/tree: `5042e3ed86c52383824e985ee44268752313f002` / `98078da568e8e46bd21085e7089abc721673004d`
- Configuration: current Core defaults: db_workers=2; work_workers=2; readiness_min_interval_s=0.02; readiness_max_interval_s=1.0; max_inflight=128; lease_ms CLI default=8000; local_write_admission from environment or false; one shard required for the proposed small matched cell
- Semantic boundary: ElasticScheduler + ReadinessHub over the same durable MailboxQueue claims; asyncio tasks and readiness hints/backpressure differ from threaded M0/M1; no durable membership/release-edge/resource authority

  - `src/mansio_v1/elastic.py`: SHA-256 `b2108ad8ced946d0cce906f109af5984d8919c2e836c18d19cab2d7065b709e4` (22463 bytes)
  - `src/mansio_v1/readiness.py`: SHA-256 `eed69781664e7e4ca0dfe9fde28b211d08cc1cc71cd9ac27cb1761fdbf58c27c` (30787 bytes)
  - `research/core_polling/runner.py`: SHA-256 `b0d08c7ec03ac009d7aa1c3fd414adf7bc714622ee000cdc48a4ab81de8f4eae` (51319 bytes)
  - `research/core_polling/shard.py`: SHA-256 `21bb5a6c8b12091c0fd8c7cdbedffa8b1ae0ea9a8e2b0638e785ddd8cc378208` (19883 bytes)

### M3

- Status: merged research-only guard; formal lambda10 run complete; not production src
- Commit/tree: `41a3589a3eee58ac1b1b2044ab3be6240117ecd1` / `fcb08b015fc4dcb5201329f4a7d2a03dac55e221`
- Configuration: formal slot n2-725-41a3589a; 60 trials (50 core + 5 skewed + 5 disjoint); lease_ms=5000; max_attempts=3; project capacity=4; seeds 20261221–20261225; deterministic hash oracle; no models
- Semantic boundary: durable membership, cross-process single-flight, project/named-resource capacities, explicit release edges and verified artifacts; research guard, not integrated into production MailboxQueue

  - `research/overlap_model/guard.py`: SHA-256 `b7f05897c9784d6788c2045e915b3ec65351f9565cae70e859e27208dcb08bfe` (35965 bytes)
  - `research/overlap_model/runner.py`: SHA-256 `c6e19777fb6b0866d54e63fc8996ddf05474508c822f334946e2b2e91028e4ac` (22467 bytes)
  - `research/overlap_model/PROTOCOL.md`: SHA-256 `f49d4a0366331ed634e43b5970afec8833024300e26a7b03b16973e27055bc69` (9699 bytes)
  - `docs/research/N2_OVERLAP_OUTCOME.md` (file commit `43bae7cee8f3c4279c89f5c142522c6ff6292a3f`): SHA-256 `92e5efbec75ea155dbbcce732744fea9c2f2b6b7f8a0e182b50c16ecdab83319` (4650 bytes)


### Historical run configurations

- **B0/B1/B2 and M0:** `research/overlap_fairness` final committed run at `99f8be840e34e30b6e64570054c686b54611ad41` (tree `9ee62484af2c08d2f617195fcbe1d5dd94c40264`): 8 agents, 3 projects, 8 chains, 4 stages, 96 tasks; lease 5000 ms, max attempts 3, poll idle 20 ms, timeout 20 s, work 10 ms, drain idle 200 ms; one CPU `taskset -c 0 nice -n 19`; five seeds `20261221`–`20261225`.  B0 is `minimal_global`, B1 is `minimal_project`, B2 is `fair_sqlite`, and M0 is `mansio`.
- **Earlier minimal reliable queue:** final code commit `5f097362cbc536591bd89ae99e389d63ebbfe97f`, merge `06dd0b72e4b5ad89ddcc0c74f7cbe94e57f06e3e` (tree `23b6884b6389fedf0992e30e15b84b9af0834c48`).  Its A/B/Mansio matrix used 27/81-task DAGs, lease 5000 ms, 5 ms polling, 2 ms work, three seeds, one CPU/btrfs; it has different timing/enqueue semantics and is not silently substituted for the overlap run.
- **Matched RQ2 baseline:** preregistration `e5f75a0318d890038df36bd9c9695d02cf686df7`; results `74fa19108965f7f2bff218111b4cdaa707918384`; merges `3bd4c64f82df0a9ae830456daeb7936eeda5d036` and `e6a53f34a6eab634b5ed5f2990adb9c8f1b0ca5d`.  It uses 48 tasks, six agents, three projects, equal 160 ms simulated work/project, lease 5000 ms, and the deterministic hash oracle.
- **M2 Core path:** elastic merge `7055e69ddc695830404252261aa486ea0ce45004` (#687), readiness merge `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a` (#690), canonical harness merge `fc7a0a06f97502877f7688e4ce88fde5481d2b6b` (#697), with later merged fixes including `8abc074606ce989072103c3671bdef5903687235` (max_inflight), `247bd5f37de372b5ca27d44e8c6be60bae830a05` (lock retry), `11f0f6ceb3ae4c4a92f9e56b5361b5af17ba424f` (idle rotation), `af5f2a1be44112963059f2eaee388dceaeb1c8e9` and `4e88adc7bbea0bb512489c1d4745bc5b359ef5ed` (paired LWA guards).  Current `main` also contains the N3 harness changes; the exact cell config must be frozen later rather than inferred from a historical window.
- **M3 N2 path:** guard `23cc0dad9060dd3c8147b50c3b15289ffd568374`; formal-stop fix `ee9b3ae7`; re-pinned run merge `41a3589a3eee58ac1b1b2044ab3be6240117ecd1`; outcome `42494a99` and merge `43bae7cee8f3c4279c89f5c142522c6ff6292a3f`.  Formal slot `n2-725-41a3589a`, 60 deterministic trials, no early stop; see `docs/research/N2_OVERLAP_OUTCOME.md`.

## 3. Semantic delta matrix

| Dimension | B0 global | B1 project | B2 tuned SQLite | M0 original | M1 optimized production | M2 elastic + readiness | M3 full N2 research guard |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Membership | no durable authority; scheduler assignments only where supplied | project filter, no durable membership table | project filter, no durable membership table | static project recipients/assignments | same static routing | same durable mailbox routing; readiness is a hint | durable active `A×P` membership with join/leave and claim-time check |
| Single-flight | task owner/fence only; no agent identity table | task owner/fence only | task owner/fence/revision/lease | process-local scheduler duplicate-ID rejection; cross-process identity not durable | same process-local model | same durable task claims; readiness does not replace claim fencing | durable agent-claim row across processes/projects |
| Dependency scope | global ACKed ID lookup; project-ignoring claims | project filter; cross-project ACKed ID can satisfy dependency | same global ACKed dependency lookup | global ACKed ID lookup | same | same durable mailbox dependency path | same-project ACK required; cross-project requires explicit declared edge |
| Release edges | none | none | none | none | none | none | declared producer/consumer/artifact edge plus SHA-256-verified artifact; undeclared cross-project dependency stays blocked |
| Durability | SQLite WAL, FULL; owner/fence/lease; no revision in minimal global | SQLite WAL, FULL; owner/fence/lease; revision in adapter path varies by queue | SQLite WAL, FULL; owner/fence/revision/lease | SQLite WAL, FULL; owner/fence/revision/lease; optional LWA off | current production WAL/FULL and bounded retries; LWA default off | same durable mailbox plus bounded in-flight/readiness backpressure | separate durable SQLite state machine with WAL/FULL, fences/revisions, agent claims, capacities and artifacts |
| Resources / workers / polling | minimal table, per-thread workers; no named resource caps | minimal table/project filter; no named resource caps | independent per-thread connections; no named resource caps | one connection per scheduler thread; page/chunk candidate optimizations in current production | current bounded claim candidate groups; LWA optional | db_workers=2, work_workers=2, readiness intervals, max_inflight=128 defaults; asyncio execution | project capacity and optional named resource capacities; research runner uses six logical agents |
| Workload / oracle | historical 96-task deterministic DAG/hash | historical 96-task deterministic DAG/hash | historical 96-task deterministic DAG/hash | same historical workload | current production has different Core Stage-A harness/oracle | Core Stage-A workload/oracle; not automatically the N2 hash oracle | 48-task N2 workload and deterministic hash oracle; release artifact probe uses SHA-256 |
| Fairness / failure | expected isolation violations; stale task fencing | project isolation but no durable membership | project isolation with fenced claims | process-local single-flight and static membership | same semantic limitations plus optimization drift | readiness/backpressure changes scheduling and failure timing | durable membership/single-flight/resource invariants and explicit release-edge failure behavior |

**Not comparable without disclosure:** different task counts/oracles, hosts/filesystems, worker/connection models, LWA settings, in-flight caps, and M3's research-only guard versus production paths.  Performance deltas across those boundaries are descriptive only; semantic differences are reported separately.

## 4. Drift and fix lineage

- Production scheduler/mailbox drift after the historical run includes merged `3f55a56b` (batched claim), `3570e653` (bounded read-only claim path), `58aab7dd` and `4d7bac22` (write admission), and `ee2d9d20` (candidate-group budget).  `980f90f8` (optional group commit), `bb81b92d` (bounded scan), `c073cf06`, `934dd95d`, and `f7309970` are **not on current `main`** and must not be attributed to M1.
- Elastic/readiness changes are merged but change execution and backpressure semantics; they are not a polling-only optimization.  The current Core harness also contains N3-specific arms and guards.
- N2 added a separate research guard; it did not modify production `src/mansio_v1`.  The formal-stop fix and outcome commits are documentation/harness history, not a production migration.

## 5. Minimal gap PRs before a unified protocol

1. **Core confirmation PR/docs:** canonical M1 and M2 arm mappings, exact production/harness pins, defaults, and which optimizations belong to each arm.  No source change is implied by this audit.
2. **Joint adapter/harness PR required for the proposed M2 cell:** the N2 workload/oracle adapter for `ElasticScheduler` + `ReadinessHub` is missing, and the canonical M1/M2 mappings need Core confirmation.  Include explicit LWA/resource settings and reviewed targeted tests.  Do not modify production semantics as part of the audit.
3. **Prospective protocol/manifest/split PR:** fresh seeds, matched workload/durability/resources/oracle, semantic probes, stop rules, archive/overlay, and raw/SHA256 layout.  This is a separate later PR after the audit merges.
4. **Review/freeze/archive + explicit A7 assignment:** joint Core+Science review, exact clean archive and overlay, coordinator slot tag/window, and no retry/retune/seed replacement.

## 6. Preserved evidence and claim boundary

Preserve N1/N2/N3/W1/W1j/W2/W2C results and verdicts, including N2 H3 falsified and its CPU/wait/starvation/throughput negatives, W2 unequal-LWA exclusion, W2C incomplete/non-clean result, W1j CPU-gate failure, and N3 negative/incomplete outcomes.  No historical raw file, verdict, seed, or protocol is rewritten by this audit.  No fresh formal cell is authorized until the audit and subsequent protocol are reviewed, frozen, archived, and explicitly assigned.
