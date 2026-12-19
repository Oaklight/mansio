"""Config merging, atomic writes, and identity generation for ``mansio-agent``."""

from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import shlex
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

MCP_NAME = "mansio"
HOOK_TIMEOUT_SECONDS = 15
HOOK_MATCHER = "startup|resume"
MANAGED_COMMAND_PREFIX = "mansio-agent poll"
WAKE_COMMAND = "mansio-agent"
WAKE_COMMAND_PREFIX = "mansio-agent watch"
WAKE_TIMEOUT_SECONDS = 86390.0
WAKE_HOST_TIMEOUT_SECONDS = 86400.0
CODEX_STOP_HOOK_COMMAND = "mansio-agent codex-stop-hook"
CODEX_STOP_WAKE_TIMEOUT_SECONDS = 590.0
CODEX_STOP_HOST_TIMEOUT_SECONDS = 600.0
OPENCODE_PLUGIN_NAME = "mansio-wake.js"
OPENCODE_WAKE_TIMEOUT_SECONDS = 3600.0
AGY_STOP_HOOK_COMMAND = "mansio-agent agy-stop-hook"
AGY_HOOK_NAME = "mansio-wake"
AGY_STOP_WAKE_TIMEOUT_SECONDS = 20.0
AGY_STOP_HOST_TIMEOUT_SECONDS = 30.0

TOOL_SURFACES = frozenset({"mcp", "cli", "file", "native"})
SESSION_SOURCES = frozenset({"hook_payload", "env", "local_config"})
WAKE_MODES = frozenset(
    {"native_turn", "hook_rearm", "daemon", "scheduled", "tmux", "next_turn_only"}
)
TIER_VALUES = frozenset({"steer", "aside", "nextTurn"})

USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
_TOKEN_RE = re.compile(r'(MANSIO_TOKEN"?\s*[=:]\s*)"[^"]*"')


class ConfigError(ValueError):
    """The target config has an unexpected shape."""


@dataclass(frozen=True)
class RuntimeManifest:
    """Frozen per-CLI description of the available agent surfaces.

    The installer and the wake/tier routers read this manifest instead of
    branching on a runtime name. ``mcp=False`` skips MCP registration; the
    installer still writes the hook, the local config and the skill so the
    runtime can use another tool surface.

    Attributes:
        name: Runtime id, matching the key in ``runtimes.RUNTIMES``.
        tool_surface: One of ``mcp``, ``cli``, ``file`` or ``native``.
        mcp: Whether the installer registers ``mansio-mcp``.
        hooks_file: Config path the installer writes hooks to, or ``None``.
        session_src: Where the runtime session comes from.
        tier_support: Tiers backed by a native primitive on this runtime.
        wake: Native idle-wake mechanism for this runtime.
        min_cli_version: Version floor for a hook or event, if one exists.
        degradation: Explicit next step when a tier or wake is unavailable.
        wake_driver: Registry key of the native idle-wake driver, if one exists.
    """

    name: str
    tool_surface: str
    mcp: bool
    hooks_file: Path | None
    session_src: str
    tier_support: frozenset[str]
    wake: str
    min_cli_version: str | None = None
    degradation: str = ""
    wake_driver: str | None = None

    def __post_init__(self) -> None:
        if self.tool_surface not in TOOL_SURFACES:
            raise ConfigError(f"unknown tool surface {self.tool_surface!r}")
        if self.session_src not in SESSION_SOURCES:
            raise ConfigError(f"unknown session source {self.session_src!r}")
        if self.wake not in WAKE_MODES:
            raise ConfigError(f"unknown wake mode {self.wake!r}")
        unknown = frozenset(self.tier_support) - TIER_VALUES
        if unknown:
            raise ConfigError(f"unknown tier(s): {', '.join(sorted(unknown))}")
        object.__setattr__(self, "tier_support", frozenset(self.tier_support))


