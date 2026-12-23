# A7-wal screening at N=256, H=20N (lambda10): negative result

Status: screening `已完成` and `已验证` for the 11 original cells (1 seed, N=256, H=20N); confirmation `跳过` by the preregistered rule.
Raw: `results/screen-n256-r2/` (11 cell JSONs, suite log, `SUMMARY.txt`; the earlier invalid logs are kept as `INVALID-modulenotfound-*.log`).

## Provenance
Slot `wal-screen-n256-r2`, 2026-12-23 12:41:06Z to 12:50:25Z, via `slot.sh`, `taskset -c 0-11 nice -n 10`, node-local ext4, Python 3.12.16, SQLite 3.54.1.
Tree head `e8f2e0d1e0053d76aec17ad9dbe82e968737356b`; `src` tree sha256 `a4b9c6968b49f15f308abb3a279459602658a7f53c8ac5011a8a251bb8616800`
(identical to main `5e2401f3` src, git tree `bafa3be6`). No production code was changed in this study.

## Incident record
1. `wal-screen1`, `screen2`, `screen-n256` (first), `screen-n512`: invalid / never run. Cause: `suite.py` used `parents[3]` as repo root, so cwd and
   `PYTHONPATH` were wrong (`No module named research`); `check=False` made the suite exit 0 and the slot logged rc=0 after one second. Fixed in `e8f2e0d1`.
2. `wal-screen-n256-r2` logged `rc=1`. All 11 cells ran, drained and verified (valid data). The failure was my new output-existence check: its glob
   `...-s{seed}-*.json` did not match the real file name `...-s{seed}.json`. Harness-only checker bug, fixed after the run (glob test added). No cell is missing,
   so no rerun is needed within the original scope.

## Results (medians not applicable: 1 seed per variant; `stock` vs `base` spread shows the noise floor)
All 11 cells: drained, 3072/3072 verified, 0 wrong results, 0 dependency violations, 0 double-accepted acks, not host-CPU-limited.

| variant | tps | peak-5s | claim-hit p50 / p99 ms | ready-wait p95 ms | lock calls / max s / >5 ms | WAL max MB | commit mean / max ms | CPU ms/task | RSS MB |
|---|---|---|---|---|---|---|---|---|---|
| stock (no instrumentation) | 91.7 | 136.0 | 1.27 / 466 | 1655 | 8921 / 0.52 / 748 | 4.23 | n/a | 14.2 | 327 |
| base | 90.1 | 135.4 | 1.27 / 466 | 1713 | 8926 / 0.51 / 776 | 4.25 | 0.49 / 5.4 | 13.9 | 327 |
| ac4000 | 90.3 | 136.4 | 1.27 / 594 | 1838 | 8940 / 0.62 / 777 | 15.17 | 0.48 / 4.7 | 13.3 | 329 |
| ac16000 | 89.2 | 135.6 | 1.27 / 513 | 1688 | 8883 / 0.55 / 753 | 15.80 | 0.48 / 5.2 | 13.8 | 326 |
| ckthread16 | 92.2 | 136.4 | 1.27 / 539 | 1779 | 8907 / 0.57 / 757 | 15.70 | 0.49 / 4.7 | 14.0 | 325 |
| ckthread64 | 89.3 | 136.6 | 1.27 / 466 | 1737 | 8904 / 0.47 / 753 | 15.83 | 0.48 / 30.2 | 14.3 | 328 |
| cache256 | 92.5 | 137.0 | 1.27 / 513 | 1689 | 8951 / 0.55 / 796 | 4.23 | 0.49 / 14.2 | 13.6 | 328 |
| cache64 | 92.3 | 135.6 | 1.33 / 539 | 1719 | 8962 / 0.56 / 781 | 4.21 | 0.49 / 5.4 | 14.0 | 312 |
| jsl64 | 89.5 | 136.0 | 1.33 / 444 | 1687 | 8901 / 0.50 / 762 | 4.21 | 0.52 / 5.7 | 14.3 | 333 |
| partial (hot/cold index) | 92.0 | 137.4 | 1.40 / 539 | 1763 | 9156 / 0.56 / 984 | 4.21 | 0.54 / 8.3 | 13.6 | 344 |
| sync_normal (DIAGNOSTIC ONLY) | 90.6 | 134.8 | 0.78 / 383 | 1587 | 8853 / 0.41 / 644 | 4.23 | 0.12 / 17.0 | 13.4 | 325 |

## Reading (inference from one seed; no variant reaches the preregistered 20% bar)
- COMMIT is cheap on this host: mean 0.49 ms, worst 5.4 ms in `base`, no commit at or above 50 ms in any variant. With the default `wal_autocheckpoint`, the WAL
  stays near 4 MB at N=256, H=20N, so the in-commit checkpoint tail is small. There is no checkpoint tail to remove at this scale.
- Larger checkpoint intervals (ac4000, ac16000) and a checkpointer thread (ckthread16/64) make the WAL 3.6-3.7x larger (15.2-15.8 MB vs 4.25 MB) and buy nothing: same
  tps, no better tail (claim-hit p99 466 to 594 ms vs 466, within the noise floor). Negative result; the thread variants reported 0 checkpoint runs because the
  16 MB trigger sits at the edge of observed sizes (a checkpoint thread never fired), so these arms behave like a no-checkpoint arm (as do ac4000/ac16000, see addenda) and are not a test of an active checkpointer.
