# Session handoff — scale evaluation (written 2026-12-23, before the C0b re-run)

State of record (verify before acting; nothing here replaces the evidence files):
- main = e9ea9b0 (PRs #645 perf, #647 Stage A/B, #649 A6/C0/C0b harness). Open: #650 (audit docs, head acae8c8e8fd3b26899336908b83ce2bd1054b5a9).
- Stage A original (144 cells) and A6 (96 cells) are done and independently re-verified (research/v1_scale/results/a6_independent_verification.txt). Raw archives: raw-l10 sha256 5bfc1543...d06a, raw-a6 sha256 082a8567...dc84 (lambda10 /var/tmp/pding/mansio-v1-scale and l10-archive*).
- C0 (49 calls) done; C0b first attempt: only arm S valid for correctness, P4 invalid; kept unchanged in research/v1_scale/results/stage_c/c0b/ (see INVALID_ARMS.md).
- Owner operations confirmation (user-provided, not independently verified): the Luna anomaly came from a model setting on one upstream lane and has been fixed.
- Owner authorization (2026-12-23): independent review of exact merged heads (#647 bcef97a, #649 6bc9d6d) and #650; small recovery validation; full C0b re-run (S,P4,H4,H4x) on lambda10 in a NEW directory, cumulative 1 USD estimated budget, token records, no price verification.
- Rules: formal runs only on lambda10 (hostguard.py); key only via ssh -T stdin into a process env (source ~/projects/llm-rosetta/.env, ROSETTA_API_KEY only); never print or store; do not restart or duplicate runs; no paid model calls beyond the approved C0b re-run.
- Paper side: session "Mansio paper system-narrative rewrite" waits for the audited handoff; send via SendMessage after the re-run and reviews.
