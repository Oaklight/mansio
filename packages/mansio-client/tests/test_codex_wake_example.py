"""Tests for the Codex Stop + ``codex queue`` example hook."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "examples" / "adapters" / "codex-cli" / "stop-queue-wake.sh"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not SCRIPT.is_file(),
    reason="the example hook is a POSIX bash script",
)

_SESSION_ID = "01a2465f-565b-71d1-907d-cc435ba87e42"


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _run(
    tmp_path: Path,
    *,
    watch_exit: int,
    queue_exit: int = 0,
    payload: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    watch_args = tmp_path / "watch-args"
    queue_args = tmp_path / "queue-args"

    _write_executable(
        bin_dir / "mansio-agent",
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(watch_args))}\n"
        "printf 'WATCH-STDERR-SECRET' >&2\n"
        f"exit {watch_exit}\n",
    )
    _write_executable(
        bin_dir / "codex",
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(queue_args))}\n"
        f"exit {queue_exit}\n",
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    if payload is None:
        payload = json.dumps(
            {
                "session_id": _SESSION_ID,
                "last_assistant_message": "PAYLOAD-SECRET",
            }
        )
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        input=payload,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    return proc, watch_args, queue_args


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def test_wake_queues_fixed_prompt_without_payload(tmp_path: Path) -> None:
    proc, watch_args, queue_args = _run(tmp_path, watch_exit=2)

    assert proc.returncode == 0
    watch = _lines(watch_args)
    assert watch[:5] == [
        "watch",
        "--format",
        "codex",
        "--session-id",
        _SESSION_ID,
    ]
    queued = _lines(queue_args)
    assert queued[:4] == ["queue", "--thread", _SESSION_ID, "--message"]
    assert "PAYLOAD-SECRET" not in " ".join(queued)
    assert "WATCH-STDERR-SECRET" not in proc.stdout + proc.stderr


def test_no_message_does_not_queue(tmp_path: Path) -> None:
    proc, watch_args, queue_args = _run(tmp_path, watch_exit=0)

    assert proc.returncode == 0
    assert _lines(watch_args)
    assert not queue_args.exists()


def test_watcher_failure_is_visible(tmp_path: Path) -> None:
    proc, _watch_args, queue_args = _run(tmp_path, watch_exit=1)

    assert proc.returncode == 1
    assert "watcher exited 1" in proc.stderr
    assert not queue_args.exists()


def test_missing_session_is_a_no_op(tmp_path: Path) -> None:
    proc, watch_args, queue_args = _run(
        tmp_path, watch_exit=2, payload=json.dumps({"stop_hook_active": False})
    )

    assert proc.returncode == 0
    assert not watch_args.exists()
    assert not queue_args.exists()


def test_malformed_payload_is_a_no_op(tmp_path: Path) -> None:
    proc, watch_args, queue_args = _run(tmp_path, watch_exit=2, payload="not json")

    assert proc.returncode == 0
    assert not watch_args.exists()
    assert not queue_args.exists()


def test_queue_failure_is_visible(tmp_path: Path) -> None:
    proc, _watch_args, queue_args = _run(tmp_path, watch_exit=2, queue_exit=1)

    assert proc.returncode == 1
    assert "codex queue failed" in proc.stderr
    assert _lines(queue_args)
    assert "PAYLOAD-SECRET" not in proc.stderr


_HOOKS = REPO_ROOT / "examples" / "adapters" / "codex-cli" / "hooks-idle-wake.json"
_README = REPO_ROOT / "examples" / "adapters" / "codex-cli" / "README.md"


def test_null_session_is_a_no_op(tmp_path: Path) -> None:
    proc, watch_args, queue_args = _run(
        tmp_path, watch_exit=2, payload=json.dumps({"session_id": None})
    )

    assert proc.returncode == 0
    assert not watch_args.exists()
    assert not queue_args.exists()


def test_wake_prompt_reads_history_after_cursor_advance(tmp_path: Path) -> None:
    proc, _watch_args, queue_args = _run(tmp_path, watch_exit=2)

    assert proc.returncode == 0
    queued = _lines(queue_args)
    message = queued[queued.index("--message") + 1]
    assert "mansio_read" in message
    assert "mansio_check_unread" not in message
    assert "advanced the cursor" in message


def test_hook_fragment_is_stop_only_and_uses_codex_home() -> None:
    data = json.loads(_HOOKS.read_text(encoding="utf-8"))

    assert set(data["hooks"]) == {"Stop"}
    entry = data["hooks"]["Stop"][0]["hooks"][0]
    assert entry["async"] is True
    assert "${CODEX_HOME:-$HOME/.codex}/stop-queue-wake.sh" in entry["command"]
    assert "git rev-parse" not in entry["command"]
    watcher_timeout = int(entry["command"].split("MANSIO_WAKE_TIMEOUT=")[1].split()[0])
    assert entry["timeout"] > watcher_timeout


def test_readme_uses_the_same_hook_path() -> None:
    readme = _README.read_text(encoding="utf-8")

    assert "${CODEX_HOME:-$HOME/.codex}/stop-queue-wake.sh" in readme
    assert "git rev-parse" not in readme
    assert "mansio_check_unread` may show zero" in readme