MANIFESTS: dict[str, RuntimeManifest] = {
    "claude-code": RuntimeManifest(
        name="claude-code",
        tool_surface="mcp",
        mcp=True,
        hooks_file=Path(".claude") / "settings.json",
        session_src="hook_payload",
        tier_support=frozenset({"aside", "nextTurn"}),
        wake="hook_rearm",
        wake_driver="claude",
        degradation=(
            "Claude Code has no native mid-turn steer; use the Stop hook as "
            "wake-with-context or tag an aside/nextTurn pointer"
        ),
    ),
    "codex": RuntimeManifest(
        name="codex",
        tool_surface="mcp",
        mcp=True,
        hooks_file=Path(".codex") / "hooks.json",
        session_src="hook_payload",
        tier_support=frozenset({"steer", "aside", "nextTurn"}),
        wake="hook_rearm",
        wake_driver="codex",
        min_cli_version="0.149.1",
        degradation="turn/steer needs an active turn; re-arm with the Stop hook or use a saved thread",
    ),
    "opencode": RuntimeManifest(
        name="opencode",
        tool_surface="mcp",
        mcp=True,
        hooks_file=Path(".opencode") / OPENCODE_PLUGIN_NAME,
        session_src="env",
        tier_support=frozenset({"aside", "nextTurn"}),
        wake="hook_rearm",
        wake_driver="opencode",
        degradation="the managed plugin injects context at a turn boundary only; use a nextTurn pointer",
    ),
    "agy": RuntimeManifest(
        name="agy",
        tool_surface="mcp",
        mcp=True,
        hooks_file=Path(".agents") / "hooks.json",
        session_src="env",
        tier_support=frozenset({"aside", "nextTurn"}),
        wake="hook_rearm",
        wake_driver="agy",
        degradation="no native mid-turn steer; use the Stop handler with a tagged nextTurn pointer",
    ),
    "pi": RuntimeManifest(
        name="pi",
        tool_surface="mcp",
        mcp=True,
        hooks_file=None,
        session_src="env",
        tier_support=frozenset({"steer", "nextTurn"}),
        wake="native_turn",
        wake_driver="pi",
        degradation=(
            "the extension bridge needs a live pi session; RPC attaches to its own "
            "session, otherwise use a nextTurn pointer"
        ),
    ),
    "file": RuntimeManifest(
        name="file",
        tool_surface="file",
        mcp=False,
        hooks_file=Path(".mansio") / "hooks.json",
        session_src="local_config",
        tier_support=frozenset({"nextTurn"}),
        wake="next_turn_only",
        degradation=(
            "no MCP or shell tool: append to .mansio/outbox.jsonl and read "
            ".mansio/inbox.jsonl on the next turn"
        ),
    ),
}
# "claude" is the short name used in the agent matrix; the runtime id stays
# "claude-code" so existing install targets and configs do not change.
MANIFESTS["claude"] = MANIFESTS["claude-code"]


def manifest_for(name: str) -> RuntimeManifest:
    """Return the frozen manifest for a runtime id or its short alias.

    Raises:
        ConfigError: If *name* has no manifest.
    """
    try:
        return MANIFESTS[name]
    except KeyError:
        raise ConfigError(f"no runtime manifest for {name!r}") from None


runtime_manifest = manifest_for


@dataclass(frozen=True)
class WriteResult:
    """Outcome of one config write."""

    path: Path
    changed: bool
    diff: str
    backup: Path | None = None


@dataclass(frozen=True)
class WakeHookConfig:
    """Settings for the managed Claude Code ``Stop`` wake hook.

    ``watch_timeout`` is passed to ``mansio-agent watch``; ``host_timeout``
    is the host-enforced hook timeout and must be larger so the watcher can
    exit cleanly.  ``arm_at_head`` makes the first watcher for a session skip
    the pre-existing backlog instead of replaying it into the model.
    """

    poll_format: str = "claude"
    channels: str | None = None
    watch_timeout: float = WAKE_TIMEOUT_SECONDS
    host_timeout: float = WAKE_HOST_TIMEOUT_SECONDS
    arm_at_head: bool = True

    def __post_init__(self) -> None:
        if self.host_timeout <= self.watch_timeout:
            raise ConfigError("wake hook timeout must be larger than the watcher timeout")
        if self.watch_timeout <= 0:
            raise ConfigError("wake watcher timeout must be positive")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace token values in *text*."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return _TOKEN_RE.sub(r'\1"<redacted>"', text)


def diff_text(path: Path, old: str, new: str, secrets: Iterable[str] = ()) -> str:
    """Return a unified diff of *old* to *new* with tokens redacted."""
    return "".join(
        difflib.unified_diff(
            redact(old, secrets).splitlines(keepends=True),
            redact(new, secrets).splitlines(keepends=True),
            fromfile=str(path),
            tofile=str(path),
        )
    )


