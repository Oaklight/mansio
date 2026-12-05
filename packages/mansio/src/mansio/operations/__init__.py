"""Use-case layer contracts.

Operations sit between a wire adapter and the Bus: they take a
:class:`~mansio.principal.Principal`, apply the channel and ACL rules,
call the Bus, and return a DTO. Adapters only map wire input in and
:class:`OperationError` out.

Nothing calls these types yet; they are the contract for the message
operations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from mansio.authz import ChannelAuthorizer
    from mansio.bus import Bus
    from mansio.settings import RuntimeSettings
    from mansio.token_store import TokenStore

OperationErrorKind = Literal[
    "bad_request",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "unavailable",
    "quota_exceeded",
    "rate_limited",
]

OPERATION_ERROR_KINDS: tuple[OperationErrorKind, ...] = (
    "bad_request",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "unavailable",
    "quota_exceeded",
    "rate_limited",
)


class OperationError(Exception):
    """A use-case failure that an adapter maps to a wire status.

    Attributes:
        kind: The failure class; the adapter owns the status mapping.
        message: Human-readable detail for the wire body.
        retry_after: Seconds until a rate-limited caller may retry; only
            ``rate_limited`` errors set it, and adapters send it as a header.
    """

    def __init__(
        self, kind: OperationErrorKind, message: str, *, retry_after: int | None = None
    ) -> None:
        if kind not in OPERATION_ERROR_KINDS:
            raise ValueError(f"unknown operation error kind {kind!r}")
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class OperationContext:
    """Dependencies an operation needs, assembled once per adapter.

    Attributes:
        bus: The attached Bus.
        authz: The channel authorization policy.
        token_store: The token store, or ``None`` when the adapter has none.
        allow_unauthenticated: Whether the composition root started this
            adapter with ``--no-auth``. Only then may a ``NO_AUTH``
            principal act without channel restrictions.
        session_id: The caller's runtime session from ``X-Mansio-Session``,
            or ``None`` when the request carries no session.  Routes rebuild
            the context per request when a session is present; the default
            keeps every existing composition root unchanged.
        settings: Runtime live settings, or ``None`` for composition roots
            that do not configure a settings file. Operations resolve
            optional request timeouts through it.
    """

    bus: Bus
    authz: ChannelAuthorizer
    token_store: TokenStore | None
    allow_unauthenticated: bool
    session_id: str | None = None
    settings: RuntimeSettings | None = None
