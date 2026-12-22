# RQ2 deterministic matched baseline — balanced membership, equal capacity

Status: **PREREGISTERED / FROZEN BEFORE RUN** (see
`PREREGISTRATION.md`). This directory contains a bounded deterministic
matched-baseline fairness experiment for RQ2: regular 6-agent × 3-project
membership graph (agent degree 2, project degree 4), equal per-project task
count and simulated work (48 tasks; 16/project; 160 ms/project), two workload
profiles (`uniform`, `stage_skew`), five fixed seeds, four matched protocols
(`minimal_project`, `fair_sqlite`, `mansio`, and non-compliant
`minimal_global` positive control), and Buttercup/Monolith replication with
the same frozen commit. No paid model or network calls are used.

Hypotheses, metrics, isolation-violation taxonomy, per-project service,
starvation, throughput and latency definitions, seeds, and decision rules are
in `PREREGISTRATION.md`. The audit of existing RQ2 experiments is in
`docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md`.

Raw JSON and analysis summary will be committed under `results/` with
SHA-256 checksums once the frozen-commit runs finish; no result is invented.
