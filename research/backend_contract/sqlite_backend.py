"""SQLite WAL reference backend adapter over mansio_v1.mailbox.Mailbox."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from contextlib import contextmanager  # noqa: E402
from typing import Any, Iterable, Iterator  # noqa: E402

from mansio_v1.mailbox import (  # noqa: E402
    Claim as MailboxClaim,
    IdConflict,
    InvalidTransition,
    Mailbox,
    MailboxError,
    NotFound,
    OutgoingMessage as MailboxOutgoingMessage,
    RevisionConflict,
    StaleFence,
)
from research.backend_contract.contract_core import (  # noqa: E402
    ContractConflict,
    ContractInvalid,
    ContractNotFound,
    ContractStale,
    LeaseClaim,
    OutgoingMessage,
)


def _raise_contract(exc: MailboxError) -> None:
    if isinstance(exc, (StaleFence, RevisionConflict)):
        raise ContractStale(str(exc)) from exc
    if isinstance(exc, IdConflict):
        raise ContractConflict(str(exc)) from exc
    if isinstance(exc, NotFound):
        raise ContractNotFound(str(exc)) from exc
    if isinstance(exc, InvalidTransition):
        raise ContractInvalid(str(exc)) from exc
    raise ContractInvalid(str(exc)) from exc


def _mailbox_claim(claim: LeaseClaim) -> MailboxClaim:
    if isinstance(claim.raw, MailboxClaim):
        return claim.raw
    return MailboxClaim(
        message_id=claim.message_id,
        recipient=claim.recipient,
        sender="",
        body="",
        owner=claim.owner,
        fence=claim.fence,
        revision=claim.revision,
        attempt=claim.attempt,
        claimed_at_ms=0,
        lease_until_ms=claim.lease_until_ms,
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

    def claim_specific(
        self, message_id: str, recipient: str, owner: str, *, lease_ms: int
    ) -> LeaseClaim | None:
        c = self.mb.claim_specific(message_id, recipient, owner, lease_ms=lease_ms)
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

    def renew(self, claim: LeaseClaim, *, lease_ms: int) -> LeaseClaim:
        if not isinstance(claim, LeaseClaim):
            raise TypeError("claim must be a LeaseClaim")
        try:
            c = self.mb.renew(_mailbox_claim(claim), lease_ms=lease_ms)
        except MailboxError as exc:
            _raise_contract(exc)
            raise AssertionError("unreachable")
        return LeaseClaim(
            message_id=c.message_id,
            recipient=c.recipient,
            owner=c.owner,
            fence=c.fence,
            revision=c.revision,
            attempt=c.attempt,
            lease_until_ms=c.lease_until_ms,
            raw=c,
        )

    def supersede(
        self, message_id: str, body: str, *, expected_revision: int
    ) -> None:
        try:
            self.mb.supersede(message_id, body, expected_revision=expected_revision)
        except MailboxError as exc:
            _raise_contract(exc)

    def ack(self, claim: LeaseClaim, *, result: str = "") -> None:
        try:
            self.mb.ack(_mailbox_claim(claim), result=result)
        except MailboxError as exc:
            _raise_contract(exc)

    def release(self, claim: LeaseClaim) -> None:
        try:
            self.mb.release(_mailbox_claim(claim))
        except MailboxError as exc:
            _raise_contract(exc)

    def ack_with_messages(
        self,
        claim: LeaseClaim,
        *,
        result: str = "",
        next_messages: Iterable[OutgoingMessage] = (),
    ) -> None:
        if not isinstance(claim, LeaseClaim):
            raise TypeError("claim must be a LeaseClaim")
        drafts = tuple(next_messages)
        for draft in drafts:
            if not isinstance(draft, OutgoingMessage):
                raise TypeError("next_messages entries must be OutgoingMessage")
        converted = [
            MailboxOutgoingMessage(
                recipient=draft.recipient,
                body=draft.body,
                message_id=draft.message_id,
                sender=draft.sender,
            )
            for draft in drafts
        ]
        try:
            self.mb.ack_with_messages(
                _mailbox_claim(claim), result=result, next_messages=converted
            )
        except MailboxError as exc:
            _raise_contract(exc)

    @contextmanager
    def fenced_transaction(self, claim: LeaseClaim) -> Iterator[Any]:
        if not isinstance(claim, LeaseClaim):
            raise TypeError("claim must be a LeaseClaim")
        try:
            with self.mb.fenced_transaction(_mailbox_claim(claim)) as conn:
                yield conn
        except MailboxError as exc:
            _raise_contract(exc)

    def get(self, message_id: str) -> dict | None:
        m = self.mb.get(message_id)
        if m is None:
            return None
        return {
            "id": m.id,
            "recipient": m.recipient,
            "sender": m.sender,
            "body": m.body,
            "status": m.status,
            "fence": m.fence,
            "attempt": m.attempt,
            "revision": m.revision,
            "claim_owner": m.claim_owner,
            "lease_until_ms": m.lease_until_ms,
            "result": m.result,
        }

    def status(self, message_id: str) -> str | None:
        m = self.get(message_id)
        return None if m is None else str(m["status"])

    def close(self) -> None:
        self.mb.close()
