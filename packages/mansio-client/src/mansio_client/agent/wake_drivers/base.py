"""Shared protocol for runtime-specific idle-wake drivers.

A driver performs one wake attempt.  ``enqueued`` means only that the runtime
accepted the request: a queue ACK, a hook re-arm, or a written intent.  An
enqueue ACK is not evidence that an idle session started a turn.  Drivers must
return ``processed`` only after an explicit completion signal such as
``turn/completed`` or an echo; none of the built-in drivers claims it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

WakeStatus = Literal["enqueued", "processed", "failed"]


@dataclass(frozen=True)
class WakeResult:
    """The outcome of one wake attempt.

    Attributes:
        status: ``enqueued``, ``processed``, or ``failed``.  ``processed``
            requires a real completion signal, never an enqueue ACK.
        detail: Short human-readable context.  Failures use a detail starting
            with ``unavailable:`` when the runtime has no usable wake path.
    """

    status: WakeStatus
    detail: str = ""


@runtime_checkable
class WakeDriver(Protocol):
    """One runtime's wake mechanism, independent of routing and config."""

    name: str

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Return whether this driver has a usable wake path now.

        Args:
            session_id: Runtime session id, when known.
            workspace: Workspace that owns the session, when known.
        """
        ...

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Attempt one wake without retries.

        Args:
            text: Payload to deliver.
            session_id: Runtime session id, when known.
            tier: Delivery tier requested by the caller.
            workspace: Workspace that owns the session, when known.

        Returns:
            ``enqueued`` on an accepted attempt, ``failed`` otherwise.  A
            driver never returns ``processed`` from an enqueue ACK alone.
        """
        ...


__all__ = ["WakeDriver", "WakeResult", "WakeStatus"]
