"""CLI that installs MANSIO into agent runtimes."""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from mansio_core.types import split_namespace_stream

from mansio_client import MansioClient, __version__
from mansio_client.env import env_or
from mansio_client.transport import HttpTransport, MansioAPIError

from . import (
    agy_stop,
    codex_stop,
    config,
    doctor,
    file_surface,
    poll,
    runtimes,
    tmux_bridge,
    wake,
    wake_drivers,
    wake_probe,
    wake_probe_profiles,
    watch,
)


def _is_stream_address(channel: str) -> bool:
    """Return True for a full ``kind:name/stream`` address, e.g. ``project:mansio/notes``."""
    if any(char.isspace() for char in channel):
        return False
    parsed = split_namespace_stream(channel)
    if parsed is None:
        return False
    namespace, stream = parsed
    kind, sep, name = namespace.partition(":")
    return (
        sep == ":"
        and kind in {"project", "tenant", "self"}
        and bool(name)
        and bool(stream)
        and "/" not in namespace
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mansio-agent",
        description="Install and diagnose MANSIO in agent CLIs",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="Install the MANSIO MCP server and hook")
    install.add_argument("runtime", nargs="?", choices=sorted(runtimes.RUNTIMES))
    install.add_argument(
        "--runtime",
        dest="runtime_option",
        choices=sorted(runtimes.RUNTIMES),
        help="Runtime to install (alternative to the positional runtime)",
    )
    install.add_argument("--scope", choices=["project", "user", "both"], default="project")
    install.add_argument("--url", default=None, help="Server URL (or MANSIO_URL)")
    install.add_argument(
        "--id",
        dest="user_id",
        default=None,
        help=(
            "User id. Precedence: --id, then MANSIO_USER_ID, then the installed value, "
            "then a generated id"
        ),
    )
    install.add_argument(
        "--channel",
        default=None,
        help=("Stream for --create-channel, e.g. project:mansio/notes (required with that flag)"),
    )
    install.add_argument("--token", default=None, help="API token; written only with --write-token")
    install.add_argument(
        "--token-env", action="store_true", help="Read the token from MANSIO_TOKEN"
    )
    install.add_argument("--write-token", action="store_true", help="Write --token into the config")
    install.add_argument(
        "--create-channel",
        action="store_true",
        help="Create the full --channel stream address through the API",
    )
    install.add_argument(
        "--channels",
        default=None,
        help="Comma-separated stream addresses pinned in the poll and wake hooks (default: all visible)",
    )
    install.add_argument(
        "--project-channels",
        default=None,
        help="Stream addresses for the project hook; overrides --channels for project scope",
    )
    install.add_argument(
        "--user-channels",
        default=None,
        help="Stream addresses for the user hook; overrides --channels for user scope",
    )
    install.add_argument(
        "--no-wake",
        action="store_true",
        help="Do not install the runtime's managed wake path (Claude, Codex, opencode or agy)",
    )
    install.add_argument(
        "--no-mcp",
        action="store_true",
        help=(
            "Skip MCP registration; write the hook, local config and CLI skill instead "
            "(the runtime manifest may already require this)"
        ),
    )
    install.add_argument(
        "--experimental-stop-hook",
        action="store_true",
        help=(
            "Codex only: retained alias. The async Stop -> codex queue hook is "
            "installed by default now that it is verified on codex-cli 0.162.1"
        ),
    )
    install.add_argument(
        "--wake-channels",
        default=None,
        help="Comma-separated stream addresses for the wake watcher (default: all non-system)",
    )
    install.add_argument(
        "--wake-timeout",
        type=float,
        default=None,
        help=(
            "Watcher lifetime in seconds "
            f"(default: Claude {config.WAKE_TIMEOUT_SECONDS:g}, "
            f"opencode {config.OPENCODE_WAKE_TIMEOUT_SECONDS:g}, "
            f"agy {config.AGY_STOP_WAKE_TIMEOUT_SECONDS:g})"
        ),
    )
    install.add_argument(
        "--wake-host-timeout",
        type=float,
        default=None,
        help="Host hook timeout; must exceed --wake-timeout (default: watcher + 10)",
    )
    install.add_argument("--dry-run", action="store_true", help="Print the diff; write nothing")

    poll_parser = sub.add_parser("poll", help="Poll for unread messages (hook command)")
    poll_parser.add_argument(
        "--channels", default=None, help="Comma-separated stream addresses (or MANSIO_CHANNELS)"
    )
    poll_parser.add_argument("--format", choices=["claude", "codex", "plain"], default="plain")
    poll_parser.add_argument(
        "--runtime",
        choices=sorted(runtimes.RUNTIMES),
        default=None,
        help="Read the connection from this runtime's installed config",
    )
    poll_parser.add_argument("--token", default=None, help="API token (or MANSIO_TOKEN)")

    watch_parser = sub.add_parser(
        "watch",
        help="Wait for messages and exit 2 to wake an asyncRewake hook",
    )
    watch_parser.add_argument(
        "--channels", default=None, help="Comma-separated stream addresses (or MANSIO_CHANNELS)"
    )
    watch_parser.add_argument("--format", choices=["claude", "codex", "plain"], default="plain")
    watch_parser.add_argument(
        "--runtime",
        choices=sorted(runtimes.RUNTIMES),
        default=None,
        help="Read the connection from this runtime's installed config",
    )
    watch_parser.add_argument(
        "--timeout",
        type=float,
        default=watch.DEFAULT_TIMEOUT_SECONDS,
        help=f"Seconds to watch, or 0 until canceled (default: {watch.DEFAULT_TIMEOUT_SECONDS:g})",
    )
    watch_parser.add_argument(
        "--interval",
        type=float,
        default=watch.DEFAULT_INTERVAL_SECONDS,
        help=f"Seconds between polls (default: {watch.DEFAULT_INTERVAL_SECONDS:g})",
    )
    watch_parser.add_argument(
        "--session-id", default=None, help="Explicit caller session id (or hook/env)"
    )
    watch_parser.add_argument(
        "--arm-at-head",
        action="store_true",
        help="On first arm per session, skip the existing backlog without emitting it",
    )
    watch_parser.add_argument("--token", default=None, help="API token (or MANSIO_TOKEN)")

    wake_parser = sub.add_parser(
        "wake",
        help="Inject full text into an idle runtime session, with nextTurn fallback",
    )
    wake_parser.add_argument(
        "--runtime", required=True, choices=sorted(config.MANIFESTS), help="Runtime to wake"
    )
    wake_parser.add_argument("--message", default=None, help="Full message body to inject")
    wake_parser.add_argument("--message-file", default=None, help="Read the body from a file")
    wake_parser.add_argument(
        "--session-id", default=None, help="Runtime session id (or MANSIO_SESSION_ID)"
    )
    wake_parser.add_argument(
        "--tier",
        choices=sorted(config.TIER_VALUES),
        default=None,
        help="Injection tier; defaults to the runtime's strongest supported tier",
    )
    wake_parser.add_argument("--format", choices=["json", "text"], default="text")

    probe_parser = sub.add_parser(
        "wake-probe",
        help="Opt-in idle-wake acceptance probe with evidence output (no live call by default)",
    )
    probe_parser.add_argument(
        "--runtime", required=True, help="Runtime to probe (see the acceptance matrix)"
    )
    probe_parser.add_argument("--session-id", default=None, help="Existing runtime session id")
    probe_parser.add_argument("--message", default=None, help="Probe body; generated when omitted")
    probe_parser.add_argument(
        "--live",
        action="store_true",
        help="Call the real driver; without this flag the probe is a dry run",
    )
    probe_parser.add_argument(
        "--timeout", type=float, default=60.0, help="Acknowledgement wait in seconds"
    )
    probe_parser.add_argument(
        "--evidence-dir", default=None, help="Override the evidence directory"
    )
    probe_parser.add_argument("--format", choices=["json", "text"], default="text")

    codex_stop_parser = sub.add_parser(
        "codex-stop-hook",
        help="Internal: handle a Codex Stop hook from stdin",
    )
    codex_stop_parser.add_argument(
        "--channels", default=None, help="Comma-separated stream addresses (or MANSIO_CHANNELS)"
    )
    codex_stop_parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Watcher lifetime (default: MANSIO_WAKE_TIMEOUT or 590)",
    )

    agy_stop_parser = sub.add_parser(
        "agy-stop-hook",
        help="Internal: handle an agy Stop hook from stdin",
    )
    agy_stop_parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Watcher lifetime (default: MANSIO_WAKE_TIMEOUT or 20)",
    )
    agy_stop_parser.add_argument(
        "--channels", default=None, help="Comma-separated stream addresses (or MANSIO_CHANNELS)"
    )
    agy_stop_parser.add_argument(
        "--arm-at-head",
        action="store_true",
        help="On first arm per conversation, skip the existing backlog",
    )

    bridge_parser = sub.add_parser(
        "tmux-bridge",
        help="Experimental: wake an idle agent in a tmux pane (no hooks, non-consuming)",
    )
    bridge_parser.add_argument("--map", required=True, help="Path to the tmux map file (JSON)")
    bridge_parser.add_argument(
        "--name", default=None, help="Map entry to serve (required if the map has several)"
    )
    bridge_parser.add_argument(
        "--interval",
        type=float,
        default=tmux_bridge.DEFAULT_INTERVAL_SECONDS,
        help=f"Seconds between polls (default: {tmux_bridge.DEFAULT_INTERVAL_SECONDS:g})",
    )
    bridge_parser.add_argument(
        "--min-wake-interval",
        type=float,
        default=tmux_bridge.DEFAULT_MIN_WAKE_INTERVAL_SECONDS,
        help="Minimum seconds between wakes of one pane "
        f"(default: {tmux_bridge.DEFAULT_MIN_WAKE_INTERVAL_SECONDS:g})",
    )
    bridge_parser.add_argument(
        "--timeout", type=float, default=0.0, help="Seconds to run, or 0 until canceled (default)"
    )
    bridge_parser.add_argument("--once", action="store_true", help="Run one poll cycle and exit")
    bridge_parser.add_argument("--token", default=None, help="API token (or MANSIO_TOKEN)")

    file_parser = sub.add_parser(
        "file-bridge",
        help="Sync workspace .mansio/inbox.jsonl and outbox.jsonl with the bus",
    )
    file_parser.add_argument(
        "--workspace", default=".", help="Workspace root that contains .mansio (default: .)"
    )
    file_parser.add_argument(
        "--channels", default=None, help="Comma-separated channels to poll (default: all visible)"
    )
    file_parser.add_argument(
        "--runtime",
        choices=sorted(runtimes.RUNTIMES),
        default=None,
        help="Read the connection from this runtime's installed config",
    )
    file_parser.add_argument("--url", default=None, help="Server URL (or MANSIO_URL)")
    file_parser.add_argument(
        "--id", dest="user_id", default=None, help="User id (or MANSIO_USER_ID)"
    )
    file_parser.add_argument(
        "--session-id", default=None, help="Explicit session id for the bridge client"
    )
    file_parser.add_argument("--token", default=None, help="API token (or MANSIO_TOKEN)")
    file_parser.add_argument(
        "--interval", type=float, default=1.0, help="Seconds between cycles (default: 1)"
    )
    file_parser.add_argument(
        "--timeout", type=float, default=0.0, help="Seconds to run, or 0 until canceled"
    )
    file_parser.add_argument("--once", action="store_true", help="Run one cycle and exit")

    doctor_parser = sub.add_parser("doctor", help="Check the installation and connection")
    doctor_parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Runtime whose installed poll/wake hooks to check, or 'tmux' for the bridge",
    )
    doctor_parser.add_argument("--map", default=None, help="tmux map file (doctor tmux)")
    doctor_parser.add_argument("--name", default=None, help="tmux map entry (doctor tmux)")
    doctor_parser.add_argument("--url", default=None, help="Server URL (or MANSIO_URL)")
    doctor_parser.add_argument(
        "--id", dest="user_id", default=None, help="User id (or MANSIO_USER_ID)"
    )
    doctor_parser.add_argument("--token", default=None, help="API token (or MANSIO_TOKEN)")
    doctor_parser.add_argument(
        "--json", action="store_true", help="Print one JSON object instead of text lines"
    )

    uninstall = sub.add_parser("uninstall", help="Remove the MANSIO MCP server and hook")
    uninstall.add_argument("runtime", choices=sorted(runtimes.RUNTIMES))
    uninstall.add_argument("--scope", choices=["project", "user", "both"], default="project")
    uninstall.add_argument("--dry-run", action="store_true", help="Print the diff; write nothing")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run the ``mansio-agent`` command."""
    args = _build_parser().parse_args(argv)
    handlers = {
        "install": _install,
        "poll": _poll,
        "watch": _watch,
        "wake": _wake,
        "wake-probe": _wake_probe,
        "codex-stop-hook": _codex_stop_hook,
        "agy-stop-hook": _agy_stop_hook,
        "tmux-bridge": _tmux_bridge,
        "file-bridge": _file_bridge,
        "doctor": _doctor,
        "uninstall": _uninstall,
    }
    code = handlers[args.command](args)
    if code:
        sys.exit(code)


_SCOPE_CHANNEL_ATTRS = {"project": "project_channels", "user": "user_channels"}


def _channels_for_scope(args: argparse.Namespace, scope: str) -> str | None:
    """Return the effective channel string for one install scope."""
    attr = _SCOPE_CHANNEL_ATTRS.get(scope)
    if attr is not None and getattr(args, attr, None) is not None:
        return getattr(args, attr)
    return args.channels


def _warn_if_shared_channels(args: argparse.Namespace, scopes: tuple[str, ...]) -> None:
    """Warn when both installed hooks would poll the same traffic."""
    if len(scopes) < 2:
        return
    project = (_channels_for_scope(args, "project") or "").strip()
    user = (_channels_for_scope(args, "user") or "").strip()
    if project == user:
        print(
            "warning: --scope both gives the project and user hooks the same channels; "
            "both hooks will see the same traffic",
            file=sys.stderr,
        )


def _wake_config(
    args: argparse.Namespace,
    spec: runtimes.RuntimeSpec,
    *,
    channels: str | None = None,
) -> config.WakeHookConfig | None:
    """Build the runtime-specific wake config, or warn when unsupported."""
    if args.no_wake or spec.name == "file":
        return None
    if spec.name == "codex":
        # The native wake is the async Stop -> codex queue hook, installed
        # separately; _install enables it unless --no-wake is given.
        return None
    if spec.name == "pi":
        # pi uses its native extension/RPC wake driver and has no hook file.
        return None
    if spec.name not in ("claude-code", "opencode", "agy"):
        print(
            f"warning: no managed idle-wake installer for {spec.name}; "
            "installing SessionStart polling only",
            file=sys.stderr,
        )
        return None
    defaults = {
        "claude-code": (config.WAKE_TIMEOUT_SECONDS, True),
        "opencode": (config.OPENCODE_WAKE_TIMEOUT_SECONDS, False),
        "agy": (config.AGY_STOP_WAKE_TIMEOUT_SECONDS, False),
    }
    default_watch, default_arm = defaults[spec.name]
    effective_channels = channels if channels is not None else args.channels
    watch_timeout = default_watch if args.wake_timeout is None else args.wake_timeout
    host_timeout = args.wake_host_timeout
    if host_timeout is None:
        host_timeout = watch_timeout + 10
    return config.WakeHookConfig(
        poll_format=spec.poll_format,
        channels=args.wake_channels if args.wake_channels is not None else effective_channels,
        watch_timeout=watch_timeout,
        host_timeout=host_timeout,
        arm_at_head=default_arm,
    )


def _install_target(args: argparse.Namespace) -> tuple[runtimes.RuntimeSpec | None, str | None]:
    """Resolve the install runtime and validate install-only flags."""
    if args.runtime and args.runtime_option and args.runtime != args.runtime_option:
        return None, "specify the runtime once, positionally or with --runtime"
    runtime_name = args.runtime_option or args.runtime
    if runtime_name is None:
        return None, "runtime is required; pass it positionally or with --runtime"
    spec = runtimes.get_runtime(runtime_name)
    if args.experimental_stop_hook and spec.name != "codex":
        return None, "--experimental-stop-hook is supported only for codex"
    if args.experimental_stop_hook and args.no_wake:
        return None, "--experimental-stop-hook cannot be combined with --no-wake"
    return spec, None


def _install_tokens(
    args: argparse.Namespace,
) -> tuple[str | None, str | None, str | None]:
    """Validate install token flags and return API/write tokens plus an error."""
    if args.token and args.token_env:
        return None, None, "use either --token or --token-env, not both"
    if args.write_token and not args.token:
        return None, None, "--write-token requires --token"
    if args.token:
        return args.token, args.token if args.write_token else None, None
    if args.token_env:
        token = env_or("MANSIO_TOKEN")
        if not token:
            return None, None, "--token-env requires MANSIO_TOKEN to be set"
        return token, None, None
    return None, None, None


def _install_scope(
    args: argparse.Namespace,
    spec: runtimes.RuntimeSpec,
    scope: str,
    *,
    url: str,
    user_id: str,
    token_for_write: str | None,
    channels: str | None,
) -> tuple[list[config.WriteResult], str | None]:
    """Install one scope, returning its writes or an error message."""
    try:
        wake = _wake_config(args, spec, channels=channels)
        token = token_for_write if token_for_write is not None else runtimes.read_token(spec, scope)
        results = runtimes.install(
            spec,
            scope,
            url=url,
            user_id=user_id,
            token=token,
            wake=wake,
            codex_stop_hook=spec.name == "codex" and not args.no_wake,
            channels=channels,
            mcp=False if args.no_mcp else None,
            dry_run=args.dry_run,
        )
    except (config.ConfigError, ValueError) as exc:
        return [], str(exc)
    return results, None


def _resolve_install_user_id(
    args: argparse.Namespace, spec: runtimes.RuntimeSpec, scopes: tuple[str, ...]
) -> str:
    """Resolve one user id shared by every scope in *scopes*."""
    existing = None
    for scope in scopes:
        existing = runtimes.read_user_id(spec, scope)
        if existing:
            break
    requested = (args.user_id or env_or("MANSIO_USER_ID") or "").strip()
    if not requested:
        requested = existing
    if not requested:
        used = runtimes.used_user_ids(spec)
        return config.generate_user_id(spec.name, config.project_slug(Path.cwd()), used)
    if not config.is_valid_user_id(requested):
        raise config.ConfigError(
            f"invalid user id {requested!r}; expected {config.USER_ID_RE.pattern}"
        )
    return requested


def _install(args: argparse.Namespace) -> int:
    """Install the runtime config and hooks for one or both scopes."""
    spec, error = _install_target(args)
    if spec is None:
        return _error(error or "invalid runtime")
    try:
        scopes = runtimes.expand_scopes(args.scope)
    except config.ConfigError as exc:
        return _error(str(exc))
    _warn_if_shared_channels(args, scopes)
    url = args.url or env_or("MANSIO_URL")
    if not url:
        return _error("--url or MANSIO_URL is required")
    token_for_api, token_for_write, error = _install_tokens(args)
    if error:
        return _error(error)

    try:
        # Both scopes share one identity even when their configs differ.
        user_id = _resolve_install_user_id(args, spec, scopes)
    except config.ConfigError as exc:
        return _error(str(exc))

    if args.create_channel and not args.channel:
        return _error(
            "--create-channel requires --channel '<namespace>/<stream>', e.g. project:mansio/notes"
        )
    if args.create_channel and not _is_stream_address(args.channel):
        return _error(
            f"invalid --channel {args.channel!r}; expected <namespace>/<stream>, "
            "e.g. project:mansio/notes"
        )

    results: list[config.WriteResult] = []
    for scope in scopes:
        scope_results, error = _install_scope(
            args,
            spec,
            scope,
            url=url,
            user_id=user_id,
            token_for_write=token_for_write,
            channels=_channels_for_scope(args, scope),
        )
        if error:
            return _error(error)
        results.extend(scope_results)

    _print_results(results, dry_run=args.dry_run)
    print(f"user id: {user_id}")
    print(f"url: {url}")

    if args.create_channel and not args.dry_run:
        code = _create_channel(url, user_id, token_for_api, args.channel)
        if code:
            return code

    if not args.dry_run:
        _print_next_steps(
            spec,
            token_written=token_for_write is not None,
            token_available=token_for_api is not None,
            mcp_enabled=spec.manifest.mcp and not args.no_mcp,
        )
    return 0


def _create_channel(url: str, user_id: str, token: str | None, channel: str) -> int:
    if not _is_stream_address(channel):
        print(
            f"channel '{channel}': expected <namespace>/<stream>, e.g. project:mansio/notes",
            file=sys.stderr,
        )
        return 1
    transport = HttpTransport(url, user_id=user_id, token=token)
    try:
        transport.channel_create(channel, user_id)
    except MansioAPIError as exc:
        if exc.status_code == 403:
            print(
                f"channel '{channel}': permission denied (HTTP 403). "
                "Create it in the admin panel or use an owner token.",
                file=sys.stderr,
            )
            return 1
        if exc.status_code == 409:
            print(f"channel: {channel} already exists")
            return 0
        print(f"channel '{channel}': HTTP {exc.status_code}: {exc}", file=sys.stderr)
        return 1
    except NotImplementedError:
        print(
            f"channel '{channel}': backend does not support channel management",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        print(f"channel '{channel}': {exc}", file=sys.stderr)
        return 1
    finally:
        transport.close()
    print(f"channel: {channel} ready")
    return 0


def _print_results(results: list[config.WriteResult], *, dry_run: bool) -> None:
    for result in results:
        if not result.changed:
            print(f"unchanged: {result.path}")
        elif dry_run:
            print(result.diff, end="" if result.diff.endswith("\n") else "\n")
        else:
            print(f"wrote: {result.path}")
            if result.backup is not None:
                print(f"backup: {result.backup}")


def _print_next_steps(
    spec: runtimes.RuntimeSpec,
    *,
    token_written: bool,
    token_available: bool,
    mcp_enabled: bool = True,
) -> None:
    print("next steps:")
    step = 1
    if token_written:
        target = "config env block" if mcp_enabled else "local config"
        print(f"  {step}. token written to the {target}")
    else:
        suffix = "" if token_available else " (no token was provided)"
        print(f"  {step}. export MANSIO_TOKEN in the environment that launches the agent{suffix}")
    step += 1
    if spec.name == "file" or not mcp_enabled:
        print(f"  {step}. discover tools in .mansio/SKILL.md or with mansio-client --format json")
        step += 1
        print(f"  {step}. bridge files with: mansio-agent file-bridge --once")
        step += 1
    if spec.name == "codex":
        print(f"  {step}. review the hook in Codex with /hooks before it runs")
        step += 1
    elif spec.name == "opencode":
        print(f"  {step}. restart opencode so it loads the managed wake plugin")
        step += 1
    elif spec.name == "agy":
        print(f"  {step}. review the installed agy Stop hook before running the agent")
        step += 1
    elif spec.name == "pi":
        print(
            f"  {step}. start pi and approve the project MCP config when prompted "
            "(pi --approve trusts project resources)"
        )
        step += 1
    print(f"  {step}. run: mansio-agent doctor")


def _poll(args: argparse.Namespace) -> int:
    channels = poll.parse_channels(args.channels)
    return poll.run(poll_format=args.format, channels=channels, token=args.token)


def _watch(args: argparse.Namespace) -> int:
    channels = poll.parse_channels(args.channels)
    return watch.run(
        poll_format=args.format,
        channels=channels,
        token=args.token,
        timeout=args.timeout,
        interval=args.interval,
        session_id=args.session_id,
        arm_at_head=args.arm_at_head,
    )


def _wake(args: argparse.Namespace) -> int:
    """Inject a wake into one runtime, falling back to a nextTurn pointer.

    The driver's enqueue result is never reported as processed. A processed
    receipt requires an explicit host acknowledgement such as ``turn/completed``
    or an echo; those arrive on the host's own path, not in this command.
    """
    if (args.message is None) == (args.message_file is None):
        return _error("pass exactly one of --message or --message-file")
    try:
        text = (
            args.message
            if args.message is not None
            else Path(args.message_file).read_text(encoding="utf-8")
        )
    except OSError as exc:
        return _error(str(exc))
    try:
        manifest = config.manifest_for(args.runtime)
    except config.ConfigError as exc:
        return _error(str(exc))
    driver = wake_drivers.get_driver(args.runtime)
    if driver is None:
        return _error(f"no idle-wake driver registered for {args.runtime}")

    session_id = args.session_id or env_or("MANSIO_SESSION_ID") or None
    tier = args.tier or next(
        (value for value in ("steer", "aside", "nextTurn") if value in manifest.tier_support),
        "nextTurn",
    )
    workspace = Path.cwd()
    available: list[str] = []
    if driver.available(session_id=session_id, workspace=workspace):
        available.append(manifest.wake)
    tmux_driver = wake_drivers.get_driver("tmux")
    if tmux_driver is not None and tmux_driver.available(
        session_id=session_id, workspace=workspace
    ):
        available.append("tmux")
    available.append("next_turn_only")

    decision = wake.route(manifest, available=available)
    selected = tmux_driver if decision.path == "tmux" and tmux_driver is not None else driver
    detail = ""
    if decision.path == "next_turn_only":
        _, outbox = file_surface.paths(workspace)
        file_surface.append(
            outbox,
            file_surface.FileMessage(
                id=uuid.uuid4().hex,
                channel="agents",
                sender="mansio-agent",
                content=text,
                session_id=session_id or "",
                tier=tier,
                metadata={"wake_route": decision.path, "driver": selected.name},
            ),
        )
        status = "enqueued"
        detail = f"nextTurn pointer at {outbox}"
    else:
        outcome = selected.wake(text, session_id=session_id, tier=tier, workspace=workspace)
        status = outcome.status
        detail = outcome.detail

    ok = status in ("enqueued", "processed")
    if args.format == "json":
        print(
            json.dumps(
                {
                    "ok": ok,
                    "status": status,
                    "route": decision.path,
                    "driver": selected.name,
                    "detail": detail,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"{decision.path}: {status}: {detail}")
    return 0 if ok else 4


class EchoFileAckWaiter:
    """Wait for a probe token to appear in a host-specific echo file."""

    def __init__(
        self,
        path: Path,
        token: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._path = path
        self._token = token
        self._sleep = sleep
        self._monotonic = monotonic

    def wait(self, session_id: str | None, timeout: float) -> str | None:
        """Return ``echo`` when the token is found, or ``None`` on timeout."""
        deadline = None if timeout <= 0 else self._monotonic() + timeout
        while True:
            try:
                text = self._path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                text = ""
            if self._token in text:
                return "echo"
            remaining = None if deadline is None else deadline - self._monotonic()
            if remaining is not None and remaining <= 0:
                return None
            self._sleep(0.5 if remaining is None else min(0.5, remaining))


def _wake_probe(args: argparse.Namespace) -> int:
    """Run one opt-in wake probe and persist its evidence row."""
    try:
        profile = wake_probe_profiles.profile_for(args.runtime)
    except config.ConfigError as exc:
        return _error(str(exc))
    session_id = args.session_id or env_or("MANSIO_SESSION_ID")
    if not session_id:
        return _error("--session-id or MANSIO_SESSION_ID is required")

    token = uuid.uuid4().hex[:12]
    text = args.message or f"[mansio wake probe] Reply with exactly {token}"
    echo_path = profile.echo_path_builder(session_id, Path.cwd())
    waiter = EchoFileAckWaiter(echo_path, token)
    evidence_dir = Path(args.evidence_dir) if args.evidence_dir else None
    evidence = wake_probe.run_probe(
        args.runtime,
        session_id=session_id,
        text=text,
        live=args.live,
        driver=wake_drivers.get_driver(args.runtime),
        ack_waiter=waiter,
        timeout=args.timeout,
        evidence_dir=evidence_dir,
    )
    path = wake_probe.append_evidence(
        evidence,
        path=evidence_dir / "evidence.jsonl" if evidence_dir is not None else None,
    )
    if args.format == "json":
        print(json.dumps(asdict(evidence), ensure_ascii=False))
    else:
        print(f"{evidence.outcome}: {evidence.runtime} {evidence.ack_source}: {evidence.detail}")
    print(f"evidence: {path}", file=sys.stderr)
    return 0 if evidence.outcome in ("passed", "skipped") else 4


def _codex_stop_hook(args: argparse.Namespace) -> int:
    return codex_stop.run(timeout=args.timeout, channels=poll.parse_channels(args.channels))


def _agy_stop_hook(args: argparse.Namespace) -> int:
    return agy_stop.run(
        timeout=args.timeout,
        channels=poll.parse_channels(args.channels),
        arm_at_head=args.arm_at_head,
    )


def _tmux_bridge(args: argparse.Namespace) -> int:
    return tmux_bridge.run(
        map_path=Path(args.map),
        name=args.name,
        token=args.token,
        interval=args.interval,
        min_wake_interval=args.min_wake_interval,
        timeout=args.timeout,
        once=args.once,
    )


def _file_bridge(args: argparse.Namespace) -> int:
    """Run the local file bridge for one cycle or until timeout."""
    url, user_id = runtimes.resolve_connection(
        "plain", url=args.url, user_id=args.user_id, runtime=args.runtime
    )
    if not url or not user_id:
        return _error("--url and --id are required (or MANSIO_URL and MANSIO_USER_ID)")
    channels = poll.parse_channels(args.channels)
    token = runtimes.resolve_token("plain", token=args.token, runtime=args.runtime)
    try:
        client = MansioClient(url, user_id, token=token, session_id=args.session_id)
    except (ValueError, MansioAPIError) as exc:
        return _error(str(exc))
    try:
        if channels is None:
            channels = [
                channel
                for channel in client.channel_list(detail=False, include_system=False)
                if isinstance(channel, str)
            ]
        result = file_surface.bridge_loop(
            client,
            Path(args.workspace),
            channels=channels,
            interval=args.interval,
            timeout=args.timeout,
            once=args.once,
        )
    except (ValueError, OSError) as exc:
        return _error(str(exc))
    finally:
        client.close()
    print(f"published: {result.published} received: {result.received}")
    return 0


def _doctor(args: argparse.Namespace) -> int:
    if args.target == "tmux":
        if not args.map:
            return _error("doctor tmux requires --map")
        return tmux_bridge.doctor(
            map_path=Path(args.map),
            name=args.name,
            token=runtimes.resolve_token("plain", token=args.token),
        )
    if args.map or args.name:
        return _error("--map/--name apply only to 'doctor tmux'")
    if args.target is not None and (
        args.target not in runtimes.RUNTIMES and wake.capability(args.target) is None
    ):
        choices = ", ".join(["tmux", *sorted({*runtimes.RUNTIMES, *wake.CAPABILITIES})])
        return _error(f"unknown doctor target {args.target!r}; expected one of: {choices}")
    runtime = args.target if args.target in runtimes.RUNTIMES else None
    url, user_id = runtimes.resolve_connection(
        "plain", url=args.url, user_id=args.user_id, runtime=runtime
    )
    return doctor.run(
        url=url,
        user_id=user_id,
        token=runtimes.resolve_token("plain", token=args.token, runtime=runtime),
        runtime=args.target,
        json_output=args.json,
    )


def _uninstall(args: argparse.Namespace) -> int:
    """Uninstall the runtime config and hooks for one or both scopes."""
    spec = runtimes.get_runtime(args.runtime)
    try:
        scopes = runtimes.expand_scopes(args.scope)
    except config.ConfigError as exc:
        return _error(str(exc))
    results: list[config.WriteResult] = []
    for scope in scopes:
        try:
            results.extend(runtimes.uninstall(spec, scope, dry_run=args.dry_run))
        except ValueError as exc:
            return _error(str(exc))
    if not results:
        print("nothing to remove")
        return 0
    _print_results(results, dry_run=args.dry_run)
    return 0


def _error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1
