# A7 integration and scale plan (draft, 2026-12-23; nothing here has run)

Owners: batch, poll (own code and data), coordinator (integration, review scheduling, slots), scale-eval (workloads, Stage D, preregistration of collaboration workloads). A7 uses no models: the free-model list and the degraded-upstream exclusions apply only to new SnugPy runs; no paid budget is involved.

## Gate to enter integration (per component, exact head)
1. Draft PR from the exact head, main merged in.
2. Matched interleaved data for that head (provenance: head + src hash), claim-hit latency reported, X-style guards stated before data.
3. Independent exact-head review PASS recorded (`REVIEWS.md`), CI green.
Status at 2026-12-23 16:23Z (HISTORICAL snapshot, superseded by the outcome section of `ARCHIVE.md`): batch `39254803` has a review PASS but no PR and its opt-vs-main data is not summarized; poll `8d131079` (code == `b07eb88a`) has no PR, its v2 data is running (`a7poll-v2-n256`); wlock is closed negative; wal is merged negative. No component has passed the gate yet, so no combined arm exists.

## Combined arms (only after the gate, built as a tree overlay of the merged heads)
main, batch-opt, hub, batch+hub, with `indexed_pl` as the A6 reference. A wlock arm is excluded (negative). Expect hub and batch to interact: hub bounds DB threads per shard (10), batch adds a committer thread, so results are not assumed additive. group-commit is compared separately (gc vs opt).

## Scale matrix (needs preregistration amendment A3 before any cell is queued)
- N = 512, 1024 (existing-cell context only; new cells are interleaved with matched arms, completed cells are not rerun), then 2048 and 4096 after a single-cell preflight (fds, RSS, shard CPU, harness drain) per arm.
- Workloads: the v1_scale uniform/bursty/skewed arrivals exist today. Intra-project fan-out/fan-in, inter-project shared work and mixed many-to-many are scale-eval's (Stage D, unmerged); this plan states only the system-side arms and correctness gates and takes workload definitions from scale once frozen.
- Bounded oracle/tool admission: a bounded-slot admission for oracle jobs (Stage D `fileslots` idea) is a scale-owned workload element; A7 contributes the claim/poll/commit path it runs on. Metric: verified throughput per scale's definition, ack reported separately.
- Gates (all cells): 0 wrong results, 0 dependency violations, 0 double acks; `synchronous=FULL`, WAL, fence/lease/ACK unchanged; fault block for the final candidate.
- Decision rules: reuse X1-X4 style rules frozen before data; candidate must beat main where main fails (sustain) and not worsen low-N guards beyond preregistered bounds; negative results recorded.

## Scheduling
All formal runs on lambda10 only, through `/var/tmp/pding/a7/slot.sh` (a7.lock then the gateway team's disk.lock), serial. SnugPy timing and builds stay on cores 36-47; A7 on cores 0-11. No second queue.
