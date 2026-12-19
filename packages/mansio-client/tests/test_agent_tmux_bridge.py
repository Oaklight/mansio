"""Tests for the optional ``mansio-agent tmux-bridge`` wake adapter."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mansio_client.agent import cli, tmux_bridge, wake

_ENV_NAMES = (
    "MANSIO_URL",
    "MANSIO_USER_ID",
    "MANSIO_TOKEN",
    "MANSIO_SESSION_ID",
    "MANSIO_WATCH_LOCK_DIR",
    "MANSIO_TMUX_BRIDGE_STATE_DIR",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)

ID1 = "01a24650-0000-7000-0000-000000000001"
ID2 = "01a24650-0000-7000-0000-000000000002"
ID3 = "01a24650-0000-7000-0000-000000000003"
CHANNEL = "dm:claude:tester2"
TARGET = "%3"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MANSIO_WATCH_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("MANSIO_TMUX_BRIDGE_STATE_DIR", str(tmp_path / "state"))


def _entry_dict(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "user": "tester2",
        "session": None,
        "target": TARGET,
        "runtime": "claude",
        "prompt_pattern": r"^>\s*$",
        "channels": [CHANNEL],
    }
    entry.update(overrides)
    return entry


def _write_map(path: Path, **overrides: Any) -> Path:
    path.write_text(
        json.dumps({"version": 1, "entries": {"tester2": _entry_dict(**overrides)}}),
        encoding="utf-8",
    )
    return path


def _entry(**overrides: Any) -> tmux_bridge.MapEntry:
    return tmux_bridge._parse_entry("tester2", _entry_dict(**overrides))


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Source:
    """Read-only message source modelling a channel and an untouched cursor."""

    def __init__(self, backlog: dict[str, list[SimpleNamespace]] | None = None) -> None:
        self.messages = {k: list(v) for k, v in (backlog or {}).items()}
        self.agent_cursor: dict[str, int] = {}
        self.calls: list[str] = []

    def add(self, channel: str, message_id: str, payload: str = "hello") -> None:
        self.messages.setdefault(channel, []).append(
            SimpleNamespace(id=message_id, sender="alice", payload=payload)
        )

    def head(self, channel: str) -> str | None:
        self.calls.append("head")
        messages = self.messages.get(channel, [])
        return messages[-1].id if messages else None

    def after(self, channel: str, message_id: str | None) -> list[SimpleNamespace]:
        self.calls.append("after")
        messages = self.messages.get(channel, [])
        ids = [m.id for m in messages]
        start = ids.index(message_id) + 1 if message_id in ids else 0
        return messages[start:]


class _Tmux:
    """Scriptable tmux that records every argv."""

    def __init__(self, screen: str = "> ", command: str = "claude", dead: bool = False) -> None:
        self.screen = screen
        self.command = command
        self.dead = dead
        self.argv: list[list[str]] = []
        self.fail = False

    def __call__(self, args: list[str]) -> tmux_bridge.TmuxResult:
        self.argv.append(list(args))
        if self.fail:
            return tmux_bridge.TmuxResult(1, "", "can't find pane: %3")
        if args[0] == "capture-pane":
            return tmux_bridge.TmuxResult(0, self.screen)
        if args[0] == "display-message":
            return tmux_bridge.TmuxResult(0, self.command + "\n")
        if args[0] == "list-panes":
            return tmux_bridge.TmuxResult(0, f"%3 {1 if self.dead else 0}\n")
        return tmux_bridge.TmuxResult(0)

    @property
    def sends(self) -> list[list[str]]:
        return [a for a in self.argv if a[0] == "send-keys"]


def _loop(
    source: _Source,
    tmux: _Tmux,
    clock: _Clock,
    *,
    entry: tmux_bridge.MapEntry | None = None,
    cycles: int = 3,
    min_wake_interval: float = 30.0,
    state: tmux_bridge.SeenState | None = None,
    stderr: Any = None,
) -> int:
    entry = entry or _entry()
    return tmux_bridge.run_loop(
        entry,
        source,
        tmux,
        state or tmux_bridge.SeenState.load(entry.user, entry.session),
        interval=1.0,
        min_wake_interval=min_wake_interval,
        max_cycles=cycles,
        stderr=stderr or open(os.devnull, "w"),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


# ── map file ────────────────────────────────────────────────────────────


def test_load_map_accepts_a_valid_entry(tmp_path: Path) -> None:
    entries = tmux_bridge.load_map(_write_map(tmp_path / "map.json", session="s-1"))
    assert entries["tester2"].target == TARGET
    assert entries["tester2"].session == "s-1"
    assert entries["tester2"].channels == (CHANNEL,)


def test_map_rejects_a_token_key(tmp_path: Path) -> None:
    path = _write_map(tmp_path / "map.json", token="secret")
    with pytest.raises(tmux_bridge.BridgeError, match="holds no secrets"):
        tmux_bridge.load_map(path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"target": "-t; kill-server"},
        {"target": "%3 Enter"},
        {"channels": ["general\nrm -rf"]},
        {"channels": ["gen;eral"]},
        {"channels": ["général"]},
        {"channels": []},
        {"user": "Not Valid"},
        {"runtime": "emacs"},
        {"prompt_pattern": "("},
        {"channels": ["dm:claude:tester2:other"], "session": "mine"},
    ],
)
def test_map_rejects_unsafe_or_inconsistent_entries(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    with pytest.raises(tmux_bridge.BridgeError):
        tmux_bridge.load_map(_write_map(tmp_path / "map.json", **overrides))


def test_directed_dm_for_the_matching_session_is_allowed() -> None:
    entry = _entry(channels=["dm:claude:tester2:mine"], session="mine")
    assert entry.channels == ("dm:claude:tester2:mine",)


def test_select_entry_requires_a_name_for_several_entries() -> None:
    entries = {"a": _entry(), "b": _entry()}
    with pytest.raises(tmux_bridge.BridgeError, match="--name is required"):
        tmux_bridge.select_entry(entries, None, None)
    with pytest.raises(tmux_bridge.BridgeError, match="maps user"):
        tmux_bridge.select_entry({"a": _entry()}, None, "someone-else")


# ── wake text ───────────────────────────────────────────────────────────


def test_wake_text_is_the_fixed_template() -> None:
    assert (
        tmux_bridge.wake_text(CHANNEL, ID1)
        == f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it."
    )


def test_wake_text_accepts_a_full_stream_address() -> None:
    channel = "project:mansio/tasks"
    assert (
        tmux_bridge.wake_text(channel, ID1)
        == f"Mansio: new message in {channel} id={ID1}. Call mansio_read and handle it."
    )


@pytest.mark.parametrize(
    ("channel", "message_id"),
    [
        ("a\x1b[2Jb", ID1),
        ("general;x", ID1),
        ("general", "not-a-uuid"),
        ("general", ID1 + "\n"),
        ("general", "ABCDEF00-0000-0000-0000-000000000000"),
    ],
)
def test_wake_text_refuses_unsafe_values(channel: str, message_id: str) -> None:
    with pytest.raises(tmux_bridge.BridgeError):
        tmux_bridge.wake_text(channel, message_id)


# ── loop behavior ───────────────────────────────────────────────────────


def test_wake_uses_exact_argv_and_never_types_content() -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)  # arm at the empty head
    source.add(CHANNEL, ID1, payload="SECRET-PAYLOAD rm -rf /")
    source.messages[CHANNEL][-1].sender = "evil;sender"
    _loop(source, tmux, clock, cycles=1)

    assert tmux.argv == [
        ["capture-pane", "-p", "-t", TARGET],
        [
            "send-keys",
            "-t",
            TARGET,
            "-l",
            "--",
            f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it.",
        ],
        ["send-keys", "-t", TARGET, "Enter"],
    ]
    flat = json.dumps(tmux.argv)
    assert "SECRET-PAYLOAD" not in flat
    assert "evil" not in flat


def test_backlog_is_not_replayed_on_first_arm() -> None:
    source = _Source({CHANNEL: [SimpleNamespace(id=ID1, sender="a", payload="old")]})
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=3)
    assert tmux.sends == []

    source.add(CHANNEL, ID2)
    _loop(source, tmux, clock, cycles=1)
    assert [a[-1] for a in tmux.sends if a[-1] != "Enter"] == [
        f"Mansio: new message in {CHANNEL} id={ID2}. Call mansio_read and handle it."
    ]


def test_channel_created_after_arming_still_wakes() -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, cycles=1)
    assert len(tmux.sends) == 2  # text + Enter


def test_each_message_wakes_once_across_cycles_and_restarts() -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, cycles=4)
    assert len(tmux.sends) == 2

    # A new process reads the persisted seen state and does not repeat the wake.
    _loop(source, tmux, clock, cycles=3)
    assert len(tmux.sends) == 2


def test_busy_pane_is_skipped_and_the_message_stays_pending() -> None:
    source = _Source()
    tmux = _Tmux(screen="Thinking... (esc to interrupt)")
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, cycles=4)
    assert tmux.sends == []

    tmux.screen = "> "
    _loop(source, tmux, clock, cycles=1)
    assert len(tmux.sends) == 2


def test_a_draft_at_the_prompt_is_not_overwritten() -> None:
    source = _Source()
    tmux = _Tmux(screen="> half typed thought")
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, cycles=3)
    assert tmux.sends == []


def test_only_the_last_nonblank_line_decides_idleness() -> None:
    source = _Source()
    tmux = _Tmux(screen="> \nstill streaming output\n\n")
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, cycles=2)
    assert tmux.sends == []


def test_backoff_grows_while_busy() -> None:
    source = _Source()
    tmux = _Tmux(screen="busy")
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    start = clock.now
    _loop(source, tmux, clock, cycles=4)
    # The delay doubles per busy cycle; the last cycle returns before sleeping.
    assert clock.now - start == pytest.approx(2.0 + 4.0 + 8.0)


def test_command_mismatch_counts_as_busy() -> None:
    entry = _entry(command=r"^claude$")
    source = _Source()
    tmux = _Tmux(command="bash")
    clock = _Clock()
    _loop(source, tmux, clock, entry=entry, cycles=1)
    source.add(CHANNEL, ID1)
    _loop(source, tmux, clock, entry=entry, cycles=2)
    assert tmux.sends == []
    assert ["display-message", "-p", "-t", TARGET, "#{pane_current_command}"] in tmux.argv


def test_rate_limit_spaces_wakes_per_pane() -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    source.add(CHANNEL, ID2)
    _loop(source, tmux, clock, cycles=2, min_wake_interval=30.0)
    assert len(tmux.sends) == 2  # one wake (text + Enter) for ID1 only

    clock.now += 30
    _loop(source, tmux, clock, cycles=1, min_wake_interval=30.0)
    texts = [a[-1] for a in tmux.sends if a[-1] != "Enter"]
    assert texts == [
        f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it.",
        f"Mansio: new message in {CHANNEL} id={ID2}. Call mansio_read and handle it.",
    ]


def test_bridge_never_touches_the_agent_cursor() -> None:
    class Client:
        def __init__(self) -> None:
            self.reads: list[dict[str, Any]] = []
            self.polled = False

        def channel_read(self, channel: str, **kwargs: Any) -> list[SimpleNamespace]:
            self.reads.append(kwargs)
            return [SimpleNamespace(id=ID1, sender="alice", payload="x")]

        def channel_poll(self, *args: Any, **kwargs: Any) -> list[Any]:
            self.polled = True
            raise AssertionError("the bridge must not advance the cursor")

    client = Client()
    source = tmux_bridge.ClientSource(client)  # type: ignore[arg-type]
    assert source.head(CHANNEL) == ID1
    assert [m.id for m in source.after(CHANNEL, ID1)] == [ID1]
    assert not client.polled
    assert all(call.get("include_own") is not None for call in client.reads)


def test_tmux_failures_are_visible_and_stop_the_bridge(
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, ID1)
    tmux.fail = True
    code = _loop(source, tmux, clock, cycles=20, stderr=sys.stderr)
    assert code == 1
    err = capsys.readouterr().err
    assert "can't find pane" in err
    assert "giving up" in err
    assert tmux.sends == []


def test_unsafe_message_id_is_skipped_not_typed() -> None:
    source = _Source()
    tmux = _Tmux()
    clock = _Clock()
    _loop(source, tmux, clock, cycles=1)
    source.add(CHANNEL, "bad id; rm -rf /")
    _loop(source, tmux, clock, cycles=2)
    assert tmux.sends == []


def test_state_file_is_private(tmp_path: Path) -> None:
    source = _Source()
    _loop(source, _Tmux(), _Clock(), cycles=1)
    files = list((tmp_path / "state").glob("*.json"))
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "state").stat().st_mode) == 0o700


# ── fake tmux executable on PATH ────────────────────────────────────────


def _fake_tmux_dir(tmp_path: Path, screen: str) -> tuple[Path, Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "tmux.log"
    screen_file = tmp_path / "screen.txt"
    screen_file.write_text(screen, encoding="utf-8")
    script = bindir / "tmux"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'capture-pane':\n"
        f"    sys.stdout.write(open({str(screen_file)!r}).read())\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return bindir, log


class _FakeClient:
    constructed: list[dict[str, Any]] = []

    def __init__(
        self,
        url: str,
        user_id: str,
        token: str | None = None,
        session_id: Any = None,
        **kwargs: Any,
    ):
        self.token = token
        self.sent = False
        _FakeClient.constructed.append(
            {"session_id": session_id, **kwargs},
        )

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def channel_read(self, channel: str, **kwargs: Any) -> list[SimpleNamespace]:
        if kwargs.get("limit") == 1:
            return []
        return [SimpleNamespace(id=ID1, sender="alice", payload="TOP-SECRET")]


def test_run_drives_a_fake_tmux_executable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bindir, log = _fake_tmux_dir(tmp_path, "> \n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "tester2")
    monkeypatch.setenv("MANSIO_TOKEN", "super-secret-token")
    monkeypatch.setattr(tmux_bridge, "MansioClient", _FakeClient)
    map_path = _write_map(tmp_path / "map.json")

    # First pass arms at the (empty) head; second pass sees ID1 and wakes.
    for _ in range(2):
        code = tmux_bridge.run(
            map_path=map_path, name=None, token=None, once=True, min_wake_interval=0
        )
        assert code == 0

    argv = [json.loads(line) for line in log.read_text().splitlines()]
    assert argv[1][:5] == ["send-keys", "-t", TARGET, "-l", "--"]
    assert (
        argv[1][5] == f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it."
    )
    assert argv[2] == ["send-keys", "-t", TARGET, "Enter"]
    flat = log.read_text()
    assert "super-secret-token" not in flat
    assert "TOP-SECRET" not in flat


def test_run_pins_the_mapped_session_instead_of_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A null map session must not fall back to the runtime's session env."""
    bindir, _ = _fake_tmux_dir(tmp_path, "> \n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "tester2")
    monkeypatch.setenv("MANSIO_SESSION_ID", "env-session")
    monkeypatch.setattr(tmux_bridge, "MansioClient", _FakeClient)
    _FakeClient.constructed.clear()

    code = tmux_bridge.run(
        map_path=_write_map(tmp_path / "map.json"),
        name=None,
        token=None,
        once=True,
        min_wake_interval=0,
    )

    assert code == 0
    assert _FakeClient.constructed == [
        {"session_id": None, "derive_session_id": False, "announce": False}
    ]


def test_missing_tmux_is_unsupported_and_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    map_path = _write_map(tmp_path / "map.json")

    assert tmux_bridge.run(map_path=map_path, name=None, token=None, once=True) == 1
    assert "unsupported" in capsys.readouterr().err

    assert tmux_bridge.doctor(map_path=map_path, name=None, token=None) == 1
    assert "[FAIL] tmux: unsupported" in capsys.readouterr().out
    assert not (tmp_path / "state").exists()
    assert not (tmp_path / "locks").exists()


def test_cli_wires_the_subcommands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(tmux_bridge, "run", lambda **kw: seen.update(run=kw) or 0)
    monkeypatch.setattr(tmux_bridge, "doctor", lambda **kw: seen.update(doctor=kw) or 0)

    cli.main(["tmux-bridge", "--map", "m.json", "--name", "tester2", "--once"])
    assert seen["run"]["map_path"] == Path("m.json")
    assert seen["run"]["once"] is True

    cli.main(["doctor", "tmux", "--map", "m.json"])
    assert seen["doctor"]["map_path"] == Path("m.json")

    with pytest.raises(SystemExit):
        cli.main(["doctor", "tmux"])


# ── doctor ──────────────────────────────────────────────────────────────


def _doctor(tmp_path: Path, tmux: _Tmux, **kwargs: Any) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = tmux_bridge.doctor(
        map_path=_write_map(tmp_path / "map.json", **kwargs.pop("overrides", {})),
        name=None,
        token=kwargs.pop("token", None),
        out=lines.append,
        runner=tmux,
        source_factory=kwargs.pop("source_factory", None),
    )
    return code, lines


def _connected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "tester2")


