# p1b-cells8 raw-to-doc reconciliation (2026-12-24, read-only)

Raw `runs/p1b-cells8/p1-D0-A3-n1-s11/events.jsonl`, SHA-256 `e2912b4c00452dbe146c7ed0d44fbb2420c1d80227c4ecd4e4b8529e0bbf8751`: 66 records; 19 `model_call` = **6 status 200 + 13 status 502**, 6 `call`, 13 `call_error`. `errors.jsonl`, SHA-256 `c1e7298fbc622132609b771f03c6998366f670a46e01189d8a2de58a440b54d8`: 13 status 502. No `summary.json`.

The `4x200 + 15x502` entry in `logs/p1b-evidence-20261224.md` and `logs/lane-health-postreboot.txt` does not match these preserved raw events. The original split provenance is **unconfirmed**: the raw sequence is not a prefix matching 4/15 (200s occur at event lines 52 and 56, followed by 502s at lines 61 and 64), and the raw mtime postdates the launch log. No cause is inferred.

The two `propose_result=accepted` records are T0 tool outcomes, not T3 acceptance; cells8 has no proposal, evidence, accept or final event and does not change the summarized accepted/verified totals.

Independent read-only recomputation by the paper session found the same raw counts and unchanged before/after hashes. No rerun, model call, paid call or benchmark slot was performed for this reconciliation. Existing lambda evidence and lane-note files remain byte-identical to their pre-reconciliation SHA-256 values; this is a new note.