def _target_mode(path: Path, has_secret: bool) -> int:
    if has_secret:
        return 0o600
    if path.exists():
        return stat.S_IMODE(path.stat().st_mode)
    return 0o644


def write_if_changed(
    path: Path,
    new: str,
    *,
    dry_run: bool = False,
    secrets: Iterable[str] = (),
) -> WriteResult:
    """Write *new* atomically when it differs from the current file.

    A ``.bak`` copy is made only when the file already existed and changed.
    An existing ``.bak`` is left untouched, so it always holds the file as it
    was before the first write by this tool.  In dry-run mode nothing is
    written and the diff is returned.
    """
    secrets = tuple(secret for secret in secrets if secret)
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old == new:
        return WriteResult(path=path, changed=False, diff="")

    diff = diff_text(path, old or "", new, secrets)
    if dry_run:
        return WriteResult(path=path, changed=True, diff=diff)

    path.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    if old is not None:
        backup = path.with_name(path.name + ".bak")
        if not backup.exists():
            shutil.copy2(path, backup)

    mode = _target_mode(path, bool(secrets))
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(new)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise

    return WriteResult(path=path, changed=True, diff=diff, backup=backup)


def remove_file(path: Path, *, dry_run: bool = False) -> WriteResult:
    """Remove one managed file, or describe the removal in dry-run mode."""
    if not path.exists():
        return WriteResult(path=path, changed=False, diff="")
    diff = f"--- {path}\n+++ /dev/null\n"
    if not dry_run:
        path.unlink()
    return WriteResult(path=path, changed=True, diff=diff)


def load_json(path: Path) -> dict:
    """Load a JSON object, treating a missing or empty file as ``{}``."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return data


def dump_json(data: dict) -> str:
    """Render *data* as the config file text."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def hook_command(poll_format: str, channels: str | None = None) -> str:
    """Return the managed hook command for *poll_format*.

    *channels* pins the subscription in the hook command itself; without it the
    hook polls every visible non-``_system:`` stream.
    """
    command = f"{MANAGED_COMMAND_PREFIX} --format {poll_format}"
    if channels:
        command += f" --channels {channels}"
    return command


def is_mansio_poll_hook(hook: object) -> bool:
    """Whether *hook* is a command hook installed by ``mansio-agent``."""
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    return isinstance(command, str) and command.strip().startswith(MANAGED_COMMAND_PREFIX)


def is_mansio_wake_hook(hook: object) -> bool:
    """Whether *hook* is a Claude Code ``mansio-agent watch`` command hook."""
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    if isinstance(command, str) and command.strip().startswith(WAKE_COMMAND_PREFIX):
        return True
    args = hook.get("args")
    return (
        isinstance(command, str)
        and command.strip() == WAKE_COMMAND
        and isinstance(args, list)
        and bool(args)
        and args[0] == "watch"
    )


def is_mansio_codex_stop_hook(hook: object) -> bool:
    """Whether *hook* is the installer-managed Codex Stop hook."""
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    if not isinstance(command, str):
        return False
    stripped = command.strip()
    return stripped == CODEX_STOP_HOOK_COMMAND or stripped.startswith(CODEX_STOP_HOOK_COMMAND + " ")


def is_mansio_agy_stop_hook(hook: object) -> bool:
    """Whether *hook* is the installer-managed agy Stop handler."""
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    if not isinstance(command, str):
        return False
    stripped = command.strip()
    return stripped == AGY_STOP_HOOK_COMMAND or stripped.startswith(AGY_STOP_HOOK_COMMAND + " ")


def is_mansio_any_wake_hook(hook: object) -> bool:
    """Whether *hook* is any installer-managed Stop wake hook."""
    return (
        is_mansio_wake_hook(hook)
        or is_mansio_codex_stop_hook(hook)
        or is_mansio_agy_stop_hook(hook)
    )


