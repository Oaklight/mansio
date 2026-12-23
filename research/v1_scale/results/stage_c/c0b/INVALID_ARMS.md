# Validity of the preserved C0b arms (nothing deleted)

| arm | validity | reason |
|---|---|---|
| S | correctness valid (12/12 verified by the hidden-test oracle, 0 empty acks); **wall-clock invalid as a serial comparator** | 11 of 12 `main` calls were wasted anomalous responses and the repair path ran for 11 tasks |
| P4 | **invalid** (0/12; run ended after 6 s) | all 4 agents refused by the token cap that phantom reservations had exhausted; no model result |
| H4, H4x | not run | halt rule |
No parallel-vs-serial, handoff or cost statement may be derived from these files. They are kept unchanged as the record of what happened; see `README.md` for the analysis.
