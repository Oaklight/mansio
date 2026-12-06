"""Runtime-specific config locations and install/uninstall operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from mansio_client.env import env_or

from . import config, toml_edit


@dataclass(frozen=True)
class RuntimeSpec:
    """Where one agent runtime keeps its config."""

    name: str
    config_relpath: Path
    hooks_relpath: Path | None
    config_format: str
    poll_format: str
    project_config_relpath: Path | None = None
    user_config_relpath: Path | None = None
    project_hooks_relpath: Path | None = None
    user_hooks_relpath: Path | None = None
    mcp_scope: str = "scope"


RUNTIMES: dict[str, RuntimeSpec] = {
    "claude-code": RuntimeSpec(
        name="claude-code",
        config_relpath=Path(".claude") / "settings.json",
        hooks_relpath=None,
        config_format="json",
        poll_format="claude",
    ),
    "codex": RuntimeSpec(
        name="codex",
        config_relpath=Path(".codex") / "config.toml",
        hooks_relpath=Path(".codex") / "hooks.json",
        config_format="toml",
        poll_format="codex",
    ),
    "opencode": RuntimeSpec(
        name="opencode",
        config_relpath=Path("opencode.json"),
        hooks_relpath=None,
        config_format="opencode-json",
        poll_format="plain",
        user_config_relpath=Path(".config") / "opencode" / "opencode.json",
    ),
    "agy": RuntimeSpec(
        name="agy",
        config_relpath=Path(".gemini") / "config" / "mcp_config.json",
        hooks_relpath=None,
        config_format="agy-json",
        poll_format="plain",
        project_hooks_relpath=Path(".agents") / "hooks.json",
        user_hooks_relpath=Path(".gemini") / "config" / "hooks.json",
        mcp_scope="user",
    ),
}


def get_runtime(name: str) -> RuntimeSpec:
    """Return the runtime spec for *name*."""
    try:
        return RUNTIMES[name]
    except KeyError:
        raise config.ConfigError(
            f"unsupported runtime {name!r}; choose one of: {', '.join(sorted(RUNTIMES))}"
        ) from None


def scope_root(scope: str, *, cwd: Path | None = None) -> Path:
    """Return the root directory for *scope*."""
    if scope == "project":
        return cwd or Path.cwd()
    if scope == "user":
        return Path.home()
    raise config.ConfigError(f"unsupported scope {scope!r}; choose 'project' or 'user'")


def _scoped_relpath(
    scope: str,
    default: Path | None,
    *,
    project: Path | None = None,
    user: Path | None = None,
) -> Path | None:
    """Return the path override for one scope, falling back to *default*."""
    override = project if scope == "project" else user
    return override if override is not None else default


def config_path(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> Path:
    """Return the runtime's MCP config path for *scope*."""
    relpath = _scoped_relpath(
        scope,
        spec.config_relpath,
        project=spec.project_config_relpath,
        user=spec.user_config_relpath,
    )
    if relpath is None:
        raise config.ConfigError(f"{spec.name} has no config path")
    root = Path.home() if spec.mcp_scope == "user" else scope_root(scope, cwd=cwd)
    return root / relpath