def _format_seconds(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def wake_hook_args(wake: WakeHookConfig) -> list[str]:
    """Return the ``mansio-agent watch`` argv for a managed Stop hook."""
    args = ["watch", "--format", wake.poll_format]
    channels = wake.channels.strip() if isinstance(wake.channels, str) else ""
    if channels:
        args.extend(["--channels", channels])
    args.extend(["--timeout", _format_seconds(wake.watch_timeout)])
    if wake.arm_at_head:
        args.append("--arm-at-head")
    return args


def wake_hook_entry(wake: WakeHookConfig) -> dict:
    """Build the managed Claude Code ``Stop`` hook entry."""
    timeout: int | float = wake.host_timeout
    if float(wake.host_timeout).is_integer():
        timeout = int(wake.host_timeout)
    return {
        "type": "command",
        "command": WAKE_COMMAND,
        "args": wake_hook_args(wake),
        "asyncRewake": True,
        "timeout": timeout,
    }


def codex_stop_hook_entry(channels: str | None = None) -> dict:
    """Build the managed Codex ``Stop`` hook entry.

    Codex uses ``async`` rather than Claude Code's ``asyncRewake``.  The
    handler command is deliberately fixed: it reads the Stop payload from
    stdin and resolves ``session_id`` itself, so no token or message content
    enters the hook command.
    """
    timeout: int | float = CODEX_STOP_HOST_TIMEOUT_SECONDS
    if float(timeout).is_integer():
        timeout = int(timeout)
    command = CODEX_STOP_HOOK_COMMAND
    if channels:
        command += f" --channels {channels}"
    return {
        "type": "command",
        "command": command,
        "timeout": timeout,
        "async": True,
    }


def _collapse_managed_hooks(
    groups: list,
    entry: dict,
    *,
    is_managed: Callable[[object], bool],
) -> bool:
    """Replace the first managed hook in *groups* and drop duplicate ones."""
    placed = False
    empty_groups: list[int] = []
    for group_index, group in enumerate(groups):
        if not isinstance(group, dict):
            continue
        group_hooks = group.get("hooks")
        if not isinstance(group_hooks, list):
            continue
        kept: list[object] = []
        for hook in group_hooks:
            if is_managed(hook):
                if placed:
                    continue
                merged = dict(hook)
                merged.update(entry)
                kept.append(merged)
                placed = True
            else:
                kept.append(hook)
        if kept:
            group["hooks"] = kept
        else:
            empty_groups.append(group_index)

    for group_index in reversed(empty_groups):
        del groups[group_index]
    return placed


def _merge_managed_hook(
    root: dict,
    event: str,
    entry: dict,
    *,
    is_managed: Callable[[object], bool],
    matcher: str | None,
) -> None:
    """Insert or replace one managed hook, collapsing duplicates."""
    hooks = root.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ConfigError("'hooks' must be an object")
    groups = hooks.setdefault(event, [])
    if not isinstance(groups, list):
        raise ConfigError(f"'hooks.{event}' must be an array")

    if _collapse_managed_hooks(groups, entry, is_managed=is_managed):
        return

    if matcher is not None:
        for group in groups:
            if isinstance(group, dict) and group.get("matcher") == matcher:
                group_hooks = group.setdefault("hooks", [])
                if not isinstance(group_hooks, list):
                    raise ConfigError(f"'hooks.{event}[].hooks' must be an array")
                group_hooks.append(entry)
                return

    group: dict = {"hooks": [entry]}
    if matcher is not None:
        group["matcher"] = matcher
    groups.append(group)


def _remove_managed_hooks(root: dict, event: str, *, is_managed: Callable[[object], bool]) -> None:
    """Remove managed hooks from one event, preserving unrelated entries."""
    hooks = root.get("hooks")
    if not isinstance(hooks, dict):
        return
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return

    kept_groups: list[object] = []
    for group in groups:
        if not isinstance(group, dict):
            kept_groups.append(group)
            continue
        group_hooks = group.get("hooks")
        if not isinstance(group_hooks, list):
            kept_groups.append(group)
            continue
        filtered = [hook for hook in group_hooks if not is_managed(hook)]
        if filtered:
            group["hooks"] = filtered
            kept_groups.append(group)

    if kept_groups:
        hooks[event] = kept_groups
    else:
        hooks.pop(event, None)
    if not hooks:
        root.pop("hooks", None)


def merge_session_start_hook(root: dict, command: str) -> None:
    """Insert or replace the managed SessionStart hook in *root*.

    The managed hook is collapsed to exactly one entry across all
    ``SessionStart`` groups.
    """
    entry = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_SECONDS}
    _merge_managed_hook(
        root,
        "SessionStart",
        entry,
        is_managed=is_mansio_poll_hook,
        matcher=HOOK_MATCHER,
    )


