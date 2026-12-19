"""Account-key routes: issue, list and revoke the key's account's agent tokens."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.account import (
    AccountResult,
    AccountTokenCreatedResult,
    AccountTokenRevokedResult,
    AccountTokenRotatedResult,
    AccountTokensResult,
    parse_account_token_create,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationContext, OperationError
from mansio.operations import account_tokens as token_operations

from ._common import _bad_request, _operation_error

if TYPE_CHECKING:
    from mansio._vendor.httpserver import Request

    from . import RouteContext


def register(app: App, ctx: RouteContext) -> None:
    """Register ``/v1/account/tokens``; the HTTP adapter confines account keys here."""
    operations = OperationContext(
        bus=ctx.bus,
        authz=ctx.authz,
        token_store=ctx.token_store,
        allow_unauthenticated=ctx.allow_unauthenticated,
        settings=ctx.settings,
    )

    @app.get("/v1/account")
    async def get_account(request: Request) -> dict | tuple:
        try:
            account = await asyncio.to_thread(
                token_operations.account_info, operations, request.state.principal
            )
        except OperationError as err:
            return _operation_error(err)
        return AccountResult(account=account).to_dict()

    @app.get("/v1/account/tokens")
    async def list_account_tokens(request: Request) -> dict | tuple:
        try:
            account_id, tokens = await asyncio.to_thread(
                token_operations.list_tokens, operations, request.state.principal
            )
        except OperationError as err:
            return _operation_error(err)
        return AccountTokensResult(account_id=account_id, tokens=tokens).to_dict()

    @app.post("/v1/account/tokens")
    async def issue_account_token(request: Request) -> dict | tuple:
        try:
            dto = parse_account_token_create(_body(request))
        except ContractError as err:
            return _bad_request(err)
        try:
            report = await asyncio.to_thread(
                token_operations.issue_token,
                operations,
                request.state.principal,
                dto.user_id,
                dto.label,
            )
        except OperationError as err:
            return _operation_error(err)
        result = AccountTokenCreatedResult(
            token=report.token,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )
        return result.to_dict(), 201

    @app.delete("/v1/account/tokens/<token_id>")
    async def revoke_account_token(request: Request, token_id: str) -> dict | tuple:
        try:
            report = await asyncio.to_thread(
                token_operations.revoke_token, operations, request.state.principal, token_id
            )
        except OperationError as err:
            return _operation_error(err)
        return AccountTokenRevokedResult(
            deleted=token_id,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        ).to_dict()

    @app.post("/v1/account/tokens/<token_id>/rotate")
    async def rotate_account_token(request: Request, token_id: str) -> dict | tuple:
        try:
            report = await asyncio.to_thread(
                token_operations.rotate_token, operations, request.state.principal, token_id
            )
        except OperationError as err:
            return _operation_error(err)
        return AccountTokenRotatedResult(
            token=report.token,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        ).to_dict()


def _body(request: Request) -> Any:
    """The JSON body, or an empty object for no body (the parser then refuses it)."""
    try:
        return request.json() if request.body else {}
    except ValueError:
        return None
