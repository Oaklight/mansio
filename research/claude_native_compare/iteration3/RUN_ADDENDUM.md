# Run addendum — host replication design (frozen before trial 1)

Status: frozen before any live trial; protocol v4 remains the preregistered
basis. This addendum records an explicit, pre-outcome deviation required by
the execution cap ("max 8 trials") and "Buttercup run, Monolith reproduce".

- Cells: 2 arms (N native cross-session messaging, M Mansio durable mailbox)
  x 2 kill phases (K_claim, K_handoff) = 4 cells.
- Fixed seed for all 8 trials: `20261221`.
- Hosts: 4 trials on `oaklight.buttercup` (primary) followed by the same 4
  cells on `oaklight.monolith` (reproduction) = **8 trials total** (the
  preregistered maximum).
- This uses host replication (one replicate per cell per host) instead of a
  second within-host seed. It satisfies the max-8-trial cap and provides a
  cross-host reproduction check; **no within-host seed-variance claim** is
  made. All 4 cells are covered on each host.
- Preflight must pass on both hosts for the same frozen code commit before
  trial 1; preflight probes and any failed/interrupted trials are preserved
  and not counted as success. Invalid probes (no structured claim / no
  fallback kill) are preserved and classified `probe_valid=false`.
- Unknown interrupted-phase cost/tokens stay unknown, never zero; resumed
  reported cost is partial/flagged.
- Raw archives are kept mode-0700 outside git; committed sanitized results
  and manifests are separate from old `results/` and `results_iteration2/`.
