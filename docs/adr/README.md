# Mansio v1 architecture decision records

Each ADR records one architectural decision for the independent v1 mainline.
Design-only records do not change runtime behavior until an implementation PR
passes the gates in [MIGRATION.md](../../MIGRATION.md).

ADR numbers are unique; open ADR PRs must not reuse a number. Status values:
`Proposed`, `Accepted`, `Rejected`, `Superseded`.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](0001-identity-and-presence.md) | Identity and presence | Proposed |

Open ADR PRs have agreed unique numbers: `0002` communication semantics
(PR #593, `docs/adr/0002-communication-semantics.md`) and `0003` retention and
record lifecycle (PR #596, `docs/adr/0003-retention-and-record-lifecycle.md`).
Those PRs add their files and should link them in this table when merged.
