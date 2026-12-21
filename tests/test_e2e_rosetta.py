"""Opt-in live two-agent E2E through the Rosetta tunnel.

Enabled only when ``MANSIO_RUN_LIVE_ROSETTA=1`` and a Rosetta API key is in
the environment.  The default test suite stays deterministic and offline.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("MANSIO_RUN_LIVE_ROSETTA") != "1",
    reason="live Rosetta E2E is opt-in (MANSIO_RUN_LIVE_ROSETTA=1)",
)


def test_live_two_agent_artifact_handoff(tmp_path: Path) -> None:
    if not (
        os.environ.get("ROSETTA_API_KEY")
        or os.environ.get("MANSIO_ROSETTA_API_KEY")
    ):
        pytest.skip("no Rosetta API key in the environment")
    script = Path(__file__).resolve().parents[1] / "scripts" / "e2e_two_agent.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--workdir",
            str(tmp_path / "e2e"),
            "--model",
            os.environ.get("MANSIO_ROSETTA_MODEL", "inkling-2-small"),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True, data
    assert data["model"] == os.environ.get("MANSIO_ROSETTA_MODEL", "inkling-2-small")
    assert data["connect_to"] == ["127.0.0.1", 18443] or data["connect_to"] == [
        "127.0.0.1",
        18443,
    ]
    assert len(data["turns"]) == 3
    assert data["final"]["hop"] == 3
    assert data["final"]["artifact"]["content"]["pass"] is True
