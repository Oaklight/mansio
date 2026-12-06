"""Command-line interface for the mansio server.

Subcommands:
    mansio serve   — start Bus + AdminServer (+ optional HttpAdapter)
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
from typing import Any, NoReturn

from mansio import __version__
from mansio.bus import SQLiteBus

_LEGACY_DB = "piazza.db"
_DEFAULT_DB = "mansio.db"

# Default token store filename for backends with an operator-named local
# directory to put it in (currently just --maildir). Not a bare cwd-relative
# default: a server started from a different working directory must not
# silently open a different, empty token store.
_MAILDIR_TOKEN_DB_NAME = "tokens.db"

# Bind addresses that keep a listener on this machine only.
_LOCALHOST_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Opt-in flag for binding an API that enforces no authentication to a
# network-reachable address. Named here so the startup error can point at it.
_UNAUTH_OVERRIDE_FLAG = "--insecure-allow-unauthenticated-network-api"


def _cast_log_level(raw: str) -> str:
    """Parse an environment log level, rejecting values argparse would reject."""
    level = raw.strip().upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ValueError(level)
    return level


def _cast_switch(raw: str) -> bool:
    """Parse a boolean environment value with the settings vocabulary."""
    from mansio.settings import validate_setting_value

    return bool(validate_setting_value("legacy_cursor_mirror", raw))


# Environment fallbacks used by the effective-configuration panel. An
# explicit CLI flag always wins over these values.
_ENV_DEFAULTS = {
    "admin_port": ("MANSIO_ADMIN_PORT", int, 8741),
    "host": ("MANSIO_HOST", str, None),
    "db": ("MANSIO_DB", str, None),
    "log_level": ("MANSIO_LOG_LEVEL", _cast_log_level, "INFO"),
    "legacy_cursor_mirror": (
        "MANSIO_LEGACY_CURSOR_MIRROR",
        _cast_switch,
        False,
    ),
}


def _cast_presence_timeout(raw: str) -> int:
    """Validate a ``--presence-timeout-seconds`` value at parse time."""
    from mansio.settings import SettingsUpdateError, validate_setting_value

    try:
        return int(validate_setting_value("presence_timeout_seconds", int(raw)))
    except (TypeError, ValueError, SettingsUpdateError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _cast_max_account_keys(raw: str) -> int:
    """Validate a ``--max-account-keys`` value at parse time."""
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("max account keys must be an integer") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("max account keys must be at least 1")
    return value


def _redact_token(token: str, head: int = 8, tail: int = 4) -> str:
    """Redact a token for safe logging, showing only head and tail.

    Args:
        token: The full token string.
        head: Number of leading characters to show.
        tail: Number of trailing characters to show.

    Returns:
        Redacted string like ``"sk-abcd1...xyz9"``.
    """
    if len(token) <= head + tail:
        return token
    return f"{token[:head]}...{token[-tail:]}"


def _redact_url(value: str) -> tuple[str, bool]:
    """Return a display form of *value* with any URL credentials removed."""
    from urllib.parse import urlsplit

    parts = urlsplit(value)
    if not parts.netloc or "@" not in parts.netloc:
        return value, False
    host = parts.netloc.rsplit("@", 1)[1]
    redacted = parts._replace(netloc=f"<redacted>@{host}").geturl()
    return redacted, True


def _parse_host_port(value: str, default_host: str = "127.0.0.1") -> tuple[str, int]:
    """Parse a ``[HOST:]PORT`` string.

    Args:
        value: Either ``"PORT"`` or ``"HOST:PORT"``.
        default_host: Host to use when only port is given.

    Returns:
        Tuple of (host, port).

    Raises:
        argparse.ArgumentTypeError: If the value cannot be parsed.
    """
    if ":" in value:
        parts = value.rsplit(":", 1)
        try:
            return parts[0], int(parts[1])
        except ValueError:
            raise argparse.ArgumentTypeError(f"Invalid host:port: {value!r}") from None
    try:
        return default_host, int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid port: {value!r}") from None


# ── Argument Parsing ──────────────────────────────────────────────


def _build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser with subcommands.

    Returns:
        Configured ArgumentParser.
    """
    parser = argparse.ArgumentParser(
        prog="mansio",
        description="Mansio — agent messaging hub.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    sub = parser.add_subparsers(dest="command")

    # ── serve ─────────────────────────────────────────────────────
    serve = sub.add_parser("serve", help="Start the mansio server")
    backend_group = serve.add_mutually_exclusive_group()
    backend_group.add_argument(
        "-d",
        "--db",
        default=argparse.SUPPRESS,
        help="SQLite database path (default: mansio.db)",
    )
    backend_group.add_argument(
        "--maildir",
        metavar="PATH",
        default=None,
        help="Use Maildir backend at PATH instead of SQLite",
    )
    backend_group.add_argument(
        "--nats",
        metavar="URL",
        default=None,
        help="Use NATS backend at URL (e.g. nats://localhost:4222)",
    )
    serve.add_argument(
        "--token-db",
        metavar="PATH",
        default=None,
        help=(
            "SQLite file for the token store, independent of the message "
            "backend. Defaults to the message database with --db, or "
            f"{_MAILDIR_TOKEN_DB_NAME!r} inside the --maildir directory. "
            "Required with --nats, which names no local directory to "
            "default into"
        ),
    )
    serve.add_argument(
        "--max-account-keys",
        type=_cast_max_account_keys,
        default=None,
        metavar="N",
        help=(
            "Maximum active act- account keys per account (default: 3). Revoked keys do not count"
        ),
    )
    serve.add_argument(
        "--http",
        metavar="[HOST:]PORT",
        default=None,
        help="Enable HttpAdapter on [HOST:]PORT (e.g. 8742 or 0.0.0.0:8742)",
    )
    serve.add_argument(
        "--admin-port",
        type=int,
        default=argparse.SUPPRESS,
        help="Admin panel port (default: 8741)",
    )
    serve.add_argument(
        "--host",
        default=argparse.SUPPRESS,
        help="Admin panel bind address (default: 127.0.0.1)",
    )
    serve.add_argument(
        "--admin-password",
        default=None,
        help="Admin panel password (auto-generated when --remote is used)",
    )
    serve.add_argument(
        "--settings-file",
        default=None,
        metavar="PATH",
        help="JSON file for live settings (default: mansio-settings.json)",
    )
    serve.add_argument(
        "--remote",
        action="store_true",
        help=(
            "Shorthand: bind admin to 0.0.0.0 and auto-generate admin password. "
            "Equivalent to --host 0.0.0.0 with an auto-generated --admin-password"
        ),
    )
    serve.add_argument(
        "--token",
        default=None,
        help="Deprecated alias for --admin-password",
    )
    serve.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable all auth — API token auth and admin auth (dev only)",
    )
    serve.add_argument(
        _UNAUTH_OVERRIDE_FLAG,
        action="store_true",
        help=(
            "Allow binding an API that enforces no authentication to a "
            "network-reachable address. Without this, such a combination is "
            "refused at startup"
        ),
    )
    serve.add_argument(
        "--no-ui",
        action="store_true",
        help="Disable admin web UI, serve API only",
    )
    serve.add_argument(
        "--log-level",
        default=argparse.SUPPRESS,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO; live-editable through admin)",
    )
    serve.add_argument(
        "--presence-timeout-seconds",
        type=_cast_presence_timeout,
        default=argparse.SUPPRESS,
        metavar="SECONDS",
        help="Presence roster TTL, 30-3600 (default: 120; live-editable through admin)",
    )
    serve.add_argument(
        "--legacy-cursor-mirror",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "Also mirror cursor writes to the legacy _system:cursors:* channels, a "
            "rollback for old clients (default: off; env MANSIO_LEGACY_CURSOR_MIRROR; "
            "live-editable)"
        ),
    )
    serve.add_argument(
        "--irc",
        metavar="HOST:PORT",
        default=None,
        help="Enable IrcAdapter connecting to HOST:PORT (e.g. irc.example.com:6667)",
    )
    serve.add_argument(
        "--irc-nick",
        default="mansio-bot",
        help="IRC bot nickname (default: mansio-bot)",
    )
    serve.add_argument(
        "--irc-channels",
        nargs="*",
        default=None,
        help="Mansio channels to bridge to IRC (auto-mapped to #<name>)",
    )
    serve.add_argument(
        "--irc-user",
        action="append",
        metavar="NICK=USER",
        default=None,
        help=(
            "Map an IRC nick to a mansio user id (repeatable). Mapped nicks "
            "publish under that identity with the normal ACL checks"
        ),
    )
    serve.add_argument(
        "--irc-ssl",
        action="store_true",
        help="Use SSL/TLS for IRC connection",
    )

    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    When no subcommand is given, defaults to ``serve``.

    Args:
        argv: Argument list (defaults to sys.argv[1:]).

    Returns:
        Parsed arguments namespace.
    """
    parser = _build_parser()
    argv_list = list(argv if argv is not None else sys.argv[1:])
    args = parser.parse_args(argv_list)
    if args.command is None:
        argv_list = ["serve", *argv_list]
        args = parser.parse_args(argv_list)

    # The tracked flags use argparse.SUPPRESS, so an attribute is present
    # exactly when the command line set it.  Token matching would miss
    # ``-d`` and unambiguous abbreviations such as ``--log``.
    sources: dict[str, str] = {}
    for name in ("log_level", "presence_timeout_seconds", *_ENV_DEFAULTS):
        if hasattr(args, name):
            sources[name] = "cli"

    if "presence_timeout_seconds" not in sources:
        args.presence_timeout_seconds = 120
        sources["presence_timeout_seconds"] = "default"

    for name, (env_name, cast, default) in _ENV_DEFAULTS.items():
        if sources.get(name) == "cli":
            continue
        raw = os.environ.get(env_name)
        if raw is None:
            setattr(args, name, default)
            sources[name] = "default"
            continue
        try:
            value = cast(raw)
        except (TypeError, ValueError):
            setattr(args, name, default)
            sources[name] = "default"
        else:
            setattr(args, name, value)
            sources[name] = "env"

    args.config_sources = sources
    return args


# ── Subcommand Handlers ───────────────────────────────────────────


def _migrate_legacy_db(db_path: str, logger) -> str:
    """Auto-rename piazza.db to mansio.db when using the default path."""
    if db_path == _DEFAULT_DB and not os.path.exists(_DEFAULT_DB) and os.path.exists(_LEGACY_DB):
        import warnings

        warnings.warn(
            f"Legacy database '{_LEGACY_DB}' detected and auto-renamed to "
            f"'{_DEFAULT_DB}'. This auto-migration will be removed in mansio 1.0.",
            DeprecationWarning,
            stacklevel=2,
        )
        os.rename(_LEGACY_DB, _DEFAULT_DB)
        logger.info("Migrated database", old=_LEGACY_DB, new=_DEFAULT_DB)
    return db_path


def _create_bus(args: argparse.Namespace, logger: Any) -> Any:
    """Instantiate the message bus from CLI arguments."""
    if args.maildir:
        from mansio.backends.maildir import MaildirBackend
        from mansio.bus import Bus

        backend = MaildirBackend(args.maildir)
        logger.info("Bus started", backend="maildir", path=args.maildir)
        return Bus(backend=backend)

    if args.nats:
        from mansio.backends.nats import NATSBackend
        from mansio.bus import Bus

        backend = NATSBackend(url=args.nats)
        logger.info("Bus started", backend="nats", url=args.nats)
        return Bus(backend=backend)

    from mansio.backends.sqlite import SchemaVersionError

    db_path = _migrate_legacy_db(args.db or _DEFAULT_DB, logger)
    force_init = os.environ.get("MANSIO_FORCE_INIT", "") == "1"
    try:
        bus = SQLiteBus(db_path, force_init=force_init)
    except SchemaVersionError as exc:
        logger.error(
            str(exc),
            hint="Set MANSIO_FORCE_INIT=1 to force initialization (data may be lost)",
        )
        sys.exit(1)
    logger.info("Bus started", backend="sqlite", db=db_path)
    return bus


def _import_legacy_cursors(bus: Any, logger: Any) -> None:
    """Fold legacy cursor snapshots into the cursor table at startup (idempotent).

    Failure policy: log and keep serving. The import is idempotent and runs
    again on the next start, a failure loses no data (legacy channels are never
    touched), and refusing to start would turn a backend hiccup in a
    convenience migration into an outage. Until it succeeds, positions that
    exist only in a legacy snapshot are not visible, so clients replay from
    their stored table position.
    """
    from mansio.operations.cursors import import_legacy_cursors

    try:
        channels = import_legacy_cursors(bus)
    except Exception as exc:  # noqa: BLE001 - startup must not die on a migration step
        logger.error("Legacy cursor import failed; serving without it", error=str(exc))
        return
    if channels:
        logger.info("Imported legacy cursor snapshots", channels=channels)


def _is_off_host(host: str) -> bool:
    """Report whether binding to ``host`` makes a listener reachable off-machine.

    Anything that is not an explicit loopback name or address counts as
    off-host, including wildcard binds such as ``0.0.0.0`` and ``::``.

    Args:
        host: Bind address as written on the command line.

    Returns:
        True when the address is reachable from outside this machine.
    """
    return host not in _LOCALHOST_HOSTS


def _admin_bind_host(args: argparse.Namespace) -> str:
    """Resolve the admin panel bind host: explicit --host > --remote > loopback.

    Args:
        args: Parsed arguments namespace.

    Returns:
        The address the admin panel will bind to.
    """
    return args.host if args.host else ("0.0.0.0" if args.remote else "127.0.0.1")


def _api_bind_host(args: argparse.Namespace) -> str | None:
    """Resolve the HTTP API bind host from --http.

    Args:
        args: Parsed arguments namespace.

    Returns:
        The address the API will bind to, or None when --http is not set.
    """
    if not args.http:
        return None
    return _parse_host_port(args.http)[0]


def _check_network_exposure(args: argparse.Namespace, logger: Any) -> None:
    """Refuse to start when a network-reachable surface enforces no auth.

    Exposure is decided from the addresses actually bound — the API host from
    --http as well as the admin host — because those determine who can reach
    the server. Every backend can have a token store now (see
    _create_token_store), so the only way left to run an unauthenticated API
    is the explicit --no-auth opt-out, and that is what this guard checks.

    Args:
        args: Parsed arguments namespace.
        logger: Structured logger.

    Returns:
        None. Calls sys.exit(1) on an unsafe combination.
    """
    admin_host = _admin_bind_host(args)
    api_host = _api_bind_host(args)
    admin_exposed = _is_off_host(admin_host)
    api_exposed = api_host is not None and _is_off_host(api_host)
    # --no-auth strips auth from both surfaces.
    no_auth_exposed = args.no_auth and (admin_exposed or api_exposed)
    if not no_auth_exposed:
        return

    if args.insecure_allow_unauthenticated_network_api:
        logger.warning(
            "Serving an unauthenticated API on a network-reachable address",
            admin_host=admin_host,
            api_host=api_host,
            override=_UNAUTH_OVERRIDE_FLAG,
        )
        return

    logger.error(
        "--no-auth cannot be used with a network-reachable bind address "
        "(would expose an unauthenticated API to the network)",
        admin_host=admin_host,
        api_host=api_host,
        hint=(
            "Bind to 127.0.0.1, or drop --no-auth, or pass "
            f"{_UNAUTH_OVERRIDE_FLAG} to accept the risk"
        ),
    )
    sys.exit(1)


def _resolve_admin_auth(args: argparse.Namespace, logger: Any) -> tuple[str, str | None]:
    """Resolve admin host and password from CLI flags and the environment.

    Handles --host, --remote, --admin-password, --token (deprecated) and
    MANSIO_ADMIN_PASSWORD. An explicit flag wins over the environment.

    Args:
        args: Parsed arguments namespace.
        logger: Structured logger.

    Returns:
        Tuple of (admin_host, admin_password). Calls sys.exit on
        invalid combinations.
    """
    # Resolve --token as deprecated alias for --admin-password
    admin_password = args.admin_password
    if args.token:
        if admin_password:
            logger.error("Cannot use both --admin-password and --token (--token is deprecated)")
            sys.exit(1)
        import warnings

        warnings.warn(
            "--token is deprecated, use --admin-password instead. "
            "Support for --token will be removed in mansio 1.0.",
            DeprecationWarning,
            stacklevel=2,
        )
        admin_password = args.token

    sources = getattr(args, "config_sources", {})
    if admin_password:
        sources["admin_password"] = "cli"
    else:
        env_password = os.environ.get("MANSIO_ADMIN_PASSWORD")
        if env_password:
            admin_password = env_password
            sources["admin_password"] = "env"
        else:
            sources["admin_password"] = "default"

    admin_host = _admin_bind_host(args)

    # Auto-generate password when exposed without explicit auth
    if _is_off_host(admin_host) and not admin_password and not args.no_auth:
        import secrets

        admin_password = secrets.token_urlsafe(16)
        logger.warning(
            "Admin panel exposed without --admin-password, auto-generated one",
            admin_host=admin_host,
        )

    return admin_host, admin_password


def _resolve_token_db_path(args: argparse.Namespace) -> str | None:
    """Resolve the SQLite file backing the token store.

    Independent of the message backend: an explicit --token-db always wins.
    Beyond that, only defaults that belong to the deployment rather than to
    the shell's cwd are trustworthy — a cwd-relative default means starting
    the same server from a different directory silently opens a different,
    empty token store, which looks like every token (and the ability to
    authenticate at all) just vanished. Concretely:

    - --db (SQLite backend): the token store reuses the message database
      file, so a single-file deployment stays single-file.
    - --maildir: the operator already named a directory that belongs to
      this deployment, so the token store's file lives inside it.
    - --nats: names a remote connection string, not a local directory —
      there is no honest default, so this returns None and the caller
      requires an explicit --token-db.

    Args:
        args: Parsed arguments namespace.

    Returns:
        Filesystem path to the token store's SQLite file, or None when
        the backend has no directory to default into (--nats without
        --token-db).
    """
    if args.token_db:
        return args.token_db
    if args.maildir:
        return os.path.join(args.maildir, _MAILDIR_TOKEN_DB_NAME)
    if args.nats:
        return None
    return args.db or _DEFAULT_DB


def _create_token_store(args: argparse.Namespace, logger: Any) -> Any:
    """Create the token store used to authenticate API requests.

    The token store's file is resolved independently of the message
    backend (see _resolve_token_db_path), so every backend can have working
    auth. The only way to run without a token store is the explicit
    --no-auth opt-out; --nats additionally requires an explicit --token-db,
    since it has no directory to default one into.

    Args:
        args: Parsed arguments namespace.
        logger: Structured logger.

    Returns:
        TokenStore instance, or None when --no-auth is set.
    """
    if args.no_auth:
        return None

    token_db_path = _resolve_token_db_path(args)
    if token_db_path is None:
        logger.error(
            "--nats names no local directory to default a token store into",
            hint="Pass --token-db PATH to choose where tokens are stored, or --no-auth to run without auth",
        )
        sys.exit(1)

    from mansio.account_key_store import MAX_ACTIVE_KEYS
    from mansio.token_store import TokenStore

    # Independent of whatever directory-creation the message backend does —
    # a --maildir path or an explicit --token-db may name a directory that
    # doesn't exist yet.
    os.makedirs(os.path.dirname(token_db_path) or ".", exist_ok=True)
    token_store = TokenStore(
        token_db_path, max_account_keys=args.max_account_keys or MAX_ACTIVE_KEYS
    )
    token_count = len(token_store.list_tokens())
    if token_count > 0:
        logger.info("Token auth enabled", token_db=token_db_path, token_count=token_count)
    else:
        logger.info(
            "Token auth ready (no tokens yet — API will reject requests until a token is created)",
            token_db=token_db_path,
        )
    return token_store


def _start_http_adapter(
    args: argparse.Namespace, bus: Any, token_store: Any, logger: Any, settings: Any = None
) -> Any:
    """Start HttpAdapter if --http is set.

    Args:
        args: Parsed arguments namespace.
        bus: Message bus instance.
        token_store: Token store or None.
        logger: Structured logger.
        settings: Runtime settings for presence timeout resolution.

    Returns:
        HttpAdapter instance or None.
    """
    if not args.http:
        return None

    from mansio.adapters.http import HttpAdapter

    host, port = _parse_host_port(args.http)
    http_adapter = HttpAdapter(
        host=host,
        port=port,
        token_store=token_store,
        allow_unauthenticated=(token_store is None),
        settings=settings,
    )
    http_adapter.attach(bus)
    http_thread = threading.Thread(
        target=http_adapter.serve_forever,
        name="mansio-http-adapter",
        daemon=True,
    )
    http_thread.start()
    # Wait for server to bind (port changes from 0 to actual)
    for _ in range(50):
        _, actual_port = http_adapter.address
        if actual_port != 0:
            break
        time.sleep(0.01)
    actual_host, actual_port = http_adapter.address
    logger.info("HttpAdapter started", url=f"http://{actual_host}:{actual_port}")
    return http_adapter


def _parse_irc_users(values: list[str] | None, logger: Any) -> dict[str, str]:
    """Parse repeated ``--irc-user NICK=USER`` values into a mapping.

    Args:
        values: Raw ``NICK=USER`` strings, or None.
        logger: Structured logger.

    Returns:
        Mapping of IRC nick to mansio user id. Calls sys.exit(1) when a
        value does not contain exactly one non-empty ``=`` pair.
    """
    users: dict[str, str] = {}
    for value in values or []:
        nick, sep, user_id = value.partition("=")
        if not sep or not nick or not user_id:
            logger.error(
                "--irc-user requires NICK=USER format",
                value=value,
            )
            sys.exit(1)
        if nick in users:
            logger.error(
                "--irc-user repeats a nick",
                nick=nick,
                previous=users[nick],
                value=user_id,
            )
            sys.exit(1)
        users[nick] = user_id
    return users


def _start_irc_adapter(args: argparse.Namespace, bus: Any, token_store: Any, logger: Any) -> Any:
    """Start IrcAdapter if --irc is set.

    Args:
        args: Parsed arguments namespace.
        bus: Message bus instance.
        token_store: Token store or None. None means the adapter runs in
            no-auth mode and accepts messages from unmapped nicks.
        logger: Structured logger.

    Returns:
        IrcAdapter instance or None.
    """
    if not args.irc:
        return None

    from mansio.adapters.irc import IrcAdapter

    if ":" not in args.irc:
        logger.error("--irc requires HOST:PORT format (e.g. irc.example.com:6667)")
        sys.exit(1)
    irc_host, irc_port = _parse_host_port(args.irc)
    users = _parse_irc_users(args.irc_user, logger)
    try:
        irc_adapter = IrcAdapter(
            irc_host=irc_host,
            irc_port=irc_port,
            nickname=args.irc_nick,
            channels=args.irc_channels or [],
            users=users,
            token_store=token_store,
            allow_unauthenticated=(token_store is None),
            use_ssl=args.irc_ssl,
        )
    except ValueError as exc:
        logger.error("Invalid IRC adapter configuration", error=str(exc))
        sys.exit(1)
    irc_adapter.attach(bus)
    irc_thread = threading.Thread(
        target=irc_adapter.serve_forever,
        name="mansio-irc-adapter",
        daemon=True,
    )
    irc_thread.start()
    logger.info(
        "IrcAdapter started",
        host=irc_host,
        port=irc_port,
        nick=args.irc_nick,
        channels=args.irc_channels or [],
        mapped_users=len(users),
        authenticated=token_store is not None,
    )
    return irc_adapter


def _build_startup_fields(args: argparse.Namespace, admin_password: str | None) -> list[Any]:
    """Build the immutable, source-tagged startup fields for /api/config."""
    from mansio import __version__
    from mansio.settings import ConfigField

    sources = getattr(args, "config_sources", {})
    if args.nats:
        backend_type = "nats"
        backend_path, backend_secret = _redact_url(args.nats)
        backend_source = "cli"
    elif args.maildir:
        backend_type = "maildir"
        backend_path, backend_secret = args.maildir, False
        backend_source = "cli"
    else:
        backend_type = "sqlite"
        backend_path = args.db or _DEFAULT_DB
        backend_secret = False
        backend_source = sources.get("db", "default")

    http_host, http_port = _parse_host_port(args.http) if args.http else (None, None)
    admin_host = _admin_bind_host(args)
    listen_sources = {sources.get("admin_port", "default"), sources.get("host", "default")}
    listen_source = (
        "cli" if "cli" in listen_sources else "env" if "env" in listen_sources else "default"
    )
    allow_unauthenticated = bool(args.no_auth and not admin_password)
    password_source = sources.get("admin_password", "default")

    def field(
        key: str,
        label: str,
        value: object,
        source: str,
        group: str,
        hint: str,
        *,
        secret: bool = False,
        note: str = "",
    ) -> Any:
        return ConfigField(
            key=key,
            label=label,
            value=str(value),
            source=source,
            secret=secret,
            restart_required=True,
            editable=False,
            group=group,
            cli_hint=hint,
            note=note,
        )

    fields = [
        field(
            "admin.listen",
            "Admin listen",
            f"{admin_host}:{args.admin_port}",
            listen_source,
            "Network",
            f"mansio serve --host {admin_host} --admin-port {args.admin_port}",
        ),
        field(
            "http.listen",
            "HTTP listen",
            f"{http_host}:{http_port}" if args.http else "disabled",
            "cli" if args.http else "default",
            "Network",
            "mansio serve --http <host:port>",
        ),
        field(
            "backend.type",
            "Backend type",
            backend_type,
            backend_source,
            "Backend",
            f"mansio serve --{'nats' if backend_type == 'nats' else 'maildir' if backend_type == 'maildir' else 'db'} <value>",
        ),
        field(
            "backend.path",
            "Backend path",
            backend_path,
            backend_source,
            "Backend",
            "mansio serve --db <path>",
            secret=backend_secret,
            note="Credentials redacted" if backend_secret else "",
        ),
        field("version", "Package version", __version__, "default", "Backend", ""),
    ]
    fields.extend(
        [
            field(
                "auth.enabled",
                "Authentication",
                "disabled" if args.no_auth else "enabled",
                "cli" if args.no_auth else "default",
                "Auth",
                "mansio serve --no-auth" if args.no_auth else "Remove --no-auth to enable",
            ),
            field(
                "auth.allow_unauthenticated",
                "Allow unauthenticated",
                str(allow_unauthenticated).lower(),
                "cli" if args.no_auth else "default",
                "Auth",
                "mansio serve --no-auth",
            ),
            field(
                "auth.admin_password",
                "Admin password",
                "<redacted>" if admin_password else "<unset>",
                password_source,
                "Auth",
                "mansio serve --admin-password <redacted>",
                secret=True,
                note="Never shown; use a secret manager or MANSIO_ADMIN_PASSWORD",
            ),
            field(
                "irc.enabled",
                "IRC bridge",
                "enabled" if args.irc else "disabled",
                "cli" if args.irc else "default",
                "IRC",
                "mansio serve --irc <host:port>",
            ),
            field(
                "irc.server",
                "IRC server",
                args.irc or "<unset>",
                "cli" if args.irc else "default",
                "IRC",
                "mansio serve --irc <host:port>",
            ),
            field(
                "irc.nick",
                "IRC nick",
                args.irc_nick,
                "cli" if args.irc_nick != "mansio-bot" else "default",
                "IRC",
                "mansio serve --irc-nick <nick>",
            ),
            field(
                "irc.channels",
                "IRC channels",
                ", ".join(args.irc_channels or []) or "<none>",
                "cli" if args.irc_channels else "default",
                "IRC",
                "mansio serve --irc-channels <channels>",
            ),
        ]
    )
    return fields


def _create_runtime_settings(args: argparse.Namespace, admin_password: str | None) -> Any:
    """Build the settings store and runtime view at the composition root."""
    from mansio.settings import (
        EDITABLE_KEYS,
        RuntimeSettings,
        SettingsStore,
        validate_setting_value,
    )

    sources = getattr(args, "config_sources", {})
    cli_values: dict[str, object] = {}
    if sources.get("log_level") == "cli":
        cli_values["log_level"] = validate_setting_value("log_level", args.log_level)
    if sources.get("presence_timeout_seconds") == "cli":
        cli_values["presence_timeout_seconds"] = validate_setting_value(
            "presence_timeout_seconds", args.presence_timeout_seconds
        )

    if sources.get("legacy_cursor_mirror") == "cli":
        cli_values["legacy_cursor_mirror"] = True

    settings_file = (
        args.settings_file or os.environ.get("MANSIO_SETTINGS_FILE") or "mansio-settings.json"
    )
    env_values = {
        name: getattr(args, name)
        for name in _ENV_DEFAULTS
        if sources.get(name) == "env" and name in EDITABLE_KEYS
    }
    store = SettingsStore(settings_file, env_values=env_values)
    runtime = RuntimeSettings(
        store,
        startup_fields=_build_startup_fields(args, admin_password),
        cli_values=cli_values,
    )
    return runtime


def _cmd_serve(args: argparse.Namespace) -> None:
    """Handle the ``serve`` subcommand.

    Args:
        args: Parsed arguments namespace.
    """
    import logging

    from mansio._vendor.structlog import configure, get_logger

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    configure(logger_factory=lambda *a: logging.getLogger(a[0] if a else "mansio"))
    logger = get_logger("mansio")

    _check_network_exposure(args, logger)
    admin_host, admin_password = _resolve_admin_auth(args, logger)
    runtime_settings = _create_runtime_settings(args, admin_password)
    runtime_settings.apply()
    bus = _create_bus(args, logger)
    _import_legacy_cursors(bus, logger)
    token_store = _create_token_store(args, logger)

    http_adapter = _start_http_adapter(args, bus, token_store, logger, runtime_settings)
    irc_adapter = _start_irc_adapter(args, bus, token_store, logger)

    # Start AdminServer as an Adapter
    from mansio.admin import AdminServer

    admin_kwargs: dict[str, Any] = {
        "host": admin_host,
        "port": args.admin_port,
        "serve_ui": not args.no_ui,
        "remote": args.remote,
        "token_store": token_store,
        "settings": runtime_settings,
    }
    if admin_password:
        admin_kwargs["auth_password"] = admin_password

    admin = AdminServer(**admin_kwargs)
    admin.attach(bus)
    info = admin.start()
    logger.info("Admin panel", url=info.url)
    if info.password:
        logger.info("Admin password", password=_redact_token(info.password))

    # Block until SIGINT/SIGTERM.
    # Signal handler only sets an Event — all cleanup runs in the main
    # thread to avoid reentrant calls into Bus/HTTPServer from a signal
    # handler context.
    stop = threading.Event()

    def handle_signal(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    stop.wait()
    logger.info("Shutting down...")
    admin.shutdown()
    if irc_adapter:
        irc_adapter.shutdown()
    if http_adapter:
        http_adapter.shutdown()
    bus.close()


# ── Entry Point ───────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> None:
    """Entry point for the mansio CLI.

    Args:
        argv: Argument list (defaults to sys.argv[1:]).
    """
    args = parse_args(argv)
    _cmd_serve(args)


def _fail(message: str) -> NoReturn:
    """Print one error line to stderr and exit non-zero."""
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
