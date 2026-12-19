"""Tests for the static wake-probe runtime profiles."""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

import pytest
from mansio_client.agent import config
from mansio_client.agent.wake_probe_profiles import (
    PROFILES,
    WakeProbeProfile,
    profile_for,
)

RUNTIMES = ("claude", "codex", "opencode", "agy", "pi")
ACK_TERMS = {
    "claude": "transcript",
    "codex": "`turn/completed`",
    "opencode": "session messages",
    "agy": "`session/update`",
    "pi": "extension echo",
}


@pytest.mark.parametrize("name", RUNTIMES)
def test_profile_exposes_frozen_fields(name: str) -> None:
    profile = profile_for(name)
    assert isinstance(profile, WakeProbeProfile)
    assert profile is PROFILES[name]
    assert profile.name == name
    assert profile.session_source in config.SESSION_SOURCES
    assert isinstance(profile.prerequisites, tuple)
    assert profile.prerequisites
    assert all(isinstance(item, str) and item for item in profile.prerequisites)
    assert isinstance(profile.notes, str) and profile.notes
    assert ACK_TERMS[name] in profile.notes
    with pytest.raises(dataclasses.FrozenInstanceError):
        profile.name = "changed"


@pytest.mark.parametrize("name", ["", "unknown", "CLAUDE", "claude-code"])
def test_profile_for_rejects_unknown_runtime(name: str) -> None:
    with pytest.raises(config.ConfigError):
        profile_for(name)


@pytest.mark.parametrize("name", RUNTIMES)
def test_echo_path_stays_under_workspace(name: str, tmp_path: Path) -> None:
    path = profile_for(name).echo_path_builder("session-123", tmp_path)
    assert isinstance(path, Path)
    assert tmp_path in path.parents
    assert path.name == f"{name}-session-123.echo"
    assert path.suffix == ".echo"


@pytest.mark.parametrize(
    ("session_id", "safe_part"),
    [
        ("simple", "simple"),
        ("a/b\\c:d", "a-b-c-d"),
        ("../..", "unknown"),
        ("/home/pding/secret", "home-pding-secret"),
        ("a" * 80, "a" * 64),
        ("", "unknown"),
    ],
)
def test_session_id_is_sanitized_into_one_component(
    session_id: str, safe_part: str, tmp_path: Path
) -> None:
    path = profile_for("claude").echo_path_builder(session_id, tmp_path)
    assert tmp_path in path.parents
    assert ".." not in path.relative_to(tmp_path).parts
    assert path.name.endswith(f"-{safe_part}.echo")


def test_paths_are_deterministic_and_separated(tmp_path: Path) -> None:
    profiles = [profile_for(name) for name in RUNTIMES]
    builder = profiles[0].echo_path_builder
    assert builder("s1", tmp_path) == builder("s1", tmp_path)
    assert builder("s1", tmp_path) != builder("s2", tmp_path)
    assert builder("s1", tmp_path) != builder("s1", tmp_path / "other")
    names = {profile.echo_path_builder("s1", tmp_path).name for profile in profiles}
    assert len(names) == len(RUNTIMES)


def test_workspace_may_be_a_string(tmp_path: Path) -> None:
    path = profile_for("pi").echo_path_builder("abc", str(tmp_path))
    assert path == tmp_path / ".mansio" / "wake-probe" / "pi-abc.echo"


def test_builders_do_not_touch_filesystem_or_spawn(monkeypatch, tmp_path: Path) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("probe builder had a side effect")

    for owner, attribute in (
        (Path, "exists"),
        (Path, "is_dir"),
        (Path, "mkdir"),
        (Path, "read_text"),
        (Path, "write_text"),
        (Path, "stat"),
        (Path, "resolve"),
        (Path, "home"),
        (os, "getcwd"),
        (subprocess, "run"),
        (subprocess, "Popen"),
    ):
        monkeypatch.setattr(owner, attribute, forbidden)

    for profile in PROFILES.values():
        path = profile.echo_path_builder("session-xyz", tmp_path)
        assert path.name.endswith("session-xyz.echo")