def remove_session_start_hooks(root: dict) -> None:
    """Remove only the hooks whose command is ``mansio-agent poll``."""
    _remove_managed_hooks(root, "SessionStart", is_managed=is_mansio_poll_hook)


def merge_stop_wake_hook(root: dict, wake: WakeHookConfig) -> None:
    """Insert or replace the managed Claude Code ``Stop`` wake hook."""
    _merge_managed_hook(
        root,
        "Stop",
        wake_hook_entry(wake),
        is_managed=is_mansio_wake_hook,
        matcher=None,
    )


def remove_stop_wake_hooks(root: dict) -> None:
    """Remove only the hooks whose command is ``mansio-agent watch``."""
    _remove_managed_hooks(root, "Stop", is_managed=is_mansio_wake_hook)


def merge_codex_stop_hook(root: dict, channels: str | None = None) -> None:
    """Insert or replace the managed Codex ``Stop`` hook."""
    _merge_managed_hook(
        root,
        "Stop",
        codex_stop_hook_entry(channels),
        is_managed=is_mansio_codex_stop_hook,
        matcher=None,
    )


def remove_codex_stop_hooks(root: dict) -> None:
    """Remove only the managed Codex ``Stop`` hook."""
    _remove_managed_hooks(root, "Stop", is_managed=is_mansio_codex_stop_hook)


def _same_path(left: str, right: Path) -> bool:
    """Compare two paths without requiring either one to exist."""
    try:
        return Path(left).expanduser().resolve() == right.expanduser().resolve()
    except OSError:
        return Path(left).expanduser() == right.expanduser()


def _is_opencode_plugin(entry: object, plugin_path: Path) -> bool:
    """Whether one ``plugin`` entry points at *plugin_path*."""
    if isinstance(entry, str):
        return _same_path(entry, plugin_path)
    if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
        return _same_path(entry[0], plugin_path)
    return False


def is_managed_opencode_plugin(entry: object, plugin_path: Path) -> bool:
    """Return whether one opencode plugin entry is the managed wake plugin."""
    return _is_opencode_plugin(entry, plugin_path)


def opencode_plugin_entry(
    plugin_path: Path, options: dict[str, object] | None = None
) -> list[object]:
    """Build the managed opencode plugin tuple."""
    return [str(plugin_path), dict(options or {})]


def _merge_opencode_plugin(
    root: dict, plugin_path: Path, options: dict[str, object] | None
) -> None:
    """Insert or replace the managed plugin entry, preserving foreign entries."""
    plugins = root.setdefault("plugin", [])
    if not isinstance(plugins, list):
        raise ConfigError("'plugin' must be an array")
    entry = opencode_plugin_entry(plugin_path, options)
    kept: list[object] = []
    placed = False
    for current in plugins:
        if _is_opencode_plugin(current, plugin_path):
            if not placed:
                kept.append(entry)
                placed = True
            continue
        kept.append(current)
    if not placed:
        kept.append(entry)
    root["plugin"] = kept


def _remove_opencode_plugin(root: dict, plugin_path: Path | None) -> None:
    """Remove only the managed opencode plugin entry."""
    if plugin_path is None:
        return
    plugins = root.get("plugin")
    if not isinstance(plugins, list):
        return
    kept = [entry for entry in plugins if not _is_opencode_plugin(entry, plugin_path)]
    if kept:
        root["plugin"] = kept
    else:
        root.pop("plugin", None)