def test_doctor_fails_for_a_dead_pane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _connected(monkeypatch)
    code, lines = _doctor(tmp_path, _Tmux(dead=True), source_factory=lambda e, u, t: _Source())

    assert code == 1
    assert any("dead" in line for line in lines)


def test_doctor_passes_for_an_idle_mapped_pane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _connected(monkeypatch)
    tmux = _Tmux()
    code, lines = _doctor(tmp_path, tmux, source_factory=lambda e, u, t: _Source())
    assert code == 0, lines
    assert all(line.startswith("[ok]") for line in lines)
    # Doctor only inspects; it never types.
    assert tmux.sends == []


def test_doctor_reports_a_missing_target(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _connected(monkeypatch)
    tmux = _Tmux()
    tmux.fail = True
    code, lines = _doctor(tmp_path, tmux)
    assert code == 1
    assert any(line.startswith("[FAIL] target") for line in lines)


def test_doctor_reports_a_prompt_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _connected(monkeypatch)
    code, lines = _doctor(
        tmp_path, _Tmux(screen="still working"), source_factory=lambda e, u, t: _Source()
    )
    assert code == 1
    assert any(line.startswith("[FAIL] prompt") for line in lines)


def test_doctor_reports_an_identity_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MANSIO_URL", "http://localhost:8742")
    monkeypatch.setenv("MANSIO_USER_ID", "someone-else")
    code, lines = _doctor(tmp_path, _Tmux())
    assert code == 1
    assert any(line.startswith("[FAIL] identity") for line in lines)


def test_doctor_redacts_the_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _connected(monkeypatch)

    def boom(entry: Any, url: str, token: str | None) -> Any:
        raise RuntimeError("401 for super-secret-token")

    code, lines = _doctor(tmp_path, _Tmux(), token="super-secret-token", source_factory=boom)
    assert code == 1
    assert "super-secret-token" not in "\n".join(lines)


# ── real tmux (skipped when unavailable; a skip is not a pass) ──────────


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_real_tmux_receives_exactly_the_fixed_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    socket_dir = tmp_path / "tmuxsock"
    socket_dir.mkdir(mode=0o700)
    monkeypatch.setenv("TMUX_TMPDIR", str(socket_dir))
    monkeypatch.delenv("TMUX", raising=False)
    tmux_path = shutil.which("tmux")
    assert tmux_path is not None
    subprocess.run(
        [
            tmux_path,
            "new-session",
            "-d",
            "-s",
            "bridge",
            "-x",
            "200",
            "-y",
            "20",
            "sh -c 'printf \"> \"; exec cat'",
        ],
        check=True,
    )
    try:
        entry = _entry(target="bridge:0.0")
        runner = tmux_bridge.make_runner(tmux_path)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if tmux_bridge.pane_state(runner, entry)[0]:
                break
            time.sleep(0.05)
        else:
            pytest.fail("pane never showed the prompt")

        tmux_bridge.inject(runner, entry, CHANNEL, ID1)

        expected = f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it."
        deadline = time.monotonic() + 5
        screen = ""
        while time.monotonic() < deadline:
            screen = runner(["capture-pane", "-p", "-t", entry.target]).stdout
            if expected in screen:
                break
            time.sleep(0.05)
        assert expected in screen
    finally:
        subprocess.run([tmux_path, "kill-server"], check=False)


def test_busy_pattern_handles_a_status_bar_below_the_prompt() -> None:
    """Full-screen TUIs keep the prompt above a status bar; busy wins, then prompt."""
    entry = _entry(prompt_pattern=r"^❯$", busy_pattern="esc to interrupt")
    idle = _Tmux(screen="some output\n❯ \n⏵⏵ auto mode on\n")
    busy = _Tmux(screen="❯ \nworking… (esc to interrupt)\n⏵⏵ auto mode on\n")
    draft = _Tmux(screen="❯ half typed thought\n⏵⏵ auto mode on\n")
    assert tmux_bridge.pane_state(idle, entry) == (True, "idle")
    assert tmux_bridge.pane_state(busy, entry)[0] is False
    assert tmux_bridge.pane_state(draft, entry)[0] is False


def test_load_map_accepts_a_busy_pattern(tmp_path: Path) -> None:
    entries = tmux_bridge.load_map(
        _write_map(tmp_path / "map.json", busy_pattern="esc to interrupt")
    )
    assert entries["tester2"].busy_pattern is not None


def test_auto_target_comes_from_presence_metadata() -> None:
    rows = [
        SimpleNamespace(
            user_id="tester2",
            session_id="s-1",
            status="online",
            last_seen="2026-01-01T00:00:00Z",
            metadata={"cwd": "/work/x", "tmux": {"pane": "%7", "socket": "default"}},
        )
    ]
    entry = _entry(session="s-1", target=None)
    assert tmux_bridge.resolve_auto_target(rows, entry) == ("%7", "default", "/work/x")


def test_auto_target_requires_tmux_metadata() -> None:
    rows = [
        SimpleNamespace(
            user_id="tester2", session_id="", status="online", last_seen="x", metadata={}
        )
    ]
    with pytest.raises(tmux_bridge.BridgeError, match="tmux pane metadata"):
        tmux_bridge.resolve_auto_target(rows, _entry(target=None))


def _row(
    session_id: str, pane: str, *, status: str = "online", host: str | None = None, cwd: str = "/w"
) -> SimpleNamespace:
    metadata: dict[str, Any] = {"cwd": cwd, "tmux": {"pane": pane, "socket": "default"}}
    if host is not None:
        metadata["host"] = host
    return SimpleNamespace(
        user_id="tester2",
        session_id=session_id,
        status=status,
        last_seen="2026-01-01",
        metadata=metadata,
    )


def test_auto_target_prefers_the_requested_session() -> None:
    rows = [_row("s-1", "%7"), _row("s-2", "%8")]
    assert tmux_bridge.resolve_auto_target(rows, _entry(session="s-2", target=None))[0] == "%8"


def test_auto_target_refuses_ambiguous_panes_without_a_session() -> None:
    rows = [_row("s-1", "%7"), _row("s-2", "%8")]
    with pytest.raises(tmux_bridge.BridgeError, match="several tmux panes"):
        tmux_bridge.resolve_auto_target(rows, _entry(target=None))


def test_auto_target_ignores_offline_rows() -> None:
    rows = [_row("s-1", "%7", status="offline")]
    with pytest.raises(tmux_bridge.BridgeError, match="tmux pane metadata"):
        tmux_bridge.resolve_auto_target(rows, _entry(session="s-1", target=None))


def test_auto_target_ignores_a_row_from_another_host() -> None:
    rows = [_row("s-1", "%7", host="another-host")]
    with pytest.raises(tmux_bridge.BridgeError, match="tmux pane metadata"):
        tmux_bridge.resolve_auto_target(rows, _entry(session="s-1", target=None))


def test_auto_target_ignores_an_unsafe_pane_value() -> None:
    rows = [_row("s-1", "%7; rm -rf /")]
    with pytest.raises(tmux_bridge.BridgeError, match="tmux pane metadata"):
        tmux_bridge.resolve_auto_target(rows, _entry(session="s-1", target=None))


def test_runner_passes_the_socket_to_tmux(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(args: list[str], **_: Any) -> SimpleNamespace:
        seen.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(tmux_bridge.subprocess, "run", fake_run)
    runner = tmux_bridge.make_runner("/usr/bin/tmux", "default")
    runner(["display-message", "-p", "-t", "%7", "#{pane_current_path}"])
    assert seen[0][:3] == ["/usr/bin/tmux", "-L", "default"]


def test_pane_path_mismatch_reports_not_found_and_difference() -> None:
    entry = _entry(target="%7")
    missing = tmux_bridge.TmuxResult(1, "", "can't find pane")
    assert "cannot find" in (tmux_bridge._pane_path_mismatch(lambda a: missing, entry, "/w") or "")
    wrong = tmux_bridge.TmuxResult(0, "/other\n", "")
    assert "runs in" in (tmux_bridge._pane_path_mismatch(lambda a: wrong, entry, "/w") or "")
    right = tmux_bridge.TmuxResult(0, "/w\n", "")
    assert tmux_bridge._pane_path_mismatch(lambda a: right, entry, "/w") is None


def test_a_dialog_is_not_treated_as_an_empty_prompt() -> None:
    entry = _entry(prompt_pattern=r"^❯", busy_pattern="esc to interrupt")
    dialog = _Tmux(screen="❯ 1. Yes\n2. No\nEnter to confirm\n")
    assert tmux_bridge.pane_state(dialog, entry)[0] is False


def test_tmux_wake_route_uses_a_fixed_line_and_enqueue_ack() -> None:
    native_calls: list[str] = []
    typed: list[str] = []
    handlers = {
        "native_turn": lambda: native_calls.append("native"),
        "tmux": lambda: typed.append(tmux_bridge.wake_text(CHANNEL, ID1)),
    }

    decision, receipt = wake.dispatch(
        {"wake": "tmux", "tier_support": []},
        message_id=ID1,
        handlers=handlers,
    )

    assert native_calls == []
    assert decision.path == "tmux"
    assert receipt.state == "enqueued"
    assert typed == [f"Mansio: new message in {CHANNEL} id={ID1}. Call mansio_read and handle it."]


def test_busy_pattern_tolerates_a_horizontal_rule_between_prompt_and_status() -> None:
    """A full-screen TUI may draw a rule above the status bar, under the prompt."""
    entry = _entry(prompt_pattern=r"^❯\s*$", busy_pattern="esc to interrupt")
    idle = _Tmux(
        screen=(
            "● done\n"
            "────────────────────────────────────────\n"
            "❯\n"
            "────────────────────────────────────────\n"
            "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
        )
    )
    busy = _Tmux(
        screen=(
            "❯\n"
            "────────────────────────────────────────\n"
            "  ⏵⏵ bypass permissions on · esc to interrupt\n"
        )
    )
    draft = _Tmux(
        screen=(
            "❯ half typed thought\n"
            "────────────────────────────────────────\n"
            "  ⏵⏵ bypass permissions on\n"
        )
    )
    assert tmux_bridge.pane_state(idle, entry) == (True, "idle")
    assert tmux_bridge.pane_state(busy, entry)[0] is False
    assert tmux_bridge.pane_state(draft, entry)[0] is False
