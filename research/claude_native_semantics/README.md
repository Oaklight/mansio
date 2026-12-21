# Claude native semantics evidence

Read-only capability evidence for the installed Claude Code CLI (v2.1.352) that
supports the independent audit of the three-arm native-Claude vs Mansio vs
hybrid study.

- `NATIVE_SEMANTICS.md`: findings, observed traces, limitations, and protocol
  implications.
- `capture_evidence.py` / `evidence.json`: reproducible read-only capture of CLI
  version/help/probes, installed package hashes, SDK schemas, and official docs
  excerpts (no model calls, no secrets).
- `summarize_traces.py` / `trace_summary.json`: parsed probe traces and hashes.
- `traces/`: raw headless streams, sanitized interactive transcript, teammate
  transcripts, team config snapshot, and pane captures.
- `tests/test_native_semantics_evidence.py`: consistency checks on captured
  evidence and privacy/secret hygiene.
- `AUDIT_CHECKLIST.md`: pre-run protocol review and post-run audit checklist for
  the peer-owned live three-arm branch.

No live literature-review arms are executed in this branch; peer session
`research/claude-native-three-arm` owns live execution. This branch is for
independent native semantics evidence and audit.

Reproduce checks:

```bash
PYTHONPATH=src:. python -m pytest research/claude_native_semantics/tests -q
python scripts/scan_secrets.py --deny-env ROSETTA_API_KEY
```