def merge_opencode_settings(
    root: dict,
    *,
    url: str,
    user_id: str,
    token: str | None,
    plugin_path: Path | None,
    plugin_options: dict[str, object] | None = None,
    install_plugin: bool = True,
    register_mcp: bool = True,
) -> None:
    """Insert or update the MCP entry and managed idle-wake plugin.

    ``register_mcp=False`` keeps the MCP server entry untouched, so an
    install with ``--no-mcp`` still registers the wake plugin without
    registering the MCP server.
    """
    if register_mcp:
        servers = root.setdefault("mcp", {})
        if not isinstance(servers, dict):
            raise ConfigError("'mcp' must be an object")
        entry = servers.get(MCP_NAME)
        if not isinstance(entry, dict):
            entry = {}
        environment = entry.get("environment")
        if not isinstance(environment, dict):
            environment = {}

        entry["type"] = "local"
        entry["command"] = ["mansio-mcp"]
        environment["MANSIO_URL"] = url
        environment["MANSIO_USER_ID"] = user_id
        if token is None:
            environment.pop("MANSIO_TOKEN", None)
        else:
            environment["MANSIO_TOKEN"] = token
        entry["environment"] = environment
        servers[MCP_NAME] = entry

    if plugin_path is None:
        _remove_opencode_plugin(root, None)
    elif install_plugin:
        _merge_opencode_plugin(root, plugin_path, plugin_options)
    else:
        _remove_opencode_plugin(root, plugin_path)


def remove_opencode_settings(root: dict, *, plugin_path: Path | None = None) -> None:
    """Remove the MANSIO MCP entry and managed wake plugin."""
    servers = root.get("mcp")
    if isinstance(servers, dict):
        servers.pop(MCP_NAME, None)
        if not servers:
            root.pop("mcp", None)
    _remove_opencode_plugin(root, plugin_path)


def merge_agy_mcp(root: dict, *, url: str, user_id: str, token: str | None) -> None:
    """Insert or update the global agy MCP entry."""
    servers = root.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ConfigError("'mcpServers' must be an object")
    entry = servers.get(MCP_NAME)
    if not isinstance(entry, dict):
        entry = {}
    env = entry.get("env")
    if not isinstance(env, dict):
        env = {}

    entry["command"] = "mansio-mcp"
    entry["args"] = []
    env["MANSIO_URL"] = url
    env["MANSIO_USER_ID"] = user_id
    if token is None:
        env.pop("MANSIO_TOKEN", None)
    else:
        env["MANSIO_TOKEN"] = token
    entry["env"] = env
    servers[MCP_NAME] = entry


def remove_agy_mcp(root: dict) -> None:
    """Remove only the MANSIO agy MCP entry."""
    servers = root.get("mcpServers")
    if isinstance(servers, dict):
        servers.pop(MCP_NAME, None)
        if not servers:
            root.pop("mcpServers", None)


def agy_stop_hook_entry(wake: WakeHookConfig) -> dict:
    """Build the managed agy ``Stop`` handler entry."""
    argv = [
        "mansio-agent",
        "agy-stop-hook",
        "--timeout",
        _format_seconds(wake.watch_timeout),
    ]
    channels = wake.channels.strip() if isinstance(wake.channels, str) else ""
    if channels:
        argv.extend(["--channels", channels])
    if wake.arm_at_head:
        argv.append("--arm-at-head")
    timeout: int | float = wake.host_timeout
    if float(wake.host_timeout).is_integer():
        timeout = int(wake.host_timeout)
    return {"type": "command", "command": shlex.join(argv), "timeout": timeout}


def merge_agy_stop_hook(root: dict, wake: WakeHookConfig) -> None:
    """Insert or replace the managed agy ``Stop`` handler.

    A managed handler found under an older hook name is removed so the
    installer converges on exactly one handler while preserving foreign
    handlers and unrelated events.
    """
    remove_agy_stop_hooks(root)
    hook = root.setdefault(AGY_HOOK_NAME, {})
    if not isinstance(hook, dict):
        raise ConfigError(f"hook {AGY_HOOK_NAME!r} must be an object")
    handlers = hook.setdefault("Stop", [])
    if not isinstance(handlers, list):
        raise ConfigError(f"hook {AGY_HOOK_NAME!r}.Stop must be an array")
    handlers.append(agy_stop_hook_entry(wake))


def remove_agy_stop_hooks(root: dict) -> None:
    """Remove only installer-managed agy ``Stop`` handlers."""
    for name, hook in list(root.items()):
        if not isinstance(hook, dict):
            continue
        handlers = hook.get("Stop")
        if not isinstance(handlers, list):
            continue
        kept = [handler for handler in handlers if not is_mansio_agy_stop_hook(handler)]
        if kept:
            hook["Stop"] = kept
        else:
            hook.pop("Stop", None)
            if not hook:
                root.pop(name, None)


