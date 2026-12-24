# Logical scale 2048/4096 (A4): result of the N=2048 preflight - not clean, escalation stopped (2026-12-24)

Protocol: `SCALE_2048_4096_PROTOCOL.md` (frozen before data). lambda10, `slot.sh`, 04:17:00Z-04:23:34Z (`archive/slotlines_a4_scale.txt`), tree main `ebc14c34` (src hash `ebbbfb01b8d4b4c6`, recomputed on lambda10 and by the #663 reviewer), `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, cores 0-11, cap 300 s, seed 20270120. Raw JSON stays on lambda10 `/var/tmp/pding/a7/raw/scale-a4/`; hash in `archive/REMOTE_SHA256_MANIFEST_a4_scale.txt`.

## Result (one cell; a failed cell is not repeated, per the protocol)
- End reason `cap`: 23804 of 24576 tasks verified; final status in the raw JSON is 23804 `acked`, 469 `dead`, 303 `pending` (sum 24576). Wall to last ack 178.9 s, run wall 300 s. Throughput 133 tps over the run, peak-5s 666 tps (worker-bound ceiling N/2 = 1024 tps). See the erratum at the end about the harness `never_claimed` field.
- Correctness counters: 0 wrong results, 0 missing rows, 0 dependency violations, 0 double accepted acks; 1561 stale acks rejected (fencing working), 709 tasks claimed more than once (lease expiry under overload).
- Errors: 2698 `OperationalError` (claim 2289, done 409), i.e. busy timeouts in SQLite. Under the protocol's "clean" definition (0 errors, drained before cap) this cell is **not clean**, so N=4096 and the extra seeds were **not run**.
- Latency: claim-hit p99 10.1 s (p50 0.72 s), ready-wait p95 4.62 s (> the 4 s "sustained" bound), p99 9.7 s.
- Resources: up to 251 threads per shard process, up to 1603 simultaneously claimed; CPU 111 ms per verified task (about 2631 CPU-s in the shards); host 1-minute load average 3 at start and 110 at the end, CPU pressure (PSI some avg10) 76% on the host. Peak RSS sum about 1.5 GB.

## Interpretation (inference, not separately tested)
With the gate ON, the failure at N=2048 looks CPU- and SQLite-write-bound on 12 cores with 8 shard processes: the gate serializes threads within a process, but the 8 shard processes still contend in SQLite (the busy timeouts are the cross-process contention that the gate does not address), and CPU saturation (load about 110 on cores 0-11 with nice 10) lengthens every hold. This was not varied (no OFF arm, no different shard counts), so the cause is `未确认`.

## Claims
Within this workload and host, v3 sustains N=512 and N=1024 (V3_MAIN_RESULTS.md) but did NOT sustain N=2048 in a single preflight cell. No claim about N=4096 (not run), other shard counts, more cores, or other workloads. No general-superiority or exactly-once claim.

## Not done / needs owner decision
N=4096 and extra seeds were not run (protocol stop rule). Any follow-up (different shard count, longer cap, more cores) is a new protocol with its own budget approval; I am not retuning this one.

## Erratum 2026-12-24: the "3195 never claimed" figure was wrong and is withdrawn
The first version of this file said "23804 of 24576 tasks verified, 3195 never claimed". The paper session's review flagged that 23804 + 3195 > 24576. Checked against the raw cell JSON (same hash `661d660e...a0ff2` in `archive/REMOTE_SHA256_MANIFEST_a4_scale.txt`):
- `counts.final_status` is `{"acked": 23804, "dead": 469, "pending": 303}` (sum 24576). These are the reconciling numbers, and they are now used in the Result section.
- `counts.never_claimed = 3195` is a harness-derived count of tasks with no record in the collected in-memory claims list, **not** the number of tasks never claimed. The collected claims list has 22532 events covering 21381 distinct tasks, while the durable claim-time log has 25603 rows (`recovery.claim_log_rows`), i.e. 3071 durable claim rows have no collected claim record (`recovery.claims_without_ack_record = 3071`). Mechanism (checked in `research/v1_scale/shard.py`): the shard dumps its stats from the SIGTERM handler at the cap, and a claim enters the in-memory list only after its work finishes, so claims in flight at the cap are in the durable log but not in the collected list. The field therefore overlaps other states and cannot be added to `verified`.
- No other number changes, and the verdict stays **not clean** (cap, 2698 busy-timeout errors, 0 wrong results / 0 dependency violations / 0 double accepted acks).

