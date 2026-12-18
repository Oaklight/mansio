"""Stream-subscription routes."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mansio_core.contracts import (
    ContractError,
    SubscriptionPollResult,
    SubscriptionResult,
    SubscriptionsResult,
    SubscriptionUnreadResult,
    parse_subscription_advance,
    parse_subscription_create,
    parse_subscription_id,
    parse_subscription_list,
    parse_subscription_poll,
    parse_subscription_unread,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationContext, OperationError
from mansio.operations.subscriptions import advance as advance_subscription
from mansio.operations.subscriptions import create as create_subscription
from mansio.operations.subscriptions import delete as delete_subscription
from mansio.operations.subscriptions import list_subscriptions
from mansio.operations.subscriptions import poll as poll_subscription
from mansio.operations.subscriptions import unread as unread_subscription

from ._common import _bad_request, _json_body, _operation_error, session_context

if TYPE_CHECKING:
    from mansio._vendor.httpserver import Request

    from . import RouteContext


def register(app: App, ctx: RouteContext) -> None:
    """Register the subscription routes."""
    operations = OperationContext(
        bus=ctx.bus,
        authz=ctx.authz,
        token_store=ctx.token_store,
        allow_unauthenticated=ctx.allow_unauthenticated,
        settings=ctx.settings,
    )
    _register_list_and_create(app, operations)
    _register_advance(app, operations)
    _register_pattern_ops(app, operations)
    _register_delete(app, operations)


def _register_list_and_create(app: App, operations: OperationContext) -> None:
    @app.get("/v1/subscriptions")
    async def subscriptions_list(request: Request) -> dict | tuple:
        try:
            query = parse_subscription_list(request.query_params)
        except ContractError as err:
            return _bad_request(err)

        try:
            subscriptions = await asyncio.to_thread(
                list_subscriptions,
                session_context(operations, request),
                request.state.principal,
                query,
            )
        except OperationError as err:
            return _operation_error(err)

        return SubscriptionsResult(subscriptions=subscriptions).to_dict()

    @app.post("/v1/subscriptions")
    async def subscriptions_create(request: Request) -> dict | tuple:
        try:
            body = parse_subscription_create(_json_body(request, "JSON body required"))
        except ContractError as err:
            return _bad_request(err)

        try:
            subscription = await asyncio.to_thread(
                create_subscription,
                session_context(operations, request),
                request.state.principal,
                body,
            )
        except OperationError as err:
            return _operation_error(err)

        return SubscriptionResult(subscription=subscription).to_dict()


def _register_advance(app: App, operations: OperationContext) -> None:
    @app.post("/v1/subscriptions/<sub_id>/advance")
    async def subscriptions_advance(request: Request, sub_id: str) -> dict | tuple:
        try:
            sub_id = parse_subscription_id(sub_id)
            body = parse_subscription_advance(_json_body(request, "JSON body required"))
        except ContractError as err:
            return _bad_request(err)

        try:
            subscription = await asyncio.to_thread(
                advance_subscription,
                session_context(operations, request),
                request.state.principal,
                sub_id,
                body,
            )
        except OperationError as err:
            return _operation_error(err)

        return SubscriptionResult(subscription=subscription).to_dict()


def _register_pattern_ops(app: App, operations: OperationContext) -> None:
    @app.post("/v1/subscriptions/<sub_id>/poll")
    async def subscriptions_poll(request: Request, sub_id: str) -> dict | tuple:
        try:
            sub_id = parse_subscription_id(sub_id)
            raw = _json_body(request, "JSON body required") if request.body.strip() else None
            body = parse_subscription_poll(raw)
        except ContractError as err:
            return _bad_request(err)

        try:
            result = await asyncio.to_thread(
                poll_subscription,
                session_context(operations, request),
                request.state.principal,
                sub_id,
                body,
            )
        except OperationError as err:
            return _operation_error(err)

        return SubscriptionPollResult(
            messages=result.messages,
            truncated=result.truncated,
            next_position=result.next_position,
        ).to_dict()

    @app.get("/v1/subscriptions/<sub_id>/unread")
    async def subscriptions_unread(request: Request, sub_id: str) -> dict | tuple:
        try:
            sub_id = parse_subscription_id(sub_id)
            query = parse_subscription_unread(request.query_params)
        except ContractError as err:
            return _bad_request(err)

        try:
            result = await asyncio.to_thread(
                unread_subscription,
                session_context(operations, request),
                request.state.principal,
                sub_id,
                query,
            )
        except OperationError as err:
            return _operation_error(err)

        return SubscriptionUnreadResult(
            unread=result.unread, capped=result.capped, covered=result.covered
        ).to_dict()


def _register_delete(app: App, operations: OperationContext) -> None:
    @app.delete("/v1/subscriptions/<sub_id>")
    async def subscriptions_delete(request: Request, sub_id: str) -> dict | tuple:
        try:
            sub_id = parse_subscription_id(sub_id)
        except ContractError as err:
            return _bad_request(err)

        try:
            await asyncio.to_thread(
                delete_subscription,
                session_context(operations, request),
                request.state.principal,
                sub_id,
            )
        except OperationError as err:
            return _operation_error(err)

        return {"deleted": True, "id": sub_id}
