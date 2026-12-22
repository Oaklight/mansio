"""Deterministic cleanup tests for the R1C recovery harness (no model calls)."""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from pathlib import Path

from research.claude_native_compare.iteration3 import recovery_harness as harness


def _spawn_dummy(session_id: str, name: str) -> subprocess.Popen:
    return subprocess.Popen(
        [
            "bash",
            "-c",
            "exec -a claude python3 -c 'import time; time.sleep(30)' "
            f"--session-id {session_id} --name {name}",
        ]
    )


def test_cleanup_kills_matching_process_and_is_verified_clean(tmp_path: Path) -> None:
    tag = uuid.uuid4().hex[:8]
    session_id = f"test-{tag}"
    name = f"it3-test-{tag}"
    proc = _spawn_dummy(session_id, name)
    try:
        time.sleep(0.5)
        assert proc.pid in harness._matching_session_pids(session_id)
        assert proc.pid in harness._active_it3_claude_pids()
        sess = harness.Session(
            role="dummy",
            name=name,
            session_id=session_id,
            work_dir=tmp_path,
            tools="Bash",
            settings_path=None,
        )
        report = sess.cleanup()
        assert proc.pid in report["signaled_pids"]
        assert report["remaining_pids"] == []
        proc.wait(timeout=5)
        assert proc.pid not in harness._active_it3_claude_pids()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_non_claude_wrapper_paths_do_not_false_positive() -> None:
    sid = f"test-{uuid.uuid4().hex[:8]}"
    proc = subprocess.Popen(
        [
            "bash",
            "-c",
            f"sleep 5 --session-id {sid} /tmp/mansio-it3-code-x/claude_native_compare --name it3-x",
        ]
    )
    try:
        time.sleep(0.4)
        assert proc.pid not in harness._active_it3_claude_pids()
        assert proc.pid not in harness._matching_session_pids(sid)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_bash_tool_observations_detects_denial_and_success(tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    lines = [
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "wrapper init"}}]}}),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "Permission to use Bash has been denied because Claude Code is running in don't ask mode."}]}}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "wrapper init"}}]}}),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "content": '{"status": "initialized"}'}]}}),
    ]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    obs = harness._bash_tool_observations(transcript)
    assert len(obs) == 2
    assert obs[0]["denied"] is True
    assert obs[1]["denied"] is False
    assert '"status": "initialized"' in obs[1]["output"]
