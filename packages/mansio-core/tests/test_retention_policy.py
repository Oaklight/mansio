"""RetentionPolicy value validation and canonical size measure."""

from __future__ import annotations

import pytest
from mansio_core.types import (
    MAX_RETENTION_TTL_SECONDS,
    Message,
    RetentionPolicy,
    message_size_bytes,
)


def test_retention_defaults_and_dict_round_trip() -> None:
    policy = RetentionPolicy()
    assert policy.to_dict() == {
        "max_messages": None,
        "max_bytes": None,
        "compaction": "none",
        "ttl_seconds": None,
    }
    full = RetentionPolicy(
        max_messages=10,
        max_bytes=4096,
        compaction="keep_latest_per_sender",
        ttl_seconds=60,
    )
    assert full.to_dict() == {
        "max_messages": 10,
        "max_bytes": 4096,
        "compaction": "keep_latest_per_sender",
        "ttl_seconds": 60,
    }


@pytest.mark.parametrize("field", ["max_messages", "max_bytes", "ttl_seconds"])
@pytest.mark.parametrize("value", [0, -1, True, 1.5, "3"])
def test_retention_rejects_invalid_positive_integer_fields(field: str, value: object) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        RetentionPolicy(**{field: value})  # type: ignore[arg-type]


def test_retention_bounds_ttl_seconds() -> None:
    assert (
        RetentionPolicy(ttl_seconds=MAX_RETENTION_TTL_SECONDS).ttl_seconds
        == MAX_RETENTION_TTL_SECONDS
    )
    with pytest.raises(ValueError, match="ttl_seconds must be at most"):
        RetentionPolicy(ttl_seconds=MAX_RETENTION_TTL_SECONDS + 1)


def test_retention_rejects_unknown_compaction() -> None:
    with pytest.raises(ValueError, match="compaction must be one of"):
        RetentionPolicy(compaction="drop_everything")


def test_message_size_bytes_is_canonical_utf8_json() -> None:
    message = Message(
        id="m1",
        channel="ch",
        sender="alice",
        msg_type="text",
        payload="héllo",
        timestamp="2026-01-01T00:00:00Z",
        metadata={"b": 1, "a": 2},
    )
    expected = len(
        '{"channel":"ch","id":"m1","metadata":{"a":2,"b":1},"msg_type":"text",'
        '"payload":"héllo","sender":"alice","timestamp":"2026-01-01T00:00:00Z"}'.encode()
    )
    assert message_size_bytes(message) == expected
