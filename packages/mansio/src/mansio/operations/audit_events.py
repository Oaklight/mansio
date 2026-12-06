"""Write one account audit event after a change; report a failure, never undo.

Same envelope as :mod:`mansio.operations.accounts`: ``_system:audit``,
``audit_version: 1`` (no ``schema_version``), payload
``{event, account_id, actor, at, detail}`` with the actor named by
``Principal.actor``. Callers pass only non-secret detail.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from mansio.operations import OperationContext
from mansio.operations.accounts import AUDIT_CHANNEL, AUDIT_VERSION
from mansio.principal import Principal


def write_event(
    ctx: OperationContext,
    principal: Principal,
    event: str,
    account_id: str,
    detail: dict[str, Any],
    **metadata: str,
) -> tuple[str | None, str | None]:
    """Publish the event; return ``(event_id, None)`` or ``(None, error text)``."""
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": principal.actor,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
        },
        sort_keys=True,
    )
    try:
        event_id = ctx.bus.publish(
            AUDIT_CHANNEL,
            "_system",
            event,
            payload,
            metadata={
                "audit_version": AUDIT_VERSION,
                "account_id": account_id,
                "event": event,
                **metadata,
            },
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return None, f"{type(exc).__name__}: {exc}"
    return event_id, None
