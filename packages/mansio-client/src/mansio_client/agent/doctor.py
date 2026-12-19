"""The ``mansio-agent doctor`` command."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from mansio_core.types import split_namespace_stream

from mansio_client.transport import HttpTransport, MansioAPIError

from . import config, runtimes, wake


@dataclass
class Check:
    """One diagnostic line."""

    name: str
    ok: bool
    detail: str
    fix: str | None = None


def _binary_check(name: str) -> Check:
    path = shutil.which(name)
    if path is None:
        return Check(
            name,
            False,
            f"{name} not found on PATH",
            f"install mansio-client so {name} is on PATH",
        )
    return Check(name, True, path)


def _channel_namespace_checks(channels: list[str]) -> list[Check]:
    """Return a passing hint when visible channels include plain names.

    A namespaced stream contains a single ``/``; structural channels start
    with ``dm:``, ``broadcast:`` or ``_system:``. Both are accepted by send
    as-is. Only the remaining plain names are legacy addresses that a
    namespaced server rejects on send.
    """
    plain = [
        name
        for name in channels
        if split_namespace_stream(name) is None
        and "/" not in name
        and not name.startswith(("dm:", "broadcast:", "_system:"))
    ]
    if not plain:
        return []
    return [
        Check(
            "channel namespace",
            True,
            f"{len(plain)} plain channel name(s) visible; send requires <namespace>/<stream>",
            "use 'mansio namespace list' and a full stream address for sends",
        )
    ]


def _heartbeat_checks(transport: HttpTransport, user_id: str | None) -> list[Check]:
    """Heartbeat as *user_id*; a "bound to" 403 means the token is for another id.

    A heartbeat without metadata replaces the stored row's metadata, so the
    current metadata is read first and sent back unchanged.
    """
    if not user_id:
        return [Check("heartbeat", False, "MANSIO_USER_ID is not set", "export MANSIO_USER_ID=...")]
    try:
        current = transport.user_status(user_id)
        transport.heartbeat(user_id, current.metadata if current else None)
    except NotImplementedError:
        return [
            Check(
                "heartbeat",
                False,
                "backend does not support presence",
                "use a presence-capable backend",
            )
        ]
    except MansioAPIError as exc:
        if exc.status_code == 403 and "bound to" in str(exc):
            return [
                Check(
                    "token/id binding",
                    False,
                    f"the token cannot act as {user_id!r} ({exc})",
                    "use the id the token was issued for: "
                    "mansio-agent install <runtime> --id <that id>",
                )
            ]
        return [Check("heartbeat", False, str(exc), "check the token and the account state")]
    except Exception as exc:
        return [Check("heartbeat", False, f"{type(exc).__name__}: {exc}", "check the token")]
    return [
        Check("heartbeat", True, user_id),
        Check("token/id binding", True, f"token acts as {user_id!r}"),
    ]


def _network_checks(url: str, user_id: str | None, token: str | None) -> list[Check]:
    checks: list[Check] = []
    transport: HttpTransport | None = None
    try:
        transport = HttpTransport(url, user_id=user_id or "", token=token)
        try:
            require_auth = transport.require_auth
        except MansioAPIError as exc:
            checks.append(Check("reachable", True, url))
            checks.append(
                Check(
                    "auth",
                    False,
                    f"HTTP {exc.status_code}: {exc}",
                    "check the server's /v1/auth/check endpoint",
                )
            )
            return checks
        except Exception as exc:
            checks.append(
                Check(
                    "reachable",
                    False,
                    f"{type(exc).__name__}: {exc}",
                    "check MANSIO_URL and that the server is running",
                )
            )
            return checks

        checks.append(Check("reachable", True, url))
        checks.append(Check("auth", True, "required" if require_auth else "disabled"))

        if require_auth and not token:
            checks.append(
                Check(
                    "token",
                    False,
                    "server requires authentication but MANSIO_TOKEN is not set",
                    "export MANSIO_TOKEN=...",
                )
            )
        else:
            try:
                channels = transport.channels()
            except MansioAPIError as exc:
                checks.append(
                    Check(
                        "channels",
                        False,
                        f"HTTP {exc.status_code}: {exc}",
                        "check the token and channel permissions",
                    )
                )
            except Exception as exc:
                checks.append(
                    Check(
                        "channels",
                        False,
                        f"{type(exc).__name__}: {exc}",
                        "check connectivity",
                    )
                )
            else:
                checks.append(Check("channels", True, f"{len(channels)} visible"))
                checks.extend(_channel_namespace_checks(channels))

        checks.extend(_heartbeat_checks(transport, user_id))

        try:
            agents = transport.users(1)
        except NotImplementedError:
            checks.append(
                Check(
                    "agent roster (mansio_agents)",
                    False,
                    "backend does not support presence",
                    "use a presence-capable backend",
                )
            )
        except Exception as exc:
            checks.append(
                Check(
                    "agent roster (mansio_agents)",
                    False,
                    f"{type(exc).__name__}: {exc}",
                    "check the token",
                )
            )
        else:
            checks.append(Check("agent roster (mansio_agents)", True, f"{len(agents)} agents"))
    finally:
        if transport is not None:
            transport.close()
    return checks


def _wake_checks(runtime: str, cwd: Path | None) -> list[Check]:
    """Check the declared idle-wake capability and its installed hook."""
    capability = wake.capability(runtime)
    if capability is None:
        return [
            Check(
                f"wake {runtime}",
                False,
                "no declared idle-wake capability",
                "add an evidence-backed host adapter before claiming support",
            )
        ]

    verified = capability.status == "verified"
    fix: str | None = None
    if capability.status == "unsupported":
        fix = "use SessionStart polling or a PTY/tmux supervisor for an idle turn"
    elif capability.status == "experimental":
        fix = "run a real idle-wake conformance test before claiming stable support"
    checks = [
        Check(
            f"wake {runtime}",
            verified,
            capability.summary(),
            fix,
        )
    ]

    spec = runtimes.RUNTIMES.get(runtime)
    if spec is not None:
        if runtime == "codex":
            installed = any(
                runtimes.has_codex_stop_hook(spec, scope, cwd=cwd) for scope in ("project", "user")
            )
            checks.append(
                Check(
                    f"wake {runtime} hook",
                    installed,
                    (
                        "managed Stop hook installed; review it with Codex /hooks before it runs"
                        if installed
                        else "managed Stop hook is not installed"
                    ),
                    (None if installed else "run: mansio-agent install --runtime codex"),
                )
            )
        elif runtime == "opencode":
            installed = any(
                runtimes.has_opencode_wake_plugin(spec, scope, cwd=cwd)
                for scope in ("project", "user")
            )
            if verified and not installed:
                checks.append(
                    Check(
                        "wake opencode plugin",
                        False,
                        "managed wake plugin is not configured",
                        "run: mansio-agent install opencode",
                    )
                )
            elif installed:
                checks.append(Check("wake opencode plugin", True, "managed wake plugin configured"))
        elif runtime == "agy":
            installed = any(
                runtimes.has_agy_stop_hook(spec, scope, cwd=cwd) for scope in ("project", "user")
            )
            if verified and not installed:
                checks.append(
                    Check(
                        "wake agy hook",
                        False,
                        "managed Stop hook is not installed",
                        "run: mansio-agent install agy",
                    )
                )
            elif installed:
                checks.append(Check("wake agy hook", True, "managed Stop hook installed"))
        elif runtime == "pi":
            checks.append(
                Check(
                    "wake pi bridge",
                    True,
                    "extension socket or RPC fallback; no hook file required",
                )
            )
        else:
            installed = any(
                runtimes.has_wake_hook(spec, scope, cwd=cwd) for scope in ("project", "user")
            )
            if verified and not installed:
                checks.append(
                    Check(
                        f"wake {runtime} hook",
                        False,
                        "managed Stop hook is not installed",
                        f"run: mansio-agent install {runtime}",
                    )
                )
            elif installed:
                checks.append(Check(f"wake {runtime} hook", True, "managed Stop hook installed"))
    return checks


def _codex_notes(cwd: Path | None) -> list[str]:
    spec = runtimes.RUNTIMES["codex"]
    for scope in ("project", "user"):
        if runtimes.has_installed_hook(spec, scope, cwd=cwd):
            return [
                "Codex: review the installed hook with /hooks before it runs "
                "(Codex does not run unreviewed command hooks)."
            ]
    return []


def run(
    *,
    url: str | None,
    user_id: str | None,
    token: str | None,
    runtime: str | None = None,
    out=print,
    cwd: Path | None = None,
    json_output: bool = False,
) -> int:
    """Run all checks and report them.

    Text mode prints one line per check.  *json_output* prints one JSON
    object (``ok``, ``checks``, ``notes``) instead, for scripts that would
    otherwise parse prose.

    When *runtime* is given, also report its declared idle-wake capability
    and whether the managed wake hook is installed.  An ``experimental`` or
    ``unsupported`` capability fails the check so it is visible.
    """
    checks: list[Check] = [
        _binary_check("mansio-mcp"),
        _binary_check("mansio-agent"),
    ]
    if runtime is not None:
        checks.extend(_wake_checks(runtime, cwd))
    notes = _codex_notes(cwd)

    agent = checks[1]
    running = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if agent.ok and running is not None and running.exists():
        resolved = Path(agent.detail).resolve()
        if resolved != running:
            notes.append(f"this run is {running}; hooks call {resolved}")

    checks.append(
        Check(
            "url",
            bool(url),
            url or "MANSIO_URL is not set",
            None if url else "export MANSIO_URL=...",
        )
    )
    checks.append(
        Check(
            "user-id",
            bool(user_id),
            user_id or "MANSIO_USER_ID is not set",
            None if user_id else "export MANSIO_USER_ID=...",
        )
    )

    if url:
        checks.extend(_network_checks(url, user_id, token))

    secrets = (token,) if token else ()
    if json_output:
        payload = {
            "ok": all(check.ok for check in checks),
            "checks": [
                {
                    "name": check.name,
                    "ok": check.ok,
                    "detail": config.redact(check.detail, secrets),
                    "fix": config.redact(check.fix, secrets) if check.fix else None,
                }
                for check in checks
            ],
            "notes": [config.redact(note, secrets) for note in notes],
        }
        out(json.dumps(payload, sort_keys=True))
        return 0 if payload["ok"] else 1
    for check in checks:
        status = "ok" if check.ok else "FAIL"
        detail = config.redact(check.detail, secrets)
        line = f"[{status}] {check.name}: {detail}"
        if not check.ok and check.fix:
            line += f" — fix: {check.fix}"
        out(line)
    for note in notes:
        out(f"[note] {config.redact(note, secrets)}")

    return 0 if all(check.ok for check in checks) else 1
