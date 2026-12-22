from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ITER3 = ROOT / "research" / "claude_native_compare" / "iteration3"


def test_recovery_comparison_preregistered_not_run_and_cross_session() -> None:
    protocol = (ITER3 / "RECOVERY_COMPARISON_PROTOCOL.md").read_text(encoding="utf-8")
    config = json.loads((ITER3 / "analysis_config.json").read_text(encoding="utf-8"))
    assert "PREREGISTERED" in protocol and "LIVE FOLLOW-UP COMPLETE" in protocol
    assert "ListAgents" in protocol and "SendMessage" in protocol
    assert "native_cross_session" in config["arms"]["N"]["name"]
    assert config["arms"]["M"]["name"] == "mansio_mailbox"
    assert config["status"].startswith("followup_complete")
    assert config["caps"] == {
        "wall_s": 300.0,
        "api_turns": 20,
        "tokens": 150000,
        "cost_usd": 2.0,
        "cli_invocations": 4,
        "model_contexts": 2,
    }
    assert config["kill_phases"] == ["K_claim", "K_handoff"]
    assert config["no_fallback_kill_without_claim"] is True
    assert config["external_network_required"] is False
    assert config["old_results_immutable"] == [
        "research/claude_native_compare/results",
        "research/claude_native_compare/results_iteration2",
    ]
