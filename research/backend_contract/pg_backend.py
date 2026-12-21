"""PostgreSQL shared-database experimental backend for the same contract.

This is an alternative backend implementation used to test that the L1 storage
contract is not tied to SQLite WAL. It uses PostgreSQL transactions, row locks,
and a per-recipient transaction-scoped advisory lock for claim serialization.
It has been exercised only against a local loopback PostgreSQL container; it is
not evidence for a production multi-host deployment.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable, Iterator

import psycopg

from research.backend_contract.contract_core import (
    ContractConflict,
    ContractInvalid,
    ContractNotFound,
    ContractStale,
    LeaseClaim,
    OutgoingMessage,
)

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS contract_messages (
        id TEXT PRIMARY KEY,
        recipient TEXT NOT NULL,
        sender TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending','claimed','acked','dead')),
        revision INTEGER NOT NULL DEFAULT 1,
        attempt INTEGER NOT NULL DEFAULT 0,
        fence INTEGER NOT NULL DEFAULT 0,
        claim_owner TEXT,
        claimed_at_ms BIGINT,
        lease_until_ms BIGINT,
        acked_at_ms BIGINT,
        result TEXT,
        created_at_ms BIGINT NOT NULL,
        updated_at_ms BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_contract_messages_inbox ON contract_messages(recipient, status)",
)


class PgBackend:
    name = "postgresql_shared_db_experiment"

    def __init__(self, dsn: str, *, max_attempts: int = 3) -> None:
        self.conn = psycopg.connect(dsn, autocommit=False)
        self.max_attempts = max_attempts
        with self.conn.transaction():
            for stmt in SCHEMA:
                self.conn.execute(stmt)

    def _now_ms(self) -> int:
        row = self.conn.execute(
            "SELECT floor(extract(epoch from clock_timestamp()) * 1000)::bigint"
        ).fetchone()
        return int(row[0])

    def enqueue(self, message_id: str, recipient: str, body: str, *, sender: str = "") -> None:
        with self.conn.transaction():
            self.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", (f"msg:{message_id}",)
            )
            row = self.conn.execute(
                "SELECT recipient, sender, body FROM contract_messages WHERE id = %s",
                (message_id,),
            ).fetchone()
            if row is not None:
                if row == (recipient, sender, body):
                    return
                raise ContractConflict(message_id)
            now = self._now_ms()
            self.conn.execute(
                "INSERT INTO contract_messages (id, recipient, sender, body, status, "
                "created_at_ms, updated_at_ms) VALUES (%s, %s, %s, %s, 'pending', %s, %s)",
                (message_id, recipient, sender, body, now, now),
            )

    def claim(self, recipient: str, owner: str, *, lease_ms: int) -> LeaseClaim | None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self.conn.transaction():
            self.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", (f"claim:{recipient}",)
            )
            now = self._now_ms()
            self.conn.execute(
                "UPDATE contract_messages SET status = CASE WHEN attempt >= %s THEN 'dead' ELSE 'pending' END, "
                "revision = revision + 1, claim_owner = NULL, claimed_at_ms = NULL, "
                "lease_until_ms = NULL, updated_at_ms = %s "
                "WHERE recipient = %s AND status = 'claimed' AND lease_until_ms <= %s",
                (self.max_attempts, now, recipient, now),
            )
            row = self.conn.execute(
                "SELECT * FROM contract_messages WHERE recipient = %s AND status = 'pending' "
                "ORDER BY created_at_ms, id LIMIT 1 FOR UPDATE",
                (recipient,),
            ).fetchone()
            if row is None:
                return None
            cols = [d.name for d in self.conn.execute(
                "SELECT * FROM contract_messages WHERE false"
            ).description]
            r = dict(zip(cols, row))
            fence = r["fence"] + 1
            revision = r["revision"] + 1
            attempt = r["attempt"] + 1
            lease_until = now + lease_ms
            self.conn.execute(
                "UPDATE contract_messages SET status = 'claimed', claim_owner = %s, "
                "claimed_at_ms = %s, lease_until_ms = %s, attempt = %s, fence = %s, "
                "revision = %s, updated_at_ms = %s WHERE id = %s",
                (owner, now, lease_until, attempt, fence, revision, now, r["id"]),
            )
            return LeaseClaim(
                message_id=r["id"],
                recipient=recipient,
                owner=owner,
                fence=fence,
                revision=revision,
                attempt=attempt,
                lease_until_ms=lease_until,
            )

    def claim_specific(
        self, message_id: str, recipient: str, owner: str, *, lease_ms: int
    ) -> LeaseClaim | None:
        for name, value in (
            ("message_id", message_id),
            ("recipient", recipient),
            ("owner", owner),
        ):
            if not isinstance(value, str):
                raise TypeError(f"{name} must be str")
            if not value:
                raise ValueError(f"{name} must be non-empty")
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self.conn.transaction():
            self.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", (f"claim:{recipient}",)
            )
            now = self._now_ms()
            self.conn.execute(
                "UPDATE contract_messages SET status = CASE WHEN attempt >= %s THEN 'dead' ELSE 'pending' END, "
                "revision = revision + 1, claim_owner = NULL, claimed_at_ms = NULL, "
                "lease_until_ms = NULL, updated_at_ms = %s "
                "WHERE recipient = %s AND status = 'claimed' AND lease_until_ms <= %s",
                (self.max_attempts, now, recipient, now),
            )
            row = self.conn.execute(
                "SELECT * FROM contract_messages WHERE id = %s FOR UPDATE",
                (message_id,),
            ).fetchone()
            if row is None:
                return None
            cols = [d.name for d in self.conn.execute(
                "SELECT * FROM contract_messages WHERE false"
            ).description]
            r = dict(zip(cols, row))
            if r["recipient"] != recipient or r["status"] != "pending":
                return None
            fence = r["fence"] + 1
            revision = r["revision"] + 1
            attempt = r["attempt"] + 1
            lease_until = now + lease_ms
            self.conn.execute(
                "UPDATE contract_messages SET status = 'claimed', claim_owner = %s, "
                "claimed_at_ms = %s, lease_until_ms = %s, attempt = %s, fence = %s, "
                "revision = %s, updated_at_ms = %s WHERE id = %s",
                (owner, now, lease_until, attempt, fence, revision, now, message_id),
            )
            return LeaseClaim(
                message_id=message_id,
                recipient=recipient,
                owner=owner,
                fence=fence,
                revision=revision,
                attempt=attempt,
                lease_until_ms=lease_until,
            )

    def renew(self, claim: LeaseClaim, *, lease_ms: int) -> LeaseClaim:
        if not isinstance(claim, LeaseClaim):
            raise TypeError("claim must be a LeaseClaim")
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self.conn.transaction():
            row = self._row(claim.message_id)
            now = self._now_ms()
            self._validate_live(claim, row, now=now)
            assert row is not None
            new_revision = row["revision"] + 1
            new_lease_until = now + lease_ms
            self.conn.execute(
                "UPDATE contract_messages SET revision = %s, lease_until_ms = %s, "
                "updated_at_ms = %s WHERE id = %s",
                (new_revision, new_lease_until, now, claim.message_id),
            )
            return LeaseClaim(
                message_id=claim.message_id,
                recipient=claim.recipient,
                owner=claim.owner,
                fence=claim.fence,
                revision=new_revision,
                attempt=claim.attempt,
                lease_until_ms=new_lease_until,
            )

    def supersede(
        self, message_id: str, body: str, *, expected_revision: int
    ) -> None:
        if not isinstance(message_id, str):
            raise TypeError("message_id must be str")
        if not message_id:
            raise ValueError("message_id must be non-empty")
        if not isinstance(body, str):
            raise TypeError("body must be str")
        with self.conn.transaction():
            row = self._row(message_id)
            now = self._now_ms()
            if row is None:
                raise ContractNotFound(message_id)
            if row["revision"] != expected_revision:
                raise ContractStale(
                    f"revision conflict on {message_id!r}: "
                    f"expected {expected_revision}, actual {row['revision']}"
                )
            if row["status"] in ("acked", "dead"):
                raise ContractInvalid(row["status"])
            self.conn.execute(
                "UPDATE contract_messages SET body = %s, status = 'pending', "
                "revision = revision + 1, fence = fence + 1, attempt = 0, "
                "claim_owner = NULL, claimed_at_ms = NULL, lease_until_ms = NULL, "
                "updated_at_ms = %s WHERE id = %s",
                (body, now, message_id),
            )

    def _row(self, message_id: str) -> dict | None:
        cur = self.conn.execute("SELECT * FROM contract_messages WHERE id = %s FOR UPDATE", (message_id,))
        row = cur.fetchone()
        if row is None:
            return None
        cols = [d.name for d in cur.description or []]
        return dict(zip(cols, row))

    def _validate_live(self, claim: LeaseClaim, row: dict | None, *, now: int) -> dict:
        if row is None:
            raise ContractNotFound(claim.message_id)
        if row["status"] == "claimed" and now >= row["lease_until_ms"]:
            raise ContractStale("lease_expired")
        if row["claim_owner"] != claim.owner or row["fence"] != claim.fence:
            raise ContractStale("fenced")
        if row["status"] != "claimed":
            raise ContractInvalid(row["status"])
        if row["revision"] != claim.revision:
            raise ContractStale("revision")
        return row

    def ack(self, claim: LeaseClaim, *, result: str = "") -> None:
        with self.conn.transaction():
            row = self._row(claim.message_id)
            if row is None:
                raise ContractNotFound(claim.message_id)
            if row["status"] == "acked" and row["claim_owner"] == claim.owner and row["fence"] == claim.fence:
                return  # idempotent replay
            now = self._now_ms()
            self._validate_live(claim, row, now=now)
            self.conn.execute(
                "UPDATE contract_messages SET status = 'acked', acked_at_ms = %s, result = %s, "
                "revision = revision + 1, updated_at_ms = %s WHERE id = %s",
                (now, result, now, claim.message_id),
            )

    def release(self, claim: LeaseClaim) -> None:
        with self.conn.transaction():
            row = self._row(claim.message_id)
            now = self._now_ms()
            self._validate_live(claim, row, now=now)
            self.conn.execute(
                "UPDATE contract_messages SET status = 'pending', claim_owner = NULL, "
                "claimed_at_ms = NULL, lease_until_ms = NULL, revision = revision + 1, "
                "fence = fence + 1, updated_at_ms = %s WHERE id = %s",
                (now, claim.message_id),
            )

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
            if not isinstance(draft.recipient, str) or not draft.recipient:
                raise ValueError("recipient must be a non-empty str")
            if not isinstance(draft.body, str):
                raise TypeError("body must be str")
            if not isinstance(draft.message_id, str) or not draft.message_id:
                raise ValueError("message_id must be a non-empty str")
            if not isinstance(draft.sender, str):
                raise TypeError("sender must be str")
            if draft.message_id == claim.message_id:
                raise ContractConflict(draft.message_id)
        with self.conn.transaction():
            row = self._row(claim.message_id)
            if row is None:
                raise ContractNotFound(claim.message_id)
            if (
                row["status"] == "acked"
                and row["claim_owner"] == claim.owner
                and row["fence"] == claim.fence
            ):
                self._validate_acked_successors(drafts)
                return
            for message_id in sorted({draft.message_id for draft in drafts}):
                self.conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
                    (f"msg:{message_id}",),
                )
            # Successor advisory locks may block on another transaction; re-read
            # the server clock and the (already row-locked) trigger before
            # validating, so a lease that expired while waiting is fenced.
            now = self._now_ms()
            row = self._row(claim.message_id)
            self._validate_live(claim, row, now=now)
            for draft in drafts:
                existing = self.conn.execute(
                    "SELECT recipient, sender, body FROM contract_messages WHERE id = %s",
                    (draft.message_id,),
                ).fetchone()
                if existing is not None:
                    if tuple(existing) != (draft.recipient, draft.sender, draft.body):
                        raise ContractConflict(draft.message_id)
                    continue
                self.conn.execute(
                    "INSERT INTO contract_messages (id, recipient, sender, body, "
                    "status, revision, attempt, fence, created_at_ms, updated_at_ms) "
                    "VALUES (%s, %s, %s, %s, 'pending', 1, 0, 0, %s, %s)",
                    (
                        draft.message_id,
                        draft.recipient,
                        draft.sender,
                        draft.body,
                        now,
                        now,
                    ),
                )
            self.conn.execute(
                "UPDATE contract_messages SET status = 'acked', acked_at_ms = %s, "
                "result = %s, revision = revision + 1, updated_at_ms = %s WHERE id = %s",
                (now, result, now, claim.message_id),
            )

    def _validate_acked_successors(
        self, drafts: tuple[OutgoingMessage, ...]
    ) -> None:
        for draft in drafts:
            existing = self.conn.execute(
                "SELECT recipient, sender, body FROM contract_messages WHERE id = %s",
                (draft.message_id,),
            ).fetchone()
            if existing is None:
                raise ContractInvalid(
                    f"acked claim replay is missing next message {draft.message_id!r}"
                )
            if tuple(existing) != (draft.recipient, draft.sender, draft.body):
                raise ContractConflict(draft.message_id)

    @contextmanager
    def fenced_transaction(self, claim: LeaseClaim) -> Iterator[Any]:
        if not isinstance(claim, LeaseClaim):
            raise TypeError("claim must be a LeaseClaim")
        with self.conn.transaction():
            row = self._row(claim.message_id)
            now = self._now_ms()
            self._validate_live(claim, row, now=now)
            yield self.conn
            row2 = self._row(claim.message_id)
            now2 = self._now_ms()
            self._validate_live(claim, row2, now=now2)

    def get(self, message_id: str) -> dict | None:
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT id, recipient, sender, body, status, fence, attempt, revision, "
                "claim_owner, lease_until_ms, result "
                "FROM contract_messages WHERE id = %s",
                (message_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "recipient": row[1],
            "sender": row[2],
            "body": row[3],
            "status": row[4],
            "fence": row[5],
            "attempt": row[6],
            "revision": row[7],
            "claim_owner": row[8],
            "lease_until_ms": row[9],
            "result": row[10],
        }

    def status(self, message_id: str) -> str | None:
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT status FROM contract_messages WHERE id = %s", (message_id,)
            ).fetchone()
        return None if row is None else str(row[0])

    def close(self) -> None:
        self.conn.close()
