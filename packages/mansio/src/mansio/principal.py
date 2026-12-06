"""Authenticated identity for one request.

A ``Principal`` says who is calling, in a form the use-case layer can read
without knowing which wire protocol the request arrived on. It replaces
the three-state ``auth_result`` (``str | None | True``) that made callers
reconstruct identity from Python types.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from mansio_core.types import is_valid_user_id


class PrincipalKind(str, Enum):
    """Closed set of identities a wire adapter can produce.

    ``SERVICE`` is reserved: nothing produces it yet. ``ADMIN_USER`` is a
    logged-in account (produced by the admin session middleware; the panel
    login is a column set on the ``accounts`` row); ``ACCOUNT_KEY`` is an
    account-scoped credential that mints and manages that account's agent
    tokens (produced by the HTTP adapter for an ``act-`` key, which it confines
    to ``/v1/account``).
    """

    USER = "user"
    SUPERTOKEN = "supertoken"
    ADMIN = "admin"
    SERVICE = "service"
    NO_AUTH = "no_auth"
    ADMIN_USER = "admin_user"
    ACCOUNT_KEY = "account_key"


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller.

    Invariant: ``kind is PrincipalKind.USER`` if and only if ``user_id``
    holds a valid id. Every other kind carries no ``user_id``. A ``USER`` gets
    an ``account_id`` defaulting to its ``user_id``. ``ADMIN_USER`` requires an
    ``admin_user_id`` (the logged-in account id) and carries the same
    ``account_id`` for a non-root login; root is the account ``root`` and
    carries ``account_id = None``. ``ACCOUNT_KEY`` requires an
    ``account_id``. Every other kind carries none of the three.

    Provenance is kept on purpose: ``NO_AUTH`` is not the same caller as a
    supertoken. It acts without channel restrictions only when the
    composition root set ``OperationContext.allow_unauthenticated``.

    Attributes:
        kind: Identity kind.
        user_id: The scoped user id; ``None`` for every privileged kind.
        account_id: Owning account id for a ``USER`` (defaults to
            ``user_id``), the key's account for an ``ACCOUNT_KEY``, the bound
            account of a non-root ``ADMIN_USER``. ``None`` otherwise.
        admin_user_id: The admin-panel user for an ``ADMIN_USER``; ``None``
            for every other kind.
        account_key_id: The key's id for an ``ACCOUNT_KEY`` (the audit actor);
            optional, ``None`` for every other kind.

    Raises:
        ValueError: If the kind and ids disagree, or an id is
            empty or invalid.
    """

    kind: PrincipalKind
    user_id: str | None
    account_id: str | None = None
    admin_user_id: str | None = None
    account_key_id: str | None = None

    def __post_init__(self) -> None:
        if self.kind is not PrincipalKind.USER and self.user_id is not None:
            raise ValueError(f"a {self.kind.value} principal carries no user_id")
        if self.kind is not PrincipalKind.ADMIN_USER and self.admin_user_id is not None:
            raise ValueError(f"a {self.kind.value} principal carries no admin_user_id")
        if self.kind is not PrincipalKind.ACCOUNT_KEY and self.account_key_id is not None:
            raise ValueError(f"a {self.kind.value} principal carries no account_key_id")
        if self.kind is PrincipalKind.USER:
            self._check_user()
        elif self.kind is PrincipalKind.ADMIN_USER:
            self._check_admin_user()
        elif self.kind is PrincipalKind.ACCOUNT_KEY:
            if not self.account_id:
                raise ValueError("an account_key principal requires a non-empty account_id")
            self._check_account_id()
        elif self.account_id is not None:
            raise ValueError(f"a {self.kind.value} principal carries no account_id")

    def _check_account_id(self) -> None:
        if self.account_id is not None and not is_valid_user_id(self.account_id):
            raise ValueError(f"invalid account id {self.account_id!r}")

    def _check_user(self) -> None:
        if not self.user_id:
            raise ValueError("a user principal requires a non-empty user_id")
        if not is_valid_user_id(self.user_id):
            raise ValueError(f"invalid user id {self.user_id!r}")
        if self.account_id is None:
            object.__setattr__(self, "account_id", self.user_id)
        self._check_account_id()

    def _check_admin_user(self) -> None:
        if not self.admin_user_id or not self.admin_user_id.strip():
            raise ValueError("an admin_user principal requires a non-empty admin_user_id")
        self._check_account_id()

    @classmethod
    def user(cls, user_id: str, account_id: str | None = None) -> Principal:
        """Return a scoped user principal, defaulting its account to *user_id*."""
        return cls(kind=PrincipalKind.USER, user_id=user_id, account_id=account_id)

    @classmethod
    def supertoken(cls) -> Principal:
        """Return a supertoken principal."""
        return cls(kind=PrincipalKind.SUPERTOKEN, user_id=None)

    @classmethod
    def admin(cls) -> Principal:
        """Return the principal for a live admin session."""
        return cls(kind=PrincipalKind.ADMIN, user_id=None)

    @classmethod
    def service(cls) -> Principal:
        """Return a service principal (reserved; no wire adapter yet)."""
        return cls(kind=PrincipalKind.SERVICE, user_id=None)

    @classmethod
    def admin_user(cls, admin_user_id: str, account_id: str | None = None) -> Principal:
        """Return a logged-in account.

        ``admin_user_id`` is the account id; ``account_id`` is the same id for a
        non-root login, and ``None`` for root (the account ``root``), which is
        never scoped to one account.
        """
        return cls(
            kind=PrincipalKind.ADMIN_USER,
            user_id=None,
            account_id=account_id,
            admin_user_id=admin_user_id,
        )

    @classmethod
    def account_key(cls, account_id: str, key_id: str | None = None) -> Principal:
        """Return the principal of an authenticated account key."""
        return cls(
            kind=PrincipalKind.ACCOUNT_KEY,
            user_id=None,
            account_id=account_id,
            account_key_id=key_id,
        )

    @classmethod
    def no_auth(cls) -> Principal:
        """Return the principal for an API served with ``--no-auth``."""
        return cls(kind=PrincipalKind.NO_AUTH, user_id=None)

    @property
    def actor(self) -> str:
        """Name the caller for audit: user id, account id, else the kind.

        A legacy admin session names itself ``admin``; a logged-in account is
        named by its account id, not its username.
        """
        return self.user_id or self.admin_user_id or self.account_key_id or self.kind.value

    @property
    def is_root_admin(self) -> bool:
        """Whether this is the root account login (an ``ADMIN_USER`` bound to no account).

        Root is "no account", not a stored role: the admin-user store only ever
        gives an account to a non-root user and never builds a root principal
        with one, so the two cannot disagree through the API.
        """
        return self.kind is PrincipalKind.ADMIN_USER and self.account_id is None

    @property
    def is_account_admin(self) -> bool:
        """Whether this is a login bound to one account (not root)."""
        return self.kind is PrincipalKind.ADMIN_USER and self.account_id is not None

    @property
    def is_privileged(self) -> bool:
        """Whether the caller is not bound to one user id.

        This says what the identity is, not what it may do: ``NO_AUTH`` is
        privileged only where the operation context allows unauthenticated
        access. ``ACCOUNT_KEY`` (bound to one account) and ``ADMIN_USER``
        (a panel login) are deliberately **not** privileged: every route they
        may reach is an explicit allowlist entry, so they can never reach an
        "any user" path by accident.
        """
        return self.kind in (
            PrincipalKind.SUPERTOKEN,
            PrincipalKind.ADMIN,
            PrincipalKind.SERVICE,
            PrincipalKind.NO_AUTH,
        )
