"""Runtime-specific config locations and install/uninstall operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from mansio_client.env import env_or

from . import config, toml_edit

# The manifest registry lives in config so wake/tier routers can find it
# without importing the installer; re-export it for runtime callers.
MANIFESTS = config.MANIFESTS
manifest_for = config.manifest_for
runtime_manifest = config.runtime_manifest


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

    @property
    def manifest(self) -> config.RuntimeManifest:
        """Return the frozen manifest that describes this runtime's surfaces."""
        return config.manifest_for(self.name)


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
    "pi": RuntimeSpec(
        name="pi",
        config_relpath=Path(".pi") / "mcp.json",
        hooks_relpath=None,
        config_format="mcp-json",
        poll_format="plain",
        user_config_relpath=Path(".pi") / "agent" / "mcp.json",
    ),
    "file": RuntimeSpec(
        name="file",
        config_relpath=Path(".mansio") / "config.json",
        hooks_relpath=Path(".mansio") / "hooks.json",
        config_format="local-json",
        poll_format="plain",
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


_SCOPE_SEQUENCE: dict[str, tuple[str, ...]] = {
    "project": ("project",),
    "user": ("user",),
    "both": ("project", "user"),
}


def expand_scopes(scope: str) -> tuple[str, ...]:
    """Expand an installer scope into the per-scope values to process.

    Args:
        scope: One of ``project``, ``user`` or ``both``.

    Returns:
        One scope for ``project`` or ``user``, or both scopes in that order
        for ``both``.

    Raises:
        ConfigError: If *scope* is not a supported installer scope.
    """
    try:
        return _SCOPE_SEQUENCE[scope]
    except KeyError:
        raise config.ConfigError(
            f"unsupported scope {scope!r}; choose 'project', 'user' or 'both'"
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
    """Return the runtime's config path for *scope*.

    For most runtimes this is also the MCP config file.  Claude Code keeps
    MCP servers in a separate file (:func:`mcp_config_path`) and uses this
    path for its hook settings.
    """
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


def mcp_config_path(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> Path:
    """Return the file where the runtime actually reads MCP servers.

    Claude Code reads project MCP servers from ``.mcp.json`` and user MCP
    servers from the top-level ``mcpServers`` key of ``~/.claude.json``;
    its ``settings.json`` MCP key is not read.
    """
    if spec.name == "claude-code":
        relpath = Path(".mcp.json") if scope == "project" else Path(".claude.json")
        return scope_root(scope, cwd=cwd) / relpath
    return config_path(spec, scope, cwd=cwd)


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


def local_config_path(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> Path:
    """Return the local (non-MCP) config path for *spec* and *scope*.

    The path is shared by all runtimes so the file surface and the CLI surface
    can use the same connection settings when no MCP server is registered.
    """
    root = Path.home() if scope == "user" else scope_root(scope, cwd=cwd)
    return root / ".mansio" / "config.json"


def local_skill_path(scope: str, *, cwd: Path | None = None) -> Path:
    """Return the generated skill file that documents the CLI tool surface."""
    root = Path.home() if scope == "user" else scope_root(scope, cwd=cwd)
    return root / ".mansio" / "SKILL.md"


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


def _local_env(path: Path) -> dict[str, str]:
    """Return the MANSIO_* subset of a local config file."""
    data = config.load_json(path)
    env: dict[str, str] = {}
    for key in ("MANSIO_URL", "MANSIO_USER_ID", "MANSIO_TOKEN"):
        value = data.get(key)
        if isinstance(value, str) and value:
            env[key] = value
    return env


def read_env(spec: RuntimeSpec, scope: str, *, cwd: Path | None = None) -> dict | None:
    """Return the managed env block for one runtime/scope.

    A local config written for a non-MCP tool surface fills in values that
    the runtime's MCP config does not supply; MCP values win on a conflict.
    """
    path = mcp_config_path(spec, scope, cwd=cwd)
    if spec.config_format in ("json", "agy-json", "mcp-json"):
        env = _json_env(path)
        if env is None and spec.name == "claude-code":
            # Older installs wrote mcpServers into settings.json, which Claude
            # Code itself does not read; still honour it when resolving env.
            env = _json_env(config_path(spec, scope, cwd=cwd))
    elif spec.config_format == "opencode-json":
        env = _opencode_env(path)
    elif spec.config_format == "local-json":
        env = None
    elif path.exists():
        env = toml_edit.read_env(path.read_text(encoding="utf-8"))
    else:
        env = None

    local_path = local_config_path(spec, scope, cwd=cwd)
    if not local_path.exists():
        return env
    local = _local_env(local_path)
    if env is None:
        return local or None
    return {**local, **env}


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
        RUNTIMES["pi"],
        RUNTIMES["file"],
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


def _local_config_data(
    spec: RuntimeSpec, url: str, user_id: str, token: str | None
) -> dict[str, object]:
    """Build the connection and manifest block for a local config file."""
    manifest = spec.manifest
    data: dict[str, object] = {
        "MANSIO_URL": url,
        "MANSIO_USER_ID": user_id,
        "tool_surface": manifest.tool_surface,
        "session_src": manifest.session_src,
        "tier_support": sorted(manifest.tier_support),
        "wake": manifest.wake,
        "degradation": manifest.degradation,
    }
    if manifest.min_cli_version:
        data["min_cli_version"] = manifest.min_cli_version
    if token is not None:
        data["MANSIO_TOKEN"] = token
    return data


def _install_without_mcp(
    spec: RuntimeSpec,
    scope: str,
    *,
    url: str,
    user_id: str,
    token: str | None,
    wake: config.WakeHookConfig | None,
    codex_stop_hook: bool,
    channels: str | None,
    cwd: Path | None,
    dry_run: bool,
) -> list[config.WriteResult]:
    """Install the skill, hook and local config without registering MCP.

    opencode has no hook file format of its own: its idle wake is the managed
    plugin registered in ``opencode.json`` plus the SessionStart hook block
    the Claude/Codex-style installer shares.  With ``--no-mcp`` the installer
    still writes the plugin tuple and file so the wake path does not depend
    on MCP registration, and never invents hook events the runtime ignores.
    """
    from . import tool_surface

    secrets = (token,) if token else ()
    results: list[config.WriteResult] = []
    path = local_config_path(spec, scope, cwd=cwd)
    results.append(
        config.write_if_changed(
            path,
            config.dump_json(_local_config_data(spec, url, user_id, token)),
            dry_run=dry_run,
            secrets=secrets,
        )
    )
    skill = local_skill_path(scope, cwd=cwd)
    results.append(
        config.write_if_changed(skill, tool_surface.command_reference(), dry_run=dry_run)
    )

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
        config_path_value = config_path(spec, scope, cwd=cwd)
        data = config.load_json(config_path_value)
        config.merge_opencode_settings(
            data,
            url=url,
            user_id=user_id,
            token=token,
            plugin_path=plugin_path,
            plugin_options=_opencode_plugin_options(wake) if wake is not None else None,
            install_plugin=wake is not None,
            register_mcp=False,
        )
        results.append(
            config.write_if_changed(
                config_path_value, config.dump_json(data), dry_run=dry_run, secrets=secrets
            )
        )
        return results

    hooks_file = hooks_path(spec, scope, cwd=cwd)
    if hooks_file is None and spec.config_format == "json":
        # Claude Code keeps its hooks in settings.json beside the MCP file.
        hooks_file = config_path(spec, scope, cwd=cwd)
    if hooks_file is not None:
        hooks = config.load_json(hooks_file)
        config.merge_session_start_hook(hooks, config.hook_command(spec.poll_format, channels))
        if codex_stop_hook:
            config.merge_codex_stop_hook(hooks, channels)
        elif spec.name == "codex" and wake is None:
            config.remove_codex_stop_hooks(hooks)
        elif spec.name == "agy":
            if wake is None:
                config.remove_agy_stop_hooks(hooks)
            else:
                config.merge_agy_stop_hook(hooks, wake)
        elif spec.name == "claude-code" and wake is not None:
            config.merge_stop_wake_hook(hooks, wake)
        results.append(
            config.write_if_changed(
                hooks_file, config.dump_json(hooks), dry_run=dry_run, secrets=secrets
            )
        )
    return results


def _validate_install_args(
    spec: RuntimeSpec,
    wake: config.WakeHookConfig | None,
    codex_stop_hook: bool,
) -> None:
    """Reject wake combinations the runtime cannot install."""
    if wake is not None and spec.name not in ("claude-code", "opencode", "agy"):
        raise config.ConfigError(
            f"idle wake is not supported for {spec.name}; install only the polling hook"
        )
    if codex_stop_hook and spec.name != "codex":
        raise config.ConfigError("the Stop hook is supported only for codex")
    if codex_stop_hook and wake is not None:
        raise config.ConfigError("use either the Claude wake hook or the Codex Stop hook")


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
    mcp: bool | None = None,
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
    SessionStart hook and the Codex Stop handler; without it they poll every
    visible non-``_system:`` stream.

    *mcp* overrides the manifest's ``mcp`` flag. When MCP is disabled the
    installer skips MCP registration but still writes the SessionStart hook,
    the local config and the generated CLI skill.
    """
    _validate_install_args(spec, wake, codex_stop_hook)

    if token is None:
        # A routine reinstall must not silently drop the installed credential.
        token = read_token(spec, scope, cwd=cwd)

    register_mcp = spec.manifest.mcp if mcp is None else mcp
    if not register_mcp:
        return _install_without_mcp(
            spec,
            scope,
            url=url,
            user_id=user_id,
            token=token,
            wake=wake,
            codex_stop_hook=codex_stop_hook,
            channels=channels,
            cwd=cwd,
            dry_run=dry_run,
        )

    secrets = (token,) if token else ()
    results: list[config.WriteResult] = []
    path = config_path(spec, scope, cwd=cwd)

    if spec.config_format == "json":
        # Claude Code: MCP servers live in .mcp.json (project) or
        # ~/.claude.json (user); hooks stay in settings.json.
        mcp_path = mcp_config_path(spec, scope, cwd=cwd)
        data = config.load_json(mcp_path)
        config.merge_claude_mcp(data, url=url, user_id=user_id, token=token)
        results.append(
            config.write_if_changed(
                mcp_path, config.dump_json(data), dry_run=dry_run, secrets=secrets
            )
        )
        hooks = config.load_json(path)
        config.merge_claude_hooks(hooks, wake=wake, channels=channels)
        results.append(
            config.write_if_changed(path, config.dump_json(hooks), dry_run=dry_run, secrets=secrets)
        )
        return results

    if spec.config_format == "mcp-json":
        data = config.load_json(path)
        config.merge_mcp_server_json(data, url=url, user_id=user_id, token=token)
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


def _rewrite_json(
    path: Path,
    remove: Callable[[dict], None],
    *,
    dry_run: bool,
) -> list[config.WriteResult]:
    """Remove managed entries from *path* when it exists."""
    if not path.exists():
        return []
    data = config.load_json(path)
    remove(data)
    return [config.write_if_changed(path, config.dump_json(data), dry_run=dry_run)]


def _uninstall_claude(
    spec: RuntimeSpec, scope: str, path: Path, *, cwd: Path | None, dry_run: bool
) -> list[config.WriteResult]:
    """Remove Claude MCP entries and hooks from both config locations."""
    mcp_path = mcp_config_path(spec, scope, cwd=cwd)
    results = _rewrite_json(mcp_path, config.remove_claude_mcp, dry_run=dry_run)

    def clear_settings(data: dict) -> None:
        config.remove_claude_hooks(data)
        config.remove_claude_mcp(data)

    results.extend(_rewrite_json(path, clear_settings, dry_run=dry_run))
    return results


def uninstall(
    spec: RuntimeSpec, scope: str, *, cwd: Path | None = None, dry_run: bool = False
) -> list[config.WriteResult]:
    """Remove only the MANSIO MCP entry and managed hooks."""
    results: list[config.WriteResult] = []
    path = config_path(spec, scope, cwd=cwd)

    local_path = local_config_path(spec, scope, cwd=cwd)
    if local_path.exists():
        results.append(config.remove_file(local_path, dry_run=dry_run))
    skill_path = local_skill_path(scope, cwd=cwd)
    if skill_path.exists():
        results.append(config.remove_file(skill_path, dry_run=dry_run))

    if spec.config_format == "local-json":
        hooks_file = hooks_path(spec, scope, cwd=cwd)
        if hooks_file is not None and hooks_file.exists():
            hooks = config.load_json(hooks_file)
            config.remove_session_start_hooks(hooks)
            config.remove_stop_wake_hooks(hooks)
            results.append(
                config.write_if_changed(hooks_file, config.dump_json(hooks), dry_run=dry_run)
            )
        return results

    if spec.config_format == "json":
        return results + _uninstall_claude(spec, scope, path, cwd=cwd, dry_run=dry_run)

    if spec.config_format == "mcp-json":
        return results + _rewrite_json(path, config.remove_mcp_server_json, dry_run=dry_run)

    if spec.config_format == "opencode-json":
        plugin_path = opencode_wake_plugin_path(spec, scope, cwd=cwd)
        results.extend(
            _rewrite_json(
                path,
                lambda data: config.remove_opencode_settings(data, plugin_path=plugin_path),
                dry_run=dry_run,
            )
        )
        results.append(config.remove_file(plugin_path, dry_run=dry_run))
        return results

    if spec.config_format == "agy-json":
        results.extend(_rewrite_json(path, config.remove_agy_mcp, dry_run=dry_run))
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
