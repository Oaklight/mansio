"""Environment-variable resolution shared by the CLI and MCP entry points.

Canonical names are ``MANSIO_URL``, ``MANSIO_USER_ID``, and ``MANSIO_TOKEN``.
Two generations of older names are still accepted, each with a
``DeprecationWarning``:

- ``MANSIO_AGENT_ID`` — pre-``user_id`` rename (see the agent_id → user_id
  refactor); documented by the adapter examples as ``MANSIO_USER_ID`` since
  the mansio-mcp entry point landed.
- ``PIAZZA_*`` — pre-project-rename.
"""

from __future__ import annotations

import os
import warnings

from mansio_core.types import is_valid_session_id

# Canonical name -> deprecated aliases, highest precedence first.
_LEGACY_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "MANSIO_URL": ("PIAZZA_URL",),
    "MANSIO_USER_ID": ("MANSIO_AGENT_ID", "PIAZZA_AGENT_ID"),
    "MANSIO_TOKEN": ("PIAZZA_TOKEN",),
}

# Runtime-specific session variables, highest precedence first.  The
# explicit ``MANSIO_SESSION_ID`` always wins because an operator setting it
# means to override whatever the host runtime advertises.
_RUNTIME_SESSION_VARS: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CODE_SESSION_ID",),
    "codex": ("CODEX_SESSION_ID", "CODEX_THREAD_ID"),
    "pi": ("PI_SESSION_ID",),
}
_FALLBACK_SESSION_VARS: tuple[str, ...] = (
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "PI_SESSION_ID",
)


def validate_session_id(session_id: str) -> str:
    """Return *session_id* when it matches the session wire rule.

    Args:
        session_id: Candidate runtime session id.

    Returns:
        The same value, unchanged.

    Raises:
        ValueError: If the value is empty, longer than 64 characters, or
            contains anything but letters, digits, ``.``, ``_`` and ``-``.
    """
    if not is_valid_session_id(session_id):
        raise ValueError(
            f"invalid session id {session_id!r}: expected 1-64 characters of "
            "letters, digits, '.', '_' or '-'"
        )
    return session_id


def env_or(name: str, default: str | None = None) -> str | None:
    """Read ``name`` from the environment, falling back to deprecated aliases.

    Args:
        name: Canonical environment variable name.
        default: Returned when neither the canonical name nor any alias is set.

    Returns:
        The resolved value, or ``default``.
    """
    val = os.environ.get(name)
    if val is not None:
        return val
    for legacy in _LEGACY_ENV_ALIASES.get(name, ()):
        legacy_val = os.environ.get(legacy)
        if legacy_val is not None:
            warnings.warn(
                f"{legacy} is deprecated, use {name} instead",
                DeprecationWarning,
                stacklevel=2,
            )
            return legacy_val
    return default


def resolve_session_id(runtime: str | None = None) -> str | None:
    """Return the runtime session id advertised by the environment.

    Precedence is ``MANSIO_SESSION_ID`` first, then the variable of the
    named *runtime* (``"claude"`` → ``CLAUDE_CODE_SESSION_ID``,
    ``"codex"`` → ``CODEX_SESSION_ID``, then the older
    ``CODEX_THREAD_ID``).  Without a runtime, the known variables are
    tried in that order.

    Args:
        runtime: Optional runtime name used by ``mansio-agent``.

    Returns:
        The session id, or ``None`` when no variable is set or its value
        is empty.

    Raises:
        ValueError: If the selected value is not a valid session id.  An
            explicit ``MANSIO_SESSION_ID`` with a typo must fail loudly
            rather than silently fall back to per-user behavior.
    """
    explicit = os.environ.get("MANSIO_SESSION_ID")
    if explicit:
        candidates = (explicit,)
    else:
        names = _RUNTIME_SESSION_VARS.get((runtime or "").lower(), _FALLBACK_SESSION_VARS)
        candidates = tuple(os.environ[name] for name in names if os.environ.get(name))
    if not candidates:
        return None
    return validate_session_id(candidates[0])
