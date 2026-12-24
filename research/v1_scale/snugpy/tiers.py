"""One table for the oracle tier step caps (seconds). Plan steps, subprocess timeouts and queue leases all derive from it,
so a lease can never be shorter than the steps it covers (protocol 4b lease policy)."""

from __future__ import annotations

STEP_CAPS: dict[str, dict[str, int]] = {
    "T1": {"copy": 600, "build": 1800, "measure_size": 900},
    "T2": {"smoke": 900, "regrtest_dev": 1200},
    "T3": {"timing_ab": 900},
    "T4": {"full_gate": 7200, "heldout": 900},
}
STEP_GRACE_S = 60       # `timeout -k 30` plus the subprocess.run margin per step
LEASE_MARGIN_S = 300


def tier_cap_s(tier: str) -> int:
    """Worst-case wall seconds of one job of this tier: every step at its cap plus the per-step grace."""
    caps = STEP_CAPS[tier]
    return sum(caps.values()) + STEP_GRACE_S * len(caps)


TIER_CAP_S = {t: tier_cap_s(t) for t in STEP_CAPS}


def lease_ms_for(tier: str) -> int:
    return int((TIER_CAP_S[tier] + LEASE_MARGIN_S) * 1000)
