# Session handoff — scale evaluation (written 2026-12-23, before the C0b re-run)

State of record (verify before acting; nothing here replaces the evidence files):
- main = 5e2401f at the time of writing (PRs #645 perf, #647 Stage A/B, #649 A6/C0/C0b harness at e9ea9b0, then #648 graceful-exit evidence). Open: #650 (audit docs; its head moves, see the PR; it also shows the #648 files because its base is e9ea9b0). C0b2 rerun: branch research/v1-scale-c0b2-20261223 (frozen 7e54e53, src tree 9441b16 = A6 source, not main's current src e56ad26).
- Stage A original (144 cells) and A6 (96 cells) are done; A6 (not the original 144 cells) was recomputed by an author-written second implementation (research/v1_scale/results/a6_independent_verification.txt), which is not an external verification. Raw archives: raw-l10 sha256 5bfc1543...d06a, raw-a6 sha256 082a8567...dc84 (lambda10 /var/tmp/pding/mansio-v1-scale and l10-archive*).
- C0 (49 calls) done; C0b first attempt: only arm S valid for correctness, P4 invalid; kept unchanged in research/v1_scale/results/stage_c/c0b/ (see INVALID_ARMS.md).
- Owner operations confirmation (user-provided, not independently verified): the Luna anomaly came from a model setting on one upstream lane and has been fixed.
- Owner authorization (2026-12-23): independent review of exact merged heads (#647 bcef97a, #649 6bc9d6d) and #650; small recovery validation; full C0b re-run (S,P4,H4,H4x) on lambda10 in a NEW directory, cumulative 1 USD estimated budget, token records, no price verification.
- Rules: formal runs only on lambda10 (hostguard.py); key only via ssh -T stdin into a process env (owner-held key file, one entry only); never print or store; do not restart or duplicate runs; no paid model calls beyond the approved C0b re-run.
- Paper side: session "Mansio paper system-narrative rewrite" waits for the audited handoff; send via SendMessage after the re-run and reviews.


## Update after the C0b2 rerun (2026-12-23 08:35Z)
C0b2 finished: recovery gate passed, S/P4/H4/H4x all_done 12/12, cumulative 0.123 USD (estimate). Evidence on branch `research/v1-scale-c0b2-20261223` (`results/stage_c/c0b2/`). Independent exact-head reviews of #647/#649/#650 are recorded in `REVIEW_RECORD_647_649.md` with `research/v1_scale/ERRATA_20261223.md`. Nothing is running on lambda10. Open owner decisions: C1 (8/32/128 same-workload, needs spend approval), merge of #650 and the C0b2 PR.