- Cache size: `cache64` lowers summed shard RSS 327 to 312 MB (-4.6%), `cache256` no change. Below the 20% bar. Connection count (256 per tree) dominates, not page cache.
- `partial` hot/cold index: no gain; 2.6% more lock calls and 27% more slow (>5 ms) lock waits than `base` in this single seed (inference: not distinguishable
  from noise without more seeds). RSS +5%.
- `sync_normal` (diagnostic, never a candidate): commit mean 0.12 vs 0.49 ms and claim-hit p99 383 vs 466 ms (-18%), peak-5s unchanged. Even removing the fsync cost moves
  tps by <1%, which agrees with the coordinator's profile: write admission, not durability, limits N=512+.
- Instrumentation overhead: `stock` vs `base` tps 91.7 vs 90.1, claim-hit p99 466 vs 466, within noise.
- Noise floor: spread of claim-hit p99 across variants is 383-594 ms with no identifiable cause; single-seed differences below ~25% are not interpretable (the addenda treat ac4000's +27% p99 as noise too).

## Decision
Per the preregistered rule (Amendment 1), no variant moves commit tail, WAL size or RSS by >= 20% in a good direction, so no confirmation run (H=0, 3 seeds) and no production
change are justified. The N=512 screen is dropped because the coordinator's wlock v2 result showed that N=512 can drain with the same FULL/WAL settings. FULL durability
is unchanged. Open limits: one seed, one host window, N=256 only, `ckthread` arms did not exercise an active checkpointer, WAL size at N=512+ not measured.

## Evidence integrity
- All 16 raw files (11 cell JSONs, `screen-n256-r2.log`, 4 `INVALID-*` logs) were hashed on lambda10 (`REMOTE_SHA256SUMS`) and in this repo after copying; every hash matches (checked 2026-12-23).
  `SHA256SUMS` in the results directory covers the repo copies plus `SUMMARY.txt`. The per-shard `events.json.gz` archives stay on lambda10 (`/var/tmp/pding/a7/work-wal/events`) and are not in git;
  each cell JSON records their sha256 (`events_sha256`).
- Provenance file on lambda10: `/var/tmp/pding/a7/trees/wal-e8f2e0d1/PROVENANCE.txt`. Cell JSON `provenance.git_head/src_tree` are empty because the tree was a `git archive` without `.git`; use the hashes above.
- The `a7` block in each cell JSON is written by `research/a7_wal/run.py` (commit timing, 1 Hz WAL size); `stock` has no `a7` shard counters by design.

## Protocol as run (no deviation except the listed bug fixes)
`research/a7_wal/PREREGISTRATION.md` plus Amendment 1; cells shuffled with seed 20261223; seed 20261201; N=256, H=20N, poll 20 ms, lease 8 s, `mansio` system, shards K=8, cap 150 s.
Deviations: (a) N=512 screening dropped before running (coordinator evidence); (b) H=0 and 3-seed confirmation not run because no variant passed the screen; (c) suite checker bugs described above, fixed in `e8f2e0d1` and `4de4b318`, never affected cell execution.

## Review addenda (independent exact-head review of `e7bba971`, verdict PASS with nits; the reviewer re-derived the table rows from the raw JSONs for that head)
- `ac4000`, `ac16000`, `ckthread16`, `ckthread64`: WAL p50 = p99 = max (15.2-15.8 MB), below the 4000-page (~16.4 MB) and 16 MB triggers, so **none of the four arms ever checkpointed**.
  They test "no checkpoint at all", not a tuned checkpoint policy. The WAL metric is a file-size high-water mark (the WAL file does not shrink), so it measures peak size, not run-time growth.
- `jsl64`: `journal_size_limit` = 64 MiB while the WAL peaked at 4.2 MB, so it cannot truncate anything; the arm is null by construction.
- Noise: single-seed claim-hit p99 ranges 383-594 ms across arms, including `sync_normal`. Its -18% p99 and `ac4000`'s +27% p99 are both inside that range and are not signal. The
  `sync_normal` commit-mean drop (0.12 vs 0.49 ms) is the only effect larger than the noise and is a diagnostic about fsync cost, not a candidate. The p99 values look bucketed (coarse histogram; inference, not checked in code).
- Commit p99/p999 columns in the cell JSONs are degenerate: commits under the 2 ms sampling floor count as 0, so only mean and max are used. `ckthread64` (30.2 ms) and `cache256` (14.2 ms) show larger single max commits without any checkpoint
  having run, which also points to host noise rather than a policy effect.
- Preregistration references: `research/a7_perf/PROFILE.md` and `research/a7_perf/PREREGISTRATION.md` (X1-X4) live on branch `perf/v1-mailbox-writelock-20261223` (commits `1d0b20b4`, `a8e0e995`), not on main.
  **Amendment 2 (post-hoc record: the decision was taken before any a7-wal data existed, per the coordinator thread, but this text was only committed after the run; git cannot confirm the earlier timing; `PREREGISTRATION.md` itself still lists N=512):** N=512 screening was dropped because the coordinator's profile showed a write-admission collapse and its wlock v2 run drained N=512 with the same FULL/WAL settings. This changes the primary-metric scope from N=512+256 to N=256.
- `INVALID-modulenotfound-screen-n512.log` and `screen1`/`screen2` logs are empty files from queued launches that failed or were cancelled; they are kept as failed-launch records.
