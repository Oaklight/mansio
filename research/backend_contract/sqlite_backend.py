"""SQLite WAL reference backend adapter over mansio_v1.mailbox.Mailbox."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mansio_v1.mailbox import (  # noqa: E402
    IdConflict,
    InvalidTransition,
    Mailbox,
    StaleFence,
)
from research.backend_contract.contract_core import (  # noqa: E402
    ContractConflict,
    ContractInvalid,
    ContractStale,
    LeaseClaim,
)


class SqliteReferenceBackend:
    name = "sqlite_wal_mailbox_reference"

    def __init__(self, path: str | Path, *, max_attempts: int = 3) -> None:
        self.path = str(path)
        self.mb = Mailbox(self.path, max_attempts=max_attempts)

    def enqueue(self, message_id: str, recipient: str, body: str, *, sender: str = "") -> None:
        try:
            self.mb.enqueue(recipient, body, sender=sender, message_id=message_id)
        except IdConflict as exc:
            raise ContractConflict(str(exc)) from exc

    def claim(self, recipient: str, owner: str, *, lease_ms: int) -> LeaseClaim | None:
        c = self.mb.claim(recipient, owner, lease_ms=lease_ms)
        if c is None:
            return None
        return LeaseClaim(
            message_id=c.message_id,
            recipient=recipient,
            owner=c.owner,
            fence=c.fence,
            revision=c.revision,
            attempt=c.attempt,
            lease_until_ms=c.lease_until_ms,
            raw=c,
        )

    def ack(self, claim: LeaseClaim, *, result: str = "") -> None:
        try:
            self.mb.ack(claim.raw, result=result)
        except StaleFence as exc:
            raise ContractStale(str(exc)) from exc
        except InvalidTransition as exc:
            raise ContractInvalid(str(exc)) from exc

    def release(self, claim: LeaseClaim) -> None:
        try:
            self.mb.release(claim.raw)
        except StaleFence as exc:
            raise ContractStale(str(exc)) from exc
        except InvalidTransition as exc:
            raise ContractInvalid(str(exc)) from exc

    def get(self, message_id: str) -> dict | None:
        m = self.mb.get(message_id)
        if m is None:
            return None
        return {
            "id": m.id,
            "recipient": m.recipient,
            "status": m.status,
            "fence": m.fence,
            "attempt": m.attempt,
            "revision": m.revision,
            "result": m.result,
        }

    def status(self, message_id: str) -> str | None:
        m = self.get(message_id)
        return None if m is None else str(m["status"])

    def close(self) -> None:
        self.mb.close()
