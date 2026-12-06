"""A 429's ``Retry-After`` reaches MansioAPIError and the MCP tool error text."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from mansio_client.mcp import _handle_request
from mansio_client.transport import MansioAPIError
from mansio_client.transport.http import HttpTransport, parse_retry_after


def _response(status: int, headers: dict[str, str]):
    body = json.dumps({"message": "slow down"}).encode()
    return SimpleNamespace(
        status_code=status, content=body, headers=headers, json=lambda: json.loads(body)
    )


def test_a_stubbed_429_carries_retry_after_seconds() -> None:
    with pytest.raises(MansioAPIError) as failure:
        HttpTransport._check_response(_response(429, {"Retry-After": "7"}))
    assert failure.value.status_code == 429
    assert failure.value.retry_after == 7.0


def test_http_date_negative_and_garbage_values() -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    soon = format_datetime(now + timedelta(seconds=90), usegmt=True)
    assert parse_retry_after(soon, now=now) == 90.0
    assert (
        parse_retry_after(format_datetime(now - timedelta(seconds=5), usegmt=True), now=now) == 0.0
    )
    for bad in (None, "", "-3", "nan", "inf", "soon"):
        assert parse_retry_after(bad, now=now) is None


def test_a_response_without_headers_still_raises_the_api_error() -> None:
    body = json.dumps({"message": "missing"}).encode()
    bare = SimpleNamespace(status_code=404, content=body, json=lambda: json.loads(body))
    with pytest.raises(MansioAPIError) as failure:
        HttpTransport._check_response(bare)
    assert failure.value.status_code == 404 and failure.value.retry_after is None
    # A mock-like headers object returns non-strings: treated as no header.
    mocked = MagicMock(status_code=429, content=b"")
    mocked.json.return_value = {}
    with pytest.raises(MansioAPIError) as failure:
        HttpTransport._check_response(mocked)
    assert failure.value.retry_after is None


def test_the_mcp_tool_error_text_includes_the_hint() -> None:
    client = MagicMock()
    client.channel_list.side_effect = MansioAPIError(429, "slow down", retry_after=6.2)
    reply = _handle_request(
        client,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "mansio_channels"}},
    )
    assert reply is not None
    result = reply["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "HTTP 429: slow down (retry after 7s)"
