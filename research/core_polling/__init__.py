"""Benchmark-only adapters for the production readiness and elastic scheduler."""

BASELINE_SYSTEM = "mansio"
CANDIDATE_SYSTEMS = frozenset(
    {"mansio_readiness", "mansio_readiness_idle", "mansio_readiness_sync"}
)
N3_ARMS = {
    "mansio": (False, False),
    "mansio_elastic_only": (False, True),
    "mansio_readiness_only": (True, False),
    "mansio_readiness": (True, True),
}
N3_SYSTEMS = frozenset(N3_ARMS)


def is_candidate(system: str) -> bool:
    """Return whether *system* selects the core-polling harness."""
    return system in CANDIDATE_SYSTEMS or system in {"mansio_elastic_only", "mansio_readiness_only"}


def arm_flags(system: str) -> tuple[bool, bool]:
    if system not in N3_ARMS:
        raise ValueError(f"not an N3 factorial arm: {system}")
    return N3_ARMS[system]


__all__ = [
    "BASELINE_SYSTEM",
    "CANDIDATE_SYSTEMS",
    "N3_ARMS",
    "N3_SYSTEMS",
    "arm_flags",
    "is_candidate",
]
