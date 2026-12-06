"""Tests for the shared idle-wake driver protocol."""

from __future__ import annotations

from pathlib import Path

from mansio_client.agent.wake_drivers.base import WakeDriver, WakeResult, WakeStatus


class FakeDriver:
    """Minimal structural implementation of :class:`WakeDriver`."""

    name = "fake"

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        return True

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        return WakeResult("enqueued", detail=text)


def test_wake_result_is_frozen_with_default_detail() -> None:
    result = WakeResult("enqueued")
    assert result.status == "enqueued"
    assert result.detail == ""
    assert isinstance(result.status, str)
    try:
        result.status = "failed"  # type: ignore[misc]
    except AttributeError:
        pass
    else:
        raise AssertionError("WakeResult must be frozen")


def test_wake_status_accepts_only_three_states() -> None:
    assert WakeStatus.__args__ == ("enqueued", "processed", "failed")


def test_fake_driver_satisfies_protocol() -> None:
    driver: WakeDriver = FakeDriver()
    assert isinstance(driver, WakeDriver)
    assert driver.available(session_id="s1", workspace=None)
    result = driver.wake("hello", session_id="s1", tier="direct", workspace=None)
    assert result == WakeResult("enqueued", "hello")


def test_enqueue_result_is_not_a_processed_claim() -> None:
    result = WakeResult("enqueued", "queue accepted")
    assert result.status != "processed"
