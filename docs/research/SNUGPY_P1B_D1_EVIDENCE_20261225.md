# SnugPy P1b D1 n=1 evidence (2026-12-25 archive)

Status: **read-only archive of the four completed `p1b-d1-cells1` cells**. This is not a P1 pass and not a claim of verified yield. No new experiment, model call, paid call, benchmark slot, protocol amendment, or raw-data write was performed for this archive.

## Run identity

- Run: `p1b-d1-cells1`; cells `p1-D1-A1-n1-s11`, `p1-D1-A2-n1-s11`, `p1-D1-A3-n1-s11`, `p1-D1-A4-n1-s11`.
- Model: `mansio/nemochonk-nano` in every model call. Lane probe before launch: flash two 60 s timeouts, ergo two 503 responses, nano two 200 responses at about 0.9 s. No silent fallback.
- Runtime: `70d8780457c342e15e411515488d0a6512e57204`; baseline interpreter `10195690f343ffeb576c20e89f4ef5a499d6c6baa632d1d124bab4fa65349312`; matrix pin unchanged.
- Owner scope for this archive is limited to read-only verification of the four existing D1 n=1 cells. G9 and the protocol are unchanged; this archive does not authorize D2, additional D1 runs, or any new experiment.

## Raw-to-summary reconciliation

The committed `research/v1_scale/results/snugpy/p1b-d1-cells1-raw-summary.json` was derived read-only from each cell's `events.jsonl`, `summary.json`, and `MANIFEST_P1.json`; it includes their SHA-256 values. The existing report is committed as `research/v1_scale/results/snugpy/report-p1b-d1-cells1-noiso.json` (SHA-256 `78821c419598e6ff0a34efbb644b29c10b2f56cb6f53f0100c25586818ef9344`). The raw-summary archive SHA-256 is `00729535d2f9b1f43c0555b3e2d339ee73685e0df456bc61895af807e18c0b53`.

| Cell | Stop | Model calls | Proposals | Accepted | Verified | T3 evidence | T4 outcome |
|---|---|---:|---:|---:|---:|---|---|
| A1 n=1 D1 | `max_explore` | 141, all 200 | 7 | 1 | 0 | 6 no_gain; 1 positive | positive candidate rejected: `gate:full_regression` |
| A2 n=1 D1 | `max_explore` | 144, all 200 | 5 | 1 | 0 | 4 no_gain; 1 positive | positive candidate rejected: `gate:full_regression` |
| A3 n=1 D1 | `max_explore` | 141, all 200 | 5 | 1 | 0 | 4 no_gain; 1 positive | positive candidate rejected: `gate:full_regression` |
| A4 n=1 D1 | `max_explore` | 144, all 200 | 5 | 0 | 0 | 5 no_gain | none |
| **Total** | — | **570** | **22** | **3** | **0** | **3 positive candidates** | **3 full-gate rejections** |

All four agent exit-code lists are `[0]`; lost-task lists are empty. Launcher cell checks report `accounting_ok=true`, `prompt_leaks=0`, `key_leak_files=[]`, `runtime_mismatch=0`, `empty_acks=0`, `burst_halt=false`, and zero completed T2 audits in every cell. These are the recorded checks, not a new independent secret scan.

## Gate and caveat record

- **G6 host isolation: report value `false`; scientific host/timing-core affinity UNCONFIRMED.** The existing report includes `G6_host_isolation` in `failed` because `isolation_ok` fails closed without valid operator evidence. Separately, the lambda10 checkout was at `94ec810`, which predates the versioned sampler added by #681. The attempted sampler path did not exist, so the D1 window has no sampler affinity log and actual host/timing-core affinity was not directly observed. An earlier statement that this sampler was recording was incorrect. No G6 pass is claimed.
- **G9 oracle soundness: false as preregistered evidence insufficiency.** Every cell has zero completed T2 audits; audits are sampled on T2 rejection only. No protocol or sampling-rule amendment was made.
- **G10 live agents: false in the generated report because this n=1-only group contains no A3 cell with at least four agents.** The gate implementation requires such a cell to exist (`bool(a3)`). This is not evidence that a multi-agent A3 cell failed; no multi-agent D1 cell has run.
- **Integrity: false** because the full 30-cell matrix is incomplete. This four-cell D1 n=1 group is not represented as a complete matrix.
- G1/G2/G3/G4/G5/G7/G8 are true in the existing report. G5 is the report's scan result, not a new independent key scan.
- Pre/post-Amendment-7 separation remains applicable. No pre- and post-amendment cells are combined into one gate evaluation here.

## Reproduction boundary

Raw run directories remain on lambda10 under `/var/tmp/pding/snugpy-flagship/runs/p1b-d1-cells1/`; they are not copied into Git. The committed JSON files are the report and the derived count/hash archive, not the raw event logs. Independent reproduction requires read-only access to those raw files and the pinned adapter. Paper absorption should wait for the reviewed engineering PR and verified committed artifacts.
