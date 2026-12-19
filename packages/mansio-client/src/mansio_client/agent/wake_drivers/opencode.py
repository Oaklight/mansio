"""Idle-wake driver for a local opencode server.

opencode 1.19.0 exposes a local HTTP API.  ``POST /session/{id}/message``
accepts a user message with ``parts``; ``POST /session/{id}/prompt_async``
accepts the same payload and returns 204 when the turn is queued.  This
driver uses the async endpoint by default so a wake never waits for a model
turn.  The base URL comes from an explicit argument or ``OPENCODE_SERVER_URL``;
user config files are never read.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib import parse as urlparse
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from mansio_client.env import validate_session_id

from .base import WakeResult

MAX_WAKE_BYTES = 32_000
SERVER_URL_ENV = "OPENCODE_SERVER_URL"
Opener = Callable[[urlrequest.Request, float], Any]


def _validated_text(text: str) -> str:
    """Return *text* after size and control-character checks."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("wake text must be a non-empty string")
    if any(ord(char) < 32 and char not in "\n\t\r" for char in text):
        raise ValueError("wake text contains a control character")
    if len(text.encode("utf-8")) > MAX_WAKE_BYTES:
        raise ValueError(f"wake text exceeds {MAX_WAKE_BYTES} bytes")
    return text


def _resolve_base_url(base_url: str | None) -> str | None:
    """Resolve the server root from an injected URL or the environment."""
    raw = base_url if base_url is not None else os.environ.get(SERVER_URL_ENV)
    if raw is None or not raw.strip():
        return None
    parsed = urlparse.urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("opencode server URL must be an http(s) URL with a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("opencode server URL must not carry credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("opencode server URL must not carry a query or fragment")
    path = parsed.path.rstrip("/")
    if ".." in path or "//" in path:
        raise ValueError("opencode server URL has an unsafe path")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _open(request: urlrequest.Request, timeout: float) -> Any:
    """Open *request* with the stdlib opener."""
    return urlrequest.urlopen(request, timeout=timeout)


class OpenCodeDriver:
    """Queue one wake in an opencode session over its local HTTP server.

    ``base_url`` and ``opener`` are injectable; the latter lets tests use a
    fake HTTP server or a stub without network access.  A 2xx response is an
    enqueue acknowledgement only, never proof that a turn completed.
    """

    name = "opencode"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        opener: Opener | None = None,
        timeout: float = 5.0,
        async_prompt: bool = True,
    ) -> None:
        """Configure the driver.

        Args:
            base_url: Root URL of ``opencode serve``.  Falls back to
                ``OPENCODE_SERVER_URL``.
            opener: Callable receiving a ``Request`` and a timeout; defaults
                to :func:`urllib.request.urlopen`.
            timeout: Per-request timeout in seconds.
            async_prompt: Use ``prompt_async`` (default) instead of the
                synchronous ``message`` endpoint.
        """
        self._base_url = base_url
        self._opener = opener if opener is not None else _open
        self._timeout = timeout
        self._async_prompt = async_prompt

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Whether a server URL and a usable session id are available."""
        try:
            if (
                not validate_session_id(session_id or "")
                or _resolve_base_url(self._base_url) is None
            ):
                return False
        except ValueError:
            return False
        return True

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Post one text part to the opencode session.

        Args:
            text: Peer-authored wake text; JSON-encoded by this method.
            session_id: Required opencode session id.
            tier: Delivery tier; ignored by the HTTP payload.
            workspace: Unused; kept for the driver protocol.

        Returns:
            ``enqueued`` on any 2xx response, otherwise ``failed``.
        """
        try:
            sid = validate_session_id(session_id or "")
            body = _validated_text(text)
            root = _resolve_base_url(self._base_url)
        except ValueError as exc:
            return WakeResult("failed", f"invalid wake request: {exc}")
        if root is None:
            return WakeResult(
                "failed", f"unavailable: no opencode server URL ({SERVER_URL_ENV} unset)"
            )

        endpoint = "prompt_async" if self._async_prompt else "message"
        path = f"/session/{urlparse.quote(sid, safe='')}/{endpoint}"
        payload = json.dumps({"parts": [{"type": "text", "text": body}]}, ensure_ascii=True)
        request = urlrequest.Request(
            f"{root}{path}",
            data=payload.encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with closing(self._opener(request, self._timeout)) as response:
                status = getattr(response, "status", None)
                if status is None:
                    getcode = getattr(response, "getcode", None)
                    status = getcode() if callable(getcode) else None
                if status is None or not 200 <= int(status) < 300:
                    return WakeResult("failed", f"HTTP {status} from {endpoint}")
        except HTTPError as exc:
            return WakeResult("failed", f"HTTP {exc.code} from {endpoint}")
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            return WakeResult("failed", f"{type(exc).__name__}: {exc}")
        return WakeResult("enqueued", f"HTTP {status} from {endpoint}")