def hooks_path(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> Path | None:
    """Return the runtime's separate hooks path, if it has one."""
    relpath = _scoped_relpath(
        scope,
        spec.hooks_relpath,
        project=spec.project_hooks_relpath,
        user=spec.user_hooks_relpath,
    )
    if relpath is None:
        return None
    return scope_root(scope, cwd=cwd) / relpath


def opencode_wake_plugin_path(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> Path:
    """Return the managed opencode wake-plugin path for *scope*."""
    if spec.name != "opencode":
        raise config.ConfigError("the opencode wake plugin is only available for opencode")
    if scope == "project":
        return scope_root(scope, cwd=cwd) / ".opencode" / config.OPENCODE_PLUGIN_NAME
    return scope_root(scope, cwd=cwd) / ".config" / "opencode" / config.OPENCODE_PLUGIN_NAME


def opencode_wake_plugin_text() -> str:
    """Return the packaged opencode wake plugin source."""
    return (
        resources.files("mansio_client.agent")
        .joinpath("opencode_wake.js")
        .read_text(encoding="utf-8")
    )


def _json_env(path: Path) -> dict | None:
    if not path.exists():
        return None
    data = config.load_json(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(config.MCP_NAME)
    if not isinstance(entry, dict):
        return None
    env = entry.get("env")
    return env if isinstance(env, dict) else None


def _opencode_env(path: Path) -> dict | None:
    if not path.exists():
        return None
    data = config.load_json(path)
    servers = data.get("mcp")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(config.MCP_NAME)
    if not isinstance(entry, dict):
        return None
    env = entry.get("environment")
    return env if isinstance(env, dict) else None


def read_env(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> dict | None:
    """Return the managed env block for one runtime/scope."""
    path = config_path(spec, scope, cwd=cwd)
    if spec.config_format in ("json", "agy-json"):
        return _json_env(path)
    if spec.config_format == "opencode-json":
        return _opencode_env(path)
    if not path.exists():
        return None
    return toml_edit.read_env(path.read_text(encoding="utf-8"))


def read_user_id(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> str | None:
    """Return the installed MANSIO user id, if any."""
    env = read_env(spec, scope, cwd=cwd)
    if not env:
        return None
    value = env.get("MANSIO_USER_ID")
    return value if isinstance(value, str) and value else None


def read_url(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> str | None:
    """Return the installed MANSIO URL, if any."""
    env = read_env(spec, scope, cwd=cwd)
    if not env:
        return None
    value = env.get("MANSIO_URL")
    return value if isinstance(value, str) and value else None


def read_token(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> str | None:
    """Return the installed MANSIO token, if any."""
    env = read_env(spec, scope, cwd=cwd)
    if not env:
        return None
    value = env.get("MANSIO_TOKEN")
    return value if isinstance(value, str) and value else None


def used_user_ids(spec: RuntimeSpec, *, cwd: Path | None = None) -> set[str]:
    """Return every user id installed for *spec* in either scope."""
    used: set[str] = set()
    for scope in ("project", "user"):
        user_id = read_user_id(spec, scope, cwd=cwd)
        if user_id:
            used.add(user_id)
    return used


def _specs_for(poll_format: str) -> list[RuntimeSpec]:
    """Return the runtime specs whose config *poll_format* searches."""
    if poll_format == "claude":
        return [RUNTIMES["claude-code"]]
    if poll_format == "codex":
        return [RUNTIMES["codex"]]
    return [
        RUNTIMES["claude-code"],
        RUNTIMES["codex"],
        RUNTIMES["opencode"],
        RUNTIMES["agy"],
    ]


def resolve_connection(
    poll_format: str = "plain",
    *,
    cwd: Path | None = None,
    url: str | None = None,
    user_id: str | None = None,
    runtime: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve the URL and user id for ``poll``, ``watch`` and ``doctor``.

    Explicit *url*/*user_id* win, then the environment, then the installed
    config of one runtime: project scope before user scope.  *runtime* names
    the caller's runtime and restricts the search to its config; without it,
    ``plain`` searches every runtime and returns the first one that supplies
    both values, so e.g. the opencode plugin must pass ``runtime="opencode"``.
    """
    url = url or env_or("MANSIO_URL")
    user_id = user_id or env_or("MANSIO_USER_ID")
    if url and user_id:
        return url, user_id

    specs = [get_runtime(runtime)] if runtime is not None else _specs_for(poll_format)
    for spec in specs:
        spec_url, spec_user = url, user_id
        for scope in ("project", "user"):
            if not spec_url:
                spec_url = read_url(spec, scope, cwd=cwd)
            if not spec_user:
                spec_user = read_user_id(spec, scope, cwd=cwd)
            if spec_url and spec_user:
                return spec_url, spec_user
    return url, user_id


def resolve_token(
    poll_format: str = "plain",
    *,
    cwd: Path | None = None,
    token: str | None = None,
    runtime: str | None = None,
) -> str | None:
    """Resolve the API token for ``poll``, ``watch`` and ``doctor``.

    Explicit *token* wins, then ``MANSIO_TOKEN``, then the installed config of
    one runtime (project before user).  *runtime* restricts the search to that
    runtime's config; without it, every runtime is tried in order.
    """
    token = token or env_or("MANSIO_TOKEN")
    if token:
        return token

    specs = [get_runtime(runtime)] if runtime is not None else _specs_for(poll_format)
    for spec in specs:
        for scope in ("project", "user"):
            value = read_token(spec, scope, cwd=cwd)
            if value:
                return value
    return token


def _opencode_plugin_options(wake: config.WakeHookConfig) -> dict[str, object]:
    """Return the options carried by the managed opencode plugin tuple."""
    timeout: int | float = wake.watch_timeout
    if float(wake.watch_timeout).is_integer():
        timeout = int(wake.watch_timeout)
    options: dict[str, object] = {"timeout": timeout}
    channels = wake.channels.strip() if isinstance(wake.channels, str) else ""
    if channels:
        options["channels"] = channels
    if wake.arm_at_head:
        options["armAtHead"] = True
    return options


def install(
    spec: RuntimeSpec,
    scope: str,
    *,
    url: str,
    user_id: str,
    token: str | None,
    wake: config.WakeHookConfig | None = None,
    codex_stop_hook: bool = False,
    channels: str | None = None,
    cwd: Path | None = None,
    dry_run: bool = False,
) -> list[config.WriteResult]:
    """Install or update the runtime config and hook.

    *token* is written when the caller passes a value (``--write-token``); when
    it is ``None`` an existing token in the target config is preserved instead
    of being dropped.

    *wake* installs the managed wake path for Claude Code, opencode or agy.
    *codex_stop_hook* installs the Codex async ``Stop`` handler, which is the
    default; an explicit ``--no-wake`` removes a previously installed managed
    hook. ``uninstall`` removes it too. *channels* pins the subscription in the
    SessionStart hook and the Codex Stop handler; without it they use the poll
    default (``agents``).
    """
    if wake is not None and spec.name not in ("claude-code", "opencode", "agy"):
        raise config.ConfigError(
            f"idle wake is not supported for {spec.name}; install only the polling hook"
        )
    if codex_stop_hook and spec.name != "codex":
        raise config.ConfigError("the Stop hook is supported only for codex")
    if codex_stop_hook and wake is not None:
        raise config.ConfigError("use either the Claude wake hook or the Codex Stop hook")

    if token is None:
        # A routine reinstall must not silently drop the installed credential.
        token = read_token(spec, scope, cwd=cwd)

    secrets = (token,) if token else ()
    results: list[config.WriteResult] = []
    path = config_path(spec, scope, cwd=cwd)

    if spec.config_format == "json":
        data = config.load_json(path)
        config.merge_claude_settings(
            data, url=url, user_id=user_id, token=token, wake=wake, channels=channels
        )
        results.append(
            config.write_if_changed(path, config.dump_json(data), dry_run=dry_run, secrets=secrets)
        )
        return results

    if spec.config_format == "opencode-json":
        plugin_path = opencode_wake_plugin_path(spec, scope, cwd=cwd)
        if wake is not None:
            results.append(
                config.write_if_changed(
                    plugin_path,
                    opencode_wake_plugin_text(),
                    dry_run=dry_run,
                    secrets=secrets,
                )
            )
        data = config.load_json(path)
        config.merge_opencode_settings(
            data,
            url=url,
            user_id=user_id,
            token=token,
            plugin_path=plugin_path,
            plugin_options=_opencode_plugin_options(wake) if wake is not None else None,
            install_plugin=wake is not None,
        )
        results.append(
            config.write_if_changed(path, config.dump_json(data), dry_run=dry_run, secrets=secrets)
        )
        return results

    if spec.config_format == "agy-json":
        data = config.load_json(path)
        config.merge_agy_mcp(data, url=url, user_id=user_id, token=token)
        results.append(
            config.write_if_changed(path, config.dump_json(data), dry_run=dry_run, secrets=secrets)
        )
    else:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        env = {"MANSIO_URL": url, "MANSIO_USER_ID": user_id}
        remove_keys: set[str] = {"MANSIO_TOKEN"}
        if token is not None:
            env["MANSIO_TOKEN"] = token
            remove_keys = set()
        new = toml_edit.upsert_server(
            old,
            command="mansio-mcp",
            args=[],
            env=env,
            remove_env_keys=remove_keys,
        )
        results.append(config.write_if_changed(path, new, dry_run=dry_run, secrets=secrets))

    hooks_file = hooks_path(spec, scope, cwd=cwd)
    if hooks_file is not None:
        hooks = config.load_json(hooks_file)
        if spec.name == "codex":
            config.merge_session_start_hook(hooks, config.hook_command(spec.poll_format, channels))
            if codex_stop_hook:
                config.merge_codex_stop_hook(hooks, channels)
            elif wake is None:
                # --no-wake on a reinstall removes the managed hook.
                config.remove_codex_stop_hooks(hooks)
        elif spec.name == "agy":
            if wake is None:
                config.remove_agy_stop_hooks(hooks)
            else:
                config.merge_agy_stop_hook(hooks, wake)
        results.append(
            config.write_if_changed(
                hooks_file, config.dump_json(hooks), dry_run=dry_run, secrets=secrets
            )
        )
    return results


def uninstall(
    spec: RuntimeSpec, scope: str, *, cwd: Path | None = None, dry_run: bool = False
) -> list[config.WriteResult]:
    """Remove only the MANSIO MCP entry and managed hooks."""
    results: list[config.WriteResult] = []
    path = config_path(spec, scope, cwd=cwd)

    if spec.config_format == "json":
        if path.exists():
            data = config.load_json(path)
            config.remove_claude_settings(data)
            results.append(config.write_if_changed(path, config.dump_json(data), dry_run=dry_run))
        return results

    if spec.config_format == "opencode-json":
        plugin_path = opencode_wake_plugin_path(spec, scope, cwd=cwd)
        if path.exists():
            data = config.load_json(path)
            config.remove_opencode_settings(data, plugin_path=plugin_path)
            results.append(config.write_if_changed(path, config.dump_json(data), dry_run=dry_run))
        results.append(config.remove_file(plugin_path, dry_run=dry_run))
        return results

    if spec.config_format == "agy-json":
        if path.exists():
            data = config.load_json(path)
            config.remove_agy_mcp(data)
            results.append(config.write_if_changed(path, config.dump_json(data), dry_run=dry_run))
    elif path.exists():
        old = path.read_text(encoding="utf-8")
        results.append(config.write_if_changed(path, toml_edit.remove_server(old), dry_run=dry_run))

    hooks_file = hooks_path(spec, scope, cwd=cwd)
    if hooks_file is not None and hooks_file.exists():
        hooks = config.load_json(hooks_file)
        if spec.name == "codex":
            config.remove_session_start_hooks(hooks)
            config.remove_codex_stop_hooks(hooks)
        elif spec.name == "agy":
            config.remove_agy_stop_hooks(hooks)
        results.append(
            config.write_if_changed(hooks_file, config.dump_json(hooks), dry_run=dry_run)
        )
    return results


def _has_managed_hook(
    spec: RuntimeSpec,
    scope: str,
    event: str,
    predicate: Callable[[object], bool],
    *,
    cwd: Path | None = None,
) -> bool:
    """Whether *event* contains a hook accepted by *predicate*."""
    path = hooks_path(spec, scope, cwd=cwd) or config_path(spec, scope, cwd=cwd)
    if not path.exists():
        return False
    data = config.load_json(path)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return False
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_hooks = group.get("hooks")
        if not isinstance(group_hooks, list):
            continue
        if any(predicate(hook) for hook in group_hooks):
            return True
    return False


def has_installed_hook(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> bool:
    """Whether the managed poll hook is present for *spec*/*scope*."""
    return _has_managed_hook(spec, scope, "SessionStart", config.is_mansio_poll_hook, cwd=cwd)


def has_wake_hook(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> bool:
    """Whether any managed ``Stop`` wake hook is present for *spec*/*scope*."""
    return _has_managed_hook(spec, scope, "Stop", config.is_mansio_any_wake_hook, cwd=cwd)


def has_codex_stop_hook(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> bool:
    """Whether the managed Codex ``Stop`` hook is present."""
    return _has_managed_hook(spec, scope, "Stop", config.is_mansio_codex_stop_hook, cwd=cwd)


def has_opencode_wake_plugin(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> bool:
    """Whether the managed opencode wake plugin is configured."""
    path = config_path(spec, scope, cwd=cwd)
    if not path.exists():
        return False
    data = config.load_json(path)
    plugins = data.get("plugin")
    if not isinstance(plugins, list):
        return False
    managed = opencode_wake_plugin_path(spec, scope, cwd=cwd)
    return any(config.is_managed_opencode_plugin(entry, managed) for entry in plugins)


def has_agy_stop_hook(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> bool:
    """Whether the managed agy ``Stop`` handler is present."""
    path = hooks_path(spec, scope, cwd=cwd)
    if path is None or not path.exists():
        return False
    data = config.load_json(path)
    for hook in data.values():
        if not isinstance(hook, dict):
            continue
        handlers = hook.get("Stop")
        if isinstance(handlers, list) and any(
            config.is_mansio_agy_stop_hook(handler) for handler in handlers
        ):
            return True
    return False
