"""Tests for the internal tier model and host mappings."""

from __future__ import annotations

import pytest
from mansio_client.agent.tier import (
    Tier,
    TierDirective,
    map_to_host,
    resolve,
)


def test_tier_parses_manifest_and_alias_values() -> None:
    assert Tier.from_value("steer") is Tier.STEER
    assert Tier.from_value("aside") is Tier.ASIDE
    assert Tier.from_value("nextTurn") is Tier.NEXT_TURN
    assert Tier.from_value("next_turn") is Tier.NEXT_TURN
    assert Tier.from_value(Tier.ASIDE) is Tier.ASIDE
    with pytest.raises(ValueError):
        Tier.from_value("unknown")


def test_resolve_degrades_an_unsupported_tier() -> None:
    directive = resolve(Tier.STEER, frozenset({"aside", "nextTurn"}))
    assert directive.tier is Tier.NEXT_TURN
    assert directive.trigger_turn is False
    assert directive.degraded_from is Tier.STEER


def test_resolve_keeps_a_supported_tier_and_trigger_flag() -> None:
    directive = resolve("aside", {"aside"}, trigger_turn=True)
    assert directive.tier is Tier.ASIDE
    assert directive.trigger_turn is True
    assert directive.degraded_from is None
    assert resolve("steer").trigger_turn is True
    assert directive.with_trigger_turn(False).trigger_turn is False


def test_host_mapping_omp_deliver_as_and_trigger_turn() -> None:
    steer = map_to_host(TierDirective(Tier.STEER, True), "omp")
    assert steer.primitive == "sendMessage"
    assert steer.deliver_as == "steer"
    assert steer.native is True
    assert "triggerTurn=True" in steer.mechanism

    aside = map_to_host(TierDirective(Tier.ASIDE, False), "pi")
    assert aside.deliver_as == "aside"
    assert aside.trigger_turn is False
    assert map_to_host(TierDirective(Tier.NEXT_TURN, True), "pi").deliver_as == "followUp"


def test_host_mapping_codex_app_server_primitives() -> None:
    assert map_to_host(TierDirective(Tier.STEER, True), "codex").primitive == "turn/steer"
    assert map_to_host(TierDirective(Tier.ASIDE, False), "codex").primitive == (
        "thread/inject_items"
    )
    nxt = map_to_host(TierDirective(Tier.NEXT_TURN, True), "codex-app-server")
    assert nxt.primitive == "turn/start"
    assert nxt.native is True


def test_claude_never_claims_steer() -> None:
    for tier in Tier:
        mapping = map_to_host(TierDirective(tier, True), "claude")
        assert mapping.primitive == "wake-with-context"
        assert mapping.deliver_as is None
        assert mapping.native is False
        assert mapping.trigger_turn is False
        assert "additionalContext" in mapping.mechanism


def test_unknown_host_uses_tag_annotation() -> None:
    mapping = map_to_host(TierDirective(Tier.STEER, True), "other")
    assert mapping.primitive == "tag-annotation"
    assert mapping.native is False
    assert mapping.trigger_turn is False


def test_injection_size_depends_on_tier() -> None:
    assert Tier.STEER.injection.mode == "full"
    assert Tier.STEER.injection.max_chars > Tier.ASIDE.injection.max_chars
    assert Tier.ASIDE.injection.mode == "preview"
    assert Tier.NEXT_TURN.injection.mode == "pointer"
    assert Tier.NEXT_TURN.injection.max_chars == 0
