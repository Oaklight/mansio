# A7 observational archive (harvest, 2026-12-23)

Observational evidence only. This work was coordinated by tmux/cross-session messages, not by Mansio, so it says nothing about Mansio-coordinated engineering. A prospective run is a separate protocol (`research/self_hosted/PROTOCOL.md` on branch `a7/self-hosted-protocol-20261223`).

## Final status of the writer-admission line (wlock): CLOSED AS NEGATIVE
- v2 (`a001f9e5`, fcntl sidecar), v3 (`c073cf06`, FIFO gate), v4 (`934dd95d`, queue above 8 local contenders): each had 0 wrong results / 0 dependency violations / 0 double acks in the A/B cells (the fault block of X1 was NOT run, so X1 is not fully tested), met the sustains-count part of X2 (N=512/1024 sustain where main collapses) and each failed X3 at N=128 (claim-hit p99 v2 1.55-1.80x, v3 1.48-1.55x, v4 1.34-1.41x vs bound 1.10x). Original criteria applied; no post-hoc X3 revision. Details: `NEGATIVE_RESULTS.md`, `PREREGISTRATION.md` (A1, A2).
- No PR; branch `perf/v1-mailbox-writelock-20261223` is kept as evidence.

## Pinned commits and trees
- Baseline main for A/B: `e58a3b1b` (src identical to `5e2401f3`; later main `fb7378f9` adds only research/docs from wal #654).
- Candidates: wlock v2 `a001f9e5`, v3 `c073cf06`, v4 `934dd95d` (lambda10 trees `/var/tmp/pding/a7/trees/wlock-a001f9e5`, `wlock3-c073cf06`, `wlock4-934dd95d`; v3/v4 carry `TREE_HEAD`).
- Other agents' heads at archive time: batch `39254803` (independent review PASS recorded in `REVIEWS.md`), poll `8d131079` (code identical to `b07eb88a`; no PR), wal merged as `fb7378f9` (#654).
- Harness: `ab_driver.py`, `slot.sh` and `slot.log` hashes are in `archive/REMOTE_SHA256_MANIFEST_main_wlock.txt`.

## Raw data and timestamps
- `archive/REMOTE_SHA256_MANIFEST_main_wlock.txt`: sha256 of every json/log/txt under lambda10 `/var/tmp/pding/a7/raw/{profile-main,profile-main2,ab-wlock,ab-wlock3,ab-wlock4}` plus `slot.log`, `ab_driver.py`, `slot.sh`. Raw files stay on lambda10 ext4 (not copied to the repo).
- `archive/slot.log.snapshot`: copy of the shared slot log (start/end timestamps, load averages, commands) at archive time. It includes other teams' job entries.
- Summaries: `results/ab-wlock3-summary.md`, `results/ab-wlock4-summary.md`; v2 and profile results are in `NEGATIVE_RESULTS.md` and `PROFILE.md`.

## Agent trajectories (available only)
- Coordinator session transcript: a local session transcript (path omitted), sha256 prefix `36ebbe3cf4dc52ce` at archive time. Not copied into the repo (contains private context).
- batch, poll, wal agent trajectories: not archived by the coordinator; availability `未确认`. Their branch commits, reports, and review records are the available record.

## Addendum 2026-12-23 18:30Z: poll v2/v3 raw hashes
- `archive/REMOTE_SHA256SUMS_poll_v2_v3`: sha256 of poll v2 and v3 cell JSONs on lambda10 (`raw/perf-a7-poll-20261223-v2`, `-v3`) plus `slot.log` at that time.
- v3 (pause fault rerun and H=20N hub vs indexed_pl) ran on lambda10 tree `perf-a7-poll-8ae57a1e` (poll's local commit; PR #656 head is `215ff38d`, which differs only in `research/a7_poll/run.py`, +2 lines). `src/` of both commits is identical (git-archive hash `6f553f55`), and the tree's `src` file hashes equal those of `perf-a7-poll-b07eb88a`.

## Addendum 2026-12-23 (after 20:36Z): poll v4 re-validation of hub `eb4b1245`
- lambda10 tree `perf-a7-poll-eb4b1245`, slot entries 20:24:06Z–20:36:10Z (all `rc=0`), in `archive/REMOTE_SHA256SUMS_poll_v4.slotlines`. 9 cell JSONs hashed in `archive/REMOTE_SHA256SUMS_poll_v4` (hashes of my read-only copy).
- Provenance check (coordinator, method: file-by-file sha256 of the 11 `src/**/*.py` on lambda10 vs `git show eb4b1245:<file>`): equal. poll's `src_tree 0a01ef38` is the git tree of `src/mansio_v1` at `eb4b1245`. PR head `1e38cd4b` differs from `eb4b1245` only outside `src/` (`git diff` on `src` empty). Per-cell `provenance` fields are empty (known, noted by poll).
- Result (hub only, 3 seeds each, H=0): N=512 3/3 drained, 100% verified, ~258 tps, ready-wait p95 2.35 s; N=1024 3/3 drained, ~467 tps, p95 0.44 s; pause fault N=128 3/3 verified, 0 dep violations, 0 double acks (14–16 stale acks rejected, expected). X1 counters (0 wrong, 0 dependency violations, 0 double acks) hold in these cells and the pause fault passed; the crash fault was not run, so X1's fault block is only partly covered. The N=512/1024 comparison with main (0/3 in `ab-wlock4`, seeds 20261228-30, N=512 block started 15:34Z, N=1024 15:49Z) is a non-interleaved cross-block observation, not an X2 result: X2 requires interleaved cells with H=0 and H=20N.
- X3 CPU gate: **failed, kept failed**. CPU/task 2.1–2.3x vs 1.10x limit (v3 data, N=128/256); not re-run at this head and not reinterpreted. Merge decision rests with the owner.

## Outcome status (2026-12-23, after owner authorization)
- #657 (`claim_first_of` only, exact head `6b6e5dfb`, independent review PASS, CI green, tests on merged tree pass) merged as `fc9e82a0`.
- #656 (hub, exact head eb4b1245 reviewed PASS; X3 CPU gate failed 2.1-2.3x vs 1.10x) closed as a negative result; no production integration. Branch kept.
- #658 (group commit, stacked on #657) stays draft, default OFF, not merged: it lacks an exact-head review and fault block.
- #660 (nits: pin lost-race budget, `_CHUNK == _MAX_RACES` assert, docstring; no behaviour change; exact head `ee2d9d20`, review PASS) merged as `cb8ca0df`.
- #655 (combined evidence head `a8497ccb`) stays draft as the evidence record.
- wlock (v2/v3/v4 writer admission): negative, no PR. Code is on branch `perf/v1-mailbox-writelock-20261223` (not merged).
- Raw per-cell JSON stays on lambda10 `/var/tmp/pding/a7/raw/`; sha256 manifests are in `archive/`.

Note: the manifest of lambda10 paths is named `archive/REMOTE_SHA256_MANIFEST_main_wlock.txt` (not `*SHA256SUMS`) because `scripts/verify_research_artifacts.py` verifies every tracked `*SHA256SUMS` file against repo-relative paths; these entries point at lambda10 files that are not in the repo.

## Addendum 2026-12-24 (A4/A5 logical scale, later merges)
- A4: `SCALE_2048_4096_PROTOCOL.md`, `SCALE_2048_4096_RESULTS.md`, `archive/REMOTE_SHA256_MANIFEST_a4_scale.txt`, `archive/slotlines_a4_scale.txt` merged in #665 (merge `87f08b8f`). Single N=2048 preflight cell, not clean (cap, 23804/24576 verified, 2698 busy-timeout errors); escalation stopped.
- A5: `SCALE_A5_PROTOCOL.md`, `SCALE_A5_RESULTS.md`, `archive/REMOTE_SHA256_MANIFEST_a5_scale.txt` (sha256 of the 3 raw cell JSONs on lambda10 `/var/tmp/pding/a7/raw/scale-a5/`, recomputed on a read-only local copy: equal), `archive/slotlines_a5_scale.txt` (05:02:53Z-05:16:37Z, all `rc=0`). Tree `a5-883826f5`, `TREE_HEAD` `883826f5e55d9c5d04ca922cbf5b29a2914eda84`, `src` hash `841adf08d0e233c9` (= main `87f08b8f`), `research/v1_scale` hash `3b5c519dedb1dd91` (diff vs main: two `--poll-s` lines in `runner.py`), gate ON, fresh seed 20270130. N=1024 (poll 0.04) and N=2048 (poll 0.08) clean and sustained; N=4096 (poll 0.16) not clean (cap, 48164/49152, 298 dead) - stop rule fired, seeds 20270131/32 not run. Negative entry: `NEGATIVE_RESULTS.md`.
- Outcome list additions (verified from GitHub): #655 closed (superseded by #659 evidence), #659 merged `9f514490`, #661 merged `70d87804`, #663 merged `ebc14c34` (explicit opt-in writer gate; additional X4 review waived by owner, recorded in `REVIEWS.md`, waiver not a PASS), #664 merged `1ec6edd5`, #665 merged `87f08b8f`, #658 remains an open draft (default OFF, archived in a PR comment, not merged), #662 closed by #669 (merged `188b7a56`; release/max_attempts boundary wording corrected to max_attempts - 1, boundary test added, no behaviour change). PRs #668 (A5 protocol and results) and #669 merged on 2026-12-24 after CI green.
