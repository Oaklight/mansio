# SnugPy P1 — Amendment 4 (2026-12-24): prompt v2 (the T0 schema in the prompt)

Status: prospective amendment before any P1 matrix cell has produced an accepted proposal or any gate was evaluated.
`p1_matrix.py` is unchanged (pin `dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed`); no gate, threshold,
budget, arm, allow-list or verdict definition changes.

## Evidence that triggered it
- Amendment 3's `propose_result` event ran in `runs/p1b-cells1` (label `p1-D0-A1-n1-s11`, adapter `48288f06`): the first
  proposal was rejected with `t0:key_not_allowed` (20 model calls, 3 explore tasks before the run was stopped).
- Reading `build_prompt` v1 showed the prompt named the tools and the allowed families, but never listed `ALLOWED_KEYS`
  per family. A model could only guess key names (`config_delta` keys) and every guess outside the T0 allow-list fails.
  This is a prompt/schema defect, not a model-capability result.

## Change (prompt v2)
- `run_snugpy.family_schema(tier)` renders T0's per-family `config_delta` allow-list (F1-F5 keys actually allowed for the
  current difficulty), the F3 `POST_OPS`, the F4 `PACK_OPS`; `build_prompt` now includes it plus short examples for F1/F3/F5
  and the shape of whitelisted flags / configure options. No model text, held-out term or new fact is added to the prompt;
  the evidence digest, transcripts, claim hashes and leak screening are unchanged.

## Data status
- Prompt-v1 live cells (`p1-cells2`, `p1b-cells1`) are **pilot/old-prompt evidence only** and are excluded from P1 gate
  evaluation; `p1b-cells1` is also an incomplete attempt (stopped manually: `stop_reason=agents_exited`, exit 5).
- Cells from now on run under prompt v2 with a new run id (`p1b-cells2…`). Prompt hashes are logged per prompt event as before.
