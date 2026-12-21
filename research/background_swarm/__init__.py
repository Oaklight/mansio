"""Minimal Mansio-backed coordination adapter for background swarm runs."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from .adapter import (  # noqa: E402
    HandlerOutcome,
    MessageDraft,
    Subtask,
    SwarmRequest,
    SwarmWorker,
    WorkerTurn,
    collect_reports,
    publish_task,
)

__all__ = [
    "HandlerOutcome",
    "MessageDraft",
    "Subtask",
    "SwarmRequest",
    "SwarmWorker",
    "WorkerTurn",
    "collect_reports",
    "publish_task",
]
