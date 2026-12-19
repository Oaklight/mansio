# Mansio v1 architecture decision records

Each ADR records one architectural decision for the independent v1 mainline.
Design-only records do not change runtime behavior until an implementation PR
passes the gates in [MIGRATION.md](../../MIGRATION.md).

ADR numbers are unique; open ADR PRs must not reuse a number. Status values:
`Proposed`, `Accepted`, `Rejected`, `Superseded`.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](0001-identity-and-presence.md) | Identity and presence | Proposed |
| [0002](0002-communication-semantics.md) | Typed record semantics for communication and coordination | Proposed |
| [0003](0003-retention-and-record-lifecycle.md) | Retention and lifecycle for typed records and coordination stores | Proposed |

`0002` was added by PR #593 (merged) and `0003` by PR #596. New ADR PRs must
reserve unique numbers and add their row when merged.
