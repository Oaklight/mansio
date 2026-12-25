# N1 formal outcome evidence

## Status and provenance

Coord-core reports a completed deterministic lambda10/A7 run at
`2026-12-25T19:29:38Z` under slot `N1-724-89ef877f`:

- return code `0`; 32 cells; `stopped=false`; `live_calls=0`;
- `formal_mechanism_pass=true`;
- H_N1.1–H_N1.3 supported; H_N1.4 remains a narrow semantic distinction;
- source commit `89ef877f396752b7180b2fcb3344dcad0acc5b8c`; source tree `916bc11b31cd0534d67c1f032e1b149ff94f39e7`;
- output root `/var/tmp/pding/a7/raw/n1-724-89ef877f`.

Verified SHA-256 values:

| Artifact | SHA-256 |
|---|---|
| `raw.json` | `418bc88e9c182314e296019e8cdd422e5f54d2997d511becfd03618b35f854a0` |
| `formal-summary.json` | `8752877164e0775d5d876fe2afcd8b6079cefa7f4519aecae563582723e98c17` |
| `SHA256SUMS` | `0489382fa2244b7fe63cdb24bab970ade422db9af96214c9e2796fdac1da2cac` |

**Verification:** a read-only coordination copy at
`/home/pding/tmp/n1-724-89ef877f-evidence` was verified locally. All 35
manifest entries passed, the 32 cells are present, and the copied files are
byte-identical to that copy. The original lambda10 root was not modified.
The verified artifacts are preserved under `results/formal/`; no existing raw
artifact was overwritten.

## Preserved offline evidence

`offline-raw.json` is unchanged (SHA-256 `fa53fee42847d95239b725d3a76e452e97b186a44596f3a5667c18661f9de246`). The derived
`offline-cell-summary.json` retains every offline cell, including the manual
negative controls and transcript/missing-state mutants. The offline result is
`deterministic mechanism evidence only`; it is not live-model, speed, or
superiority evidence. No rates or secrets are included.

See `formal-outcome.json` for machine-readable provenance and
`formal-cell-summary.json` for the verified per-cell formal metrics. The
`offline-cell-summary.json` preserves the per-cell offline metrics.