def merge_claude_mcp(
    root: dict,
    *,
    url: str,
    user_id: str,
    token: str | None,
) -> None:
    """Insert or update the MANSIO MCP server entry in Claude's MCP config.

    Claude Code reads MCP servers from the project ``.mcp.json`` or from the
    top-level ``mcpServers`` key of ``~/.claude.json``; it does not read the
    ``mcpServers`` key of ``settings.json``.  The entry matches the shape that
    ``claude mcp add`` writes.
    """
    servers = root.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ConfigError("'mcpServers' must be an object")
    entry = servers.get(MCP_NAME)
    if not isinstance(entry, dict):
        entry = {}
    env = entry.get("env")
    if not isinstance(env, dict):
        env = {}

    entry["type"] = "stdio"
    entry["command"] = "mansio-mcp"
    entry["args"] = []
    env["MANSIO_URL"] = url
    env["MANSIO_USER_ID"] = user_id
    if token is None:
        env.pop("MANSIO_TOKEN", None)
    else:
        env["MANSIO_TOKEN"] = token
    entry["env"] = env
    servers[MCP_NAME] = entry


def remove_claude_mcp(root: dict) -> None:
    """Remove only the MANSIO MCP server entry from a Claude MCP config."""
    servers = root.get("mcpServers")
    if isinstance(servers, dict):
        servers.pop(MCP_NAME, None)
        if not servers:
            root.pop("mcpServers", None)


def merge_claude_hooks(
    root: dict,
    *,
    wake: WakeHookConfig | None = None,
    channels: str | None = None,
) -> None:
    """Insert or update the managed SessionStart and wake hooks.

    ``wake`` controls the managed ``Stop`` hook.  ``None`` removes any
    previously installed managed wake hook, so install is idempotent for
    both the default and ``--no-wake`` paths.
    """
    merge_session_start_hook(root, hook_command("claude", channels))
    if wake is None:
        remove_stop_wake_hooks(root)
    else:
        merge_stop_wake_hook(root, wake)


def remove_claude_hooks(root: dict) -> None:
    """Remove only the managed Claude Code SessionStart and Stop hooks."""
    remove_session_start_hooks(root)
    remove_stop_wake_hooks(root)


def merge_mcp_server_json(
    root: dict,
    *,
    url: str,
    user_id: str,
    token: str | None,
) -> None:
    """Insert or update MANSIO in a runtime's ``mcpServers`` JSON map.

    Used by runtimes whose MCP config is a ``{"mcpServers": ...}`` document
    separate from any hook file, such as pi's ``.pi/mcp.json``.
    """
    servers = root.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ConfigError("'mcpServers' must be an object")
    entry = servers.get(MCP_NAME)
    if not isinstance(entry, dict):
        entry = {}
    env = entry.get("env")
    if not isinstance(env, dict):
        env = {}

    entry["command"] = "mansio-mcp"
    env["MANSIO_URL"] = url
    env["MANSIO_USER_ID"] = user_id
    if token is None:
        env.pop("MANSIO_TOKEN", None)
    else:
        env["MANSIO_TOKEN"] = token
    entry["env"] = env
    servers[MCP_NAME] = entry


def remove_mcp_server_json(root: dict) -> None:
    """Remove only the MANSIO entry from an ``mcpServers`` JSON map."""
    servers = root.get("mcpServers")
    if isinstance(servers, dict):
        servers.pop(MCP_NAME, None)
        if not servers:
            root.pop("mcpServers", None)


def project_slug(directory: Path) -> str:
    """Return a user-id-safe slug for *directory*."""
    base = directory.resolve().name.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    if not slug:
        slug = "project"
    return slug[:40].strip("-") or "project"


def is_valid_user_id(user_id: str) -> bool:
    """Whether *user_id* matches the server's identity pattern."""
    return bool(USER_ID_RE.fullmatch(user_id))


def generate_user_id(runtime: str, slug: str, used: set[str]) -> str:
    """Return the first unused ``<runtime>-<slug>-<n>`` identity."""
    for number in range(1, 1000):
        suffix = f"-{number}"
        max_slug = 64 - len(runtime) - len(suffix) - 1
        trimmed = slug[:max_slug].strip("-") or "project"
        candidate = f"{runtime}-{trimmed}{suffix}"
        if is_valid_user_id(candidate) and candidate not in used:
            return candidate
    raise ConfigError("could not allocate a unique user id")
