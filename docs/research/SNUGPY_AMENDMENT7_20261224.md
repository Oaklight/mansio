# SnugPy P1 — Amendment 7 (2026-12-24): held-out terms out of the agent-readable cfg file; G5 scan scoped to agent-facing artifacts

Status: prospective amendment. `p1_matrix.py` unchanged (pin `dcec2b00…`); no gate, threshold, budget, arm, prompt (v2),
module list or verdict change. G5's pre-registered text is unchanged; the scan now matches its stated scope.

## Evidence that triggered it
`p1_report` over the completed `p1b-cells11` group (4-agent D0, nano) reported `G5_no_heldout_leak: false` although every
cell had `prompt_leaks: 0` and `key_leak_files: []`. Term-by-term localization found two sources:

1. `agN.cfg.json` (process mode) dumped the whole `Cfg`, including `leak_terms` — the four static held-out terms plus the
   eight held-out record checksums. That file is given to the agent process as its argv and is readable by the agent, so
   the held-out checksums were agent-visible even though no rendered prompt ever contained them (`prompt_leaks: 0` in
   every completed cell of `p1b-cells7/9/11`).
2. `MANIFEST_P1.json` names the held-out kit files and the P0 held-out record because the pin amendment requires those
   pins. G5's pre-registered scope is "events, agent outputs, ledger or evidence store" plus rendered prompts; the pin
   manifest is the auditor's own harness-written file, not an agent-facing artifact, so scanning it could never pass.

## Change (adapter only)
1. `run_snugpy.run` writes `agN.cfg.json` without `leak_terms` (same exclusion the `start` event already had).
2. `live_agent.ensure_leak_terms` recomputes the identical term set inside the agent process from the committed P0
   held-out record (`run_p1.P0_DIR`, a code constant, not config), so prompt scanning is unchanged. Offline dry tests
   inject a term set through the dry config (`dry["leak_terms"]`), the same pattern as `fail_first`/`raise_with_env`;
   a live run never sets `dry`.
3. `p1_report.leak_scan` skips `MANIFEST_P1.json` (harness-written pin file) and keeps every other file in scope,
   including `agN.cfg.json` — a term hit there is now a real regression. Oracle raw logs stay skipped as before.

## Data status
- Cells produced before this amendment (`p1b-cells7`, `p1b-cells9`, `p1b-cells11`, and the aborted `p1b-cells8`) keep
  their original files unchanged. Their cfg files do contain the held-out terms (disclosed here); their
  `prompt_leaks: 0` shows no term reached a rendered prompt. Reports over those cells must be read with this caveat,
  and their adapter pin differs from the post-amendment adapter by design.
- Post-amendment cells run under a new run id (next: `p1b-cells12`, 8-agent D0 group). No gate or readout was evaluated
  as PASS before this amendment; the earlier `G5: false` was a finding, not a waived pass.
- Targeted tests: 102 passed across `test_snugpy_p1.py`, `test_snugpy_p1fix.py`, `test_snugpy_backend.py`,
  `test_snugpy_assets.py`, `test_snugpy_review03298f02.py` (offline dry; no network, no build), including new tests
  `test_agent_cfg_file_never_carries_leak_terms` and `test_leak_scan_skips_only_the_harness_pin_manifest`.
