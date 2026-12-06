"""Session login, logout and auth-check routes."""

from __future__ import annotations

from typing import Any

from mansio._vendor.httpserver import App, JSONResponse, Response
from mansio._vendor.structlog import get_logger
from mansio.admin_user_store import ROOT_USERNAME
from mansio.operations import OperationError
from mansio.operations import admin_users as admin_user_operations

from ..auth import SessionAuth
from ._shared import RouteContext, operation_error, same_origin

logger = get_logger(__name__)


def _audit_denied(ctx: RouteContext, username: str, client_ip: str) -> None:
    """Audit a failed login; a failure to audit never changes the 401."""
    try:
        admin_user_operations.audit_login_denied(ctx.operations, username, client_ip)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Admin login-denial audit failed", error=str(exc))


def _login(ctx: RouteContext, auth: SessionAuth, request: Any) -> Response | dict | tuple:
    """Check credentials and open a session.

    Once a root admin user exists the database is authoritative: the login is
    ``username`` + ``password``, and a password-only request (the existing login
    form) logs in as ``root``. Before one exists (no token store) the single
    configured password is accepted, as it always was.
    """
    try:
        data = request.json()
    except ValueError:
        return {"error": "Request body must be valid JSON"}, 400
    if not isinstance(data, dict):
        return {"error": "Request body must be a JSON object"}, 400
    password = data.get("password", "")
    username = data.get("username")
    if not isinstance(password, str) or not (username is None or isinstance(username, str)):
        return {"error": "username and password must be strings"}, 400

    client_ip = request.client_addr[0]
    wait = auth._check_rate_limit(client_ip)
    if wait > 0:
        return {"error": "Too many attempts", "retry_after": round(wait, 1)}, 429

    store = ctx.token_store
    user = None
    if store is not None and store.has_root_admin():
        name = username or ROOT_USERNAME
        user = store.verify_admin_login(name, password)
        if user is None:
            auth._record_failure(client_ip)
            _audit_denied(ctx, name, client_ip)
            message = "Invalid username or password" if username else "Invalid password"
            return {"error": message}, 401
    elif not auth.check_password(password):
        auth._record_failure(client_ip)
        return {"error": "Invalid password"}, 401

    auth._clear_failures(client_ip)
    session_token = auth.create_session(user["id"] if user is not None else None)
    body: dict[str, Any] = {"ok": True}
    if user is not None:
        body["user"] = {key: user[key] for key in ("id", "username", "role", "account_id")}
    resp = JSONResponse(body)
    resp.set_cookie(
        SessionAuth.COOKIE_NAME,
        session_token,
        httponly=True,
        samesite="Strict",
        path="/",
    )
    return resp


def register(app: App, ctx: RouteContext) -> None:
    """Register the session routes."""
    auth = ctx.auth

    @app.get("/api/auth-check")
    def auth_check(request: Any) -> dict:
        if auth is None:
            return {"authenticated": True, "required": False}
        session_token = request.cookies.get(SessionAuth.COOKIE_NAME)
        authenticated = bool(session_token and auth.validate_session(session_token))
        return {"authenticated": authenticated, "required": True}

    @app.post("/api/login")
    def login(request: Any) -> Response | dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin session changes are not allowed")
            )
        if auth is None:
            return {"ok": True}
        return _login(ctx, auth, request)

    @app.post("/api/logout")
    def logout(request: Any) -> Response | dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin session changes are not allowed")
            )
        if auth:
            session_token = request.cookies.get(SessionAuth.COOKIE_NAME)
            if session_token:
                auth.revoke_session(session_token)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SessionAuth.COOKIE_NAME, path="/")
        return resp
