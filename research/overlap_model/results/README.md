# N2 raw artifacts

Formal lambda10/A7 evidence from slot `n2-725-41a3589a` is preserved under
`formal-41a3589a/`; see `docs/research/N2_OVERLAP_OUTCOME.md` for verdicts,
negative results, original paths, and checksums.  The original A7 artifacts
were not overwritten.

## Offline smoke (not formal evidence)

`offline-smoke/` contains a one-seed, one-profile development smoke run from
implementation commit `23cc0dad9060dd3c8147b50c3b15289ffd568374` with
`source_dirty=false`.  It covers `enforced`, `minimal_global`, `skewed`, and
`disjoint_pool`, plus the membership/single-flight/dependency probes.  All four
48-task trials verified; the intentional global control recorded isolation
violations.  The summary deliberately marks every formal N2 hypothesis
`not_run`; the host is recorded in the raw artifact and is not represented as
lambda10.  These are offline development observations, not a broad fairness
sweep or a replacement for formal cells.

Files and SHA-256 sums are in `offline-smoke/SHA256SUMS`:

- `raw.json`
- `probes.json`
- `summary.json`

Existing negative results in `rq2_matched_baseline` are unchanged.
