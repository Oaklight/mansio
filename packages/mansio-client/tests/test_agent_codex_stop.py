"""Tests for the experimental Codex Stop-hook handler."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mansio_client.agent import codex_stop, config, watch


def _hook_json(**payload: object) -> io.StringIO:
    return io.StringIO(json.dumps(payload))


def test_handler_reads_session_id_from_hook_json_and_queues_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}
    queued: list[str] = []

    def watcher(**kwargs: object) -> int:
        seen.update(kwargs)
        return watch.WAKE_EXIT_CODE

    def queue(session_id: str) -> int:
        queued.append(session_id)
        return 0

    monkeypatch.delenv("MANSIO_WAKE_TIMEOUT", raising=False)
    code = codex_stop.run(
        stdin=_hook_json(session_id="session-1"),
        watcher=watcher,
        queue=queue,
    )

    assert code == 0
    assert seen["poll_format"] == "codex"
    assert seen["session_id"] == "session-1"
    assert seen["timeout"] == config.CODEX_STOP_WAKE_TIMEOUT_SECONDS
    assert queued == ["session-1"]


def test_stop_payload_refreshes_the_codex_session_handoff(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    code = codex_stop.run(
        stdin=_hook_json(session_id="session-1", cwd=str(workspace)),
        watcher=lambda **kwargs: 0,
        queue=lambda _: 0,
    )

    assert code == 0
    records = list((tmp_path / "codex-state").glob("*/*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["session_id"] == "session-1"
    assert record["cwd"] == str(workspace.resolve())


def test_null_or_missing_session_is_a_no_op() -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WAKE_EXIT_CODE

    for payload in ({"session_id": None}, {"stop_hook_active": False}, {"session_id": ""}):
        assert codex_stop.run(stdin=_hook_json(**payload), watcher=watcher, queue=lambda _: 0) == 0
    assert called is False


def test_malformed_payload_is_a_no_op() -> None:
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WAKE_EXIT_CODE

    assert codex_stop.run(stdin=io.StringIO("not json"), watcher=watcher, queue=lambda _: 0) == 0
    assert called is False


def test_timeout_does_not_queue() -> None:
    queued: list[str] = []

    code = codex_stop.run(
        stdin=_hook_json(session_id="session-1"),
        watcher=lambda **kwargs: 0,
        queue=lambda session_id: queued.append(session_id) or 0,
    )

    assert code == 0
    assert queued == []


def test_watcher_failure_is_visible(capsys: pytest.CaptureFixture[str]) -> None:
    queued: list[str] = []

    code = codex_stop.run(
        stdin=_hook_json(session_id="session-1"),
        watcher=lambda **kwargs: 1,
        queue=lambda session_id: queued.append(session_id) or 0,
    )

    assert code == 1
    assert queued == []
    assert "watcher exited 1" in capsys.readouterr().err


def test_queue_failure_is_visible() -> None:
    assert (
        codex_stop.run(
            stdin=_hook_json(session_id="session-1"),
            watcher=lambda **kwargs: watch.WAKE_EXIT_CODE,
            queue=lambda _: 1,
        )
        == 1
    )


def test_queue_command_uses_fixed_prompt_without_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        seen.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(codex_stop.subprocess, "run", fake_run)
    assert codex_stop._queue_wake("session-1") == 0

    argv = seen[0]
    assert argv[:4] == ["codex", "queue", "--thread", "session-1"]
    assert argv[4] == "--message"
    assert "mansio_read" in argv[5]
    assert "MANSIO_TOKEN" not in " ".join(argv)
    assert "payload" not in " ".join(argv)


def test_cli_wires_the_hidden_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    from mansio_client.agent import cli

    seen: dict[str, object] = {}

    def fake_run(**kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(codex_stop, "run", fake_run)
    cli.main(["codex-stop-hook", "--timeout", "30"])

    assert seen == {"timeout": 30.0, "channels": None}

    cli.main(
        [
            "codex-stop-hook",
            "--timeout",
            "30",
            "--channels",
            "project:example/coordination,project:example/tasks",
        ]
    )
    assert seen == {
        "timeout": 30.0,
        "channels": ["project:example/coordination", "project:example/tasks"],
    }


def test_watcher_busy_is_a_silent_no_op(capsys: pytest.CaptureFixture[str]) -> None:
    """A busy watcher means another scope's lock owns the wake."""
    assert watch.WATCHER_BUSY_EXIT_CODE == 3
    queued: list[str] = []
    called = False

    def watcher(**kwargs: object) -> int:
        nonlocal called
        called = True
        return watch.WATCHER_BUSY_EXIT_CODE

    code = codex_stop.run(
        stdin=_hook_json(session_id="session-1"),
        watcher=watcher,
        queue=lambda session_id: queued.append(session_id) or 0,
    )

    assert code == 0
    assert called is True
    assert queued == []
    assert capsys.readouterr().err == ""
