"""Account quota failures raised below the operations layer.

``TokenStore`` sits below operations, so it raises this standalone exception
instead of an ``OperationError``. Adapters and Operations translate it to
``quota_exceeded`` (HTTP 403). A quota denial is never a silent bypass:
every caller that can hit a limit must either translate it or let the
exception surface as a programming error.
"""

from __future__ import annotations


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
