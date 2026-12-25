"""Benchmark-only adapters for the production readiness and elastic scheduler."""

BASELINE_SYSTEM = "mansio"
CANDIDATE_SYSTEMS = frozenset(
    {"mansio_readiness", "mansio_readiness_idle", "mansio_readiness_sync"}
)


def is_candidate(system: str) -> bool:
    """Return whether *system* selects the core-polling harness."""
    return system in CANDIDATE_SYSTEMS


__all__ = ["BASELINE_SYSTEM", "CANDIDATE_SYSTEMS", "is_candidate"]
