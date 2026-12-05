"""Account quota failures shared by the token store and wire adapters.

``TokenStore`` sits below the operations layer, so it raises this exception
instead of an :class:`~mansio.operations.OperationError`.  Operations and the
admin token routes translate it to ``quota_exceeded`` (HTTP 403).  A quota
denial is never a silent bypass: every caller that can hit a limit must
either translate it or let the exception surface as a programming error.
"""

from __future__ import annotations

from mansio.operations import OperationError


class QuotaExceeded(Exception):
    """A create or publish would exceed an account's configured quota.

    Attributes:
        account_id: The account whose quota was hit.
        quota: The quota name, e.g. ``max_tokens``.
        limit: The configured ceiling.
        current: The usage observed when the call was denied.
    """

    def __init__(self, account_id: str, quota: str, limit: int, current: int) -> None:
        self.account_id = account_id
        self.quota = quota
        self.limit = limit
        self.current = current
        super().__init__(f"{quota} quota exceeded for account '{account_id}': {current}/{limit}")

    def detail(self, operation: str) -> dict[str, object]:
        """Return the audit detail for this denial."""
        return {
            "quota": self.quota,
            "limit": self.limit,
            "current": self.current,
            "operation": operation,
        }


def quota_operation_error(exc: QuotaExceeded) -> OperationError:
    """Translate a token-store quota failure into the wire-facing error."""
    return OperationError("quota_exceeded", str(exc))
