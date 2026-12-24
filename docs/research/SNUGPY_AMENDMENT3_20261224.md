# SnugPy P1 — Amendment 3 (2026-12-24): leak-safe T0 rejection code in the event log

Status: prospective amendment before any P1 matrix cell has run or been evaluated. `p1_matrix.py` is unchanged (pin
`dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed`); no gate, threshold, budget, arm, prompt or verdict
definition changes.

## Trigger
The first live E2E cell (`runs/p1-cells2`, label `p1-D0-A1-n1-s11`, pilot evidence only under Amendment 2) recorded 20
`propose` tool calls and 0 accepted proposals; every proposal was rejected by T0, but the rejection reason was not logged,
so the result could not be diagnosed (model capability vs prompt/schema vs scope).

## Change
- `run_snugpy.propose_code(res)` maps a propose tool result to one short fixed code and `agent_loop` emits one extra event
  after each `propose` tool call: `{"ev": "propose_result", "agent", "task", "code"}`.
- Codes: `accepted`, `already_claimed`, `family_not_allowed`, `proposal_limit`, `t0:<fixed T0 code>` (only the first code
  segment after `t0:`, e.g. `t0:bad_family`, `t0:key_not_allowed`) or `t0:other`; anything else is `error`. The event never
  contains model text, proposal arguments, hashes or held-out terms.

## Data status
- Still no P1 gate or readout evaluated. The cells after this amendment run under its adapter hashes; the pilot cell stays
  excluded (adapter pin mismatch by design). Run id prefix for the next cells: `p1b-`.
