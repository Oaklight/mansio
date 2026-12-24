# A6 post-optimization Stage A results (lambda10)

Status: `已完成` (96/96 cells), `已验证` by `verdicts_a6.py` (rules frozen in `PREREGISTRATION.md` amendment A6 and the script committed before the campaign finished). Machine-readable: `results/a6_verdicts.json` (includes the sha256 of every raw cell and the C0-overlap sensitivity).

## Provenance and completeness
- Host `lambda10` for every cell; pinned `taskset -c 0-11 nice -n 10`; node-local ext4.
- Optimized tree `opt`: git `2c43504`, `src/mansio_v1` tree `9441b16...` (= `main` after PR #645, source `3570e65`), clean. Control tree `ctrl`: git `15e97fc`, `src` tree `f6d2e9b...` (baseline `3bd4c64`), clean. Same harness commit apart from the `src` swap.
- 96 cells = `po_main` 36 (opt) + 12 (ctrl, mansio N=128/256) + `po_faults` 18 (opt) + 6 (ctrl) + `po_poll250` 24 (opt); 0 harness errors, none missing or unexpected.
- Raw archive `raw-a6.tar.gz` sha256 `082a85674d306e2e8c39b564a8287e9c34baf0d9d1b4752a028f2ad39d49dc84` (lambda10 and the coordinating host agree). Raw cells are not in git; per-cell sha256 is in `a6_verdicts.json:raw_sha256`.
- Original (baseline-source) Stage A data is untouched: `results/summary.*`, `results/verdicts.json`.

## Verdicts (medians over seeds; poll-250 block has 2 seeds)
- **O1 correctness: supported.** 83 drained cells: 0 wrong results, 0 dependency violations, 0 double-accepted acks, 0 missing rows, all verified. 13 cells did not drain (`infeasible_early`): `opt` mansio N=1024 (10 cells) and `ctrl` mansio N=256 H=20N (3 cells); none had a wrong result.
- **O2 history independence: supported.** Optimized `mansio` sustained ceiling is 256 at both H=0 and H=20N, for poll 20 ms and 250 ms (original source: 128 at H=0 and 32 at H=20N). N=1024 is not sustained (all 10 cells `infeasible_early`, host-CPU-limited, 0 or near-0 verified tasks). `indexed_pl` sustains 1024 at 20 ms for both H; at 250 ms it sustains 1024 at H=0 and not at H=20N (ready-wait over 4 s in at least one seed).
- **O3 matched baseline (`indexed_pl`): headline "not competitive" is met at H=0** (20 ms and 250 ms) and at H=20N/250 ms, and is not met at H=20N/20 ms. At N=128 and 256 the difference is in claim-hit p99 and CPU per task, not throughput:

| N | H | peak-5 s tasks/s (mansio opt / indexed_pl) | claim-hit p99 ms | ready-wait p95 ms | CPU ms/task |
|---|---|---|---|---|---|
| 128 | 0 | 67.0 / 67.0 | 137.5 / 84.4 | 1582 / 1579 | 13.4 / 6.6 |
| 256 | 0 | 130.6 / 131.0 | 624 / 213 | 2076 / 1814 | 11.9 / 6.4 |
| 128 | 20N | 67.4 / 67.4 | 144 / 80 | 1608 / 1607 | 13.4 / 7.3 |
| 256 | 20N | 130.6 / 130.2 | 513 / 213 | 2024 / 1892 | 12.1 / 6.3 |
Rounding rule for the integer displays in this file: nearest integer of the committed median in `results/a6_verdicts.json` (round half up); one-decimal displays are the median rounded to one decimal. Corrected 2026-12-24 after an independent provenance check of the raw archive: N=256 H=20N claim-hit p99 513.4712115893083 displays as 513 (was 514) and ready-wait p95 B_med 1892.4553394317627 as 1892 (was 1893). No raw value, verdict or committed JSON changed.
At N=1024 mansio did not complete, so "worse" there means it did not finish within the early-stop rule on this host. This is a result about this harness, workload and host; the perf report's own H3' verdict (not supported) is consistent with it.
- **O4 optimized vs original source (same host, same harness, paired seeds), N=128 and 256, H=0 and 20N:** better on all four metrics in all four configurations, except N=128 H=0 throughput (no consistent difference). Examples (original -> optimized): N=256 H=20N claim-hit p99 15,623 -> 513 ms, ready-wait p95 30,666 -> 2,024 ms, CPU/task 529 -> 12.1 ms, peak-5 27 -> 131 tasks/s; N=128 H=0 CPU/task 116 -> 13.4 ms. The control `mansio` cells at N=256 were host-CPU-limited and the 3 H=20N seeds ended `infeasible_early`.
- **O5 fault recovery: supported in all 8 groups (opt mansio/indexed/indexed_pl and ctrl mansio; crash and pause).** Every fault cell: all tasks verified, none dead, 0 double-accepted acks, 15-20 reclaims for 15-16 in-flight claims; reclaim-delay p95 after lease expiry per seed at most 3.81 s (limit 5 s). The crash cells are now measured (the durable claim log fixed the earlier gap: original crash cells recorded 0 reclaims). Pause cells: stale acks rejected (15-16 per cell).
- **Host CPU:** shard CPU peaked at about 11.1 of 12 allowed cores in the heavy cells. `host_cpu_limited` was set for `opt` mansio N=1024 (all seeds, both polls) and `ctrl` mansio N=128 H=20N, N=256 H=0/20N; it was not set for `opt` mansio at N=128/256.

## C0 overlap sensitivity (computed)
The live C0 run (nice 19, ~4% of one core) overlapped three A6 cells (`a6_overlap.json`). Recomputing O1-O5 without them changes two verdict fields, no headline: O3 at H=0/20 ms the list of N with at least 3 worse metrics goes from {256,1024} to {128,256,1024} (headline unchanged: met); O4 at N=128/H=0 peak-5 goes from "no consistent difference" to "better". Treat these two fields as interference-sensitive; the overlap audit showed no visible deviation in the overlapped cells themselves.

## Limits
One host and shared-load window (load average before cells varied; other tenants `未确认`); 2-3 seeds; thread-per-agent harness with fixed 2 s mean work; claims apply to this workload family only. Not evidence of general superiority over a competent minimal queue.

## Review notes (PR #649)
Reclaim delay is computed from successive claims of the same task in the durable claim log. The shard workload never releases or nacks tasks, so in the fault cells every successive pair is a lease expiry; across the 24 fault cells the smallest median delay is 0.07 s (positive). After review fixes (`verdicts_a6.py` id handling, `history_independent` for missing ceilings) the verdict output was regenerated and is byte-for-byte identical in content to the committed `a6_verdicts.json`.
