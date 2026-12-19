"""Isolated bounded long-poll prototype for the notification benchmark.

This module is the ONLY place the benchmark adds server API surface. It is
loaded by ``bench_server.py`` only when ``--enable-longpoll`` is passed; core
Mansio code in ``packages/`` is untouched.

Prototype endpoint::

    GET /v1/query-wait?channel=<name>&after=<id>&limit=<n>&wait_seconds=<s>

It behaves like ``GET /v1/query``, except that when the first query returns
no rows and ``wait_seconds > 0``, it keeps the request open until a message is
published to that channel or ``wait_seconds`` elapses (bounded, max 30 s).
The response body is the same ``QueryResult`` shape as ``/v1/query``.

What a real core implementation would need (not done here):
  * an async route handler (the existing ``/v1/query`` runs ``query`` in
    ``asyncio.to_thread``; waiting needs an awaitable event, not a thread);
  * a bounded maximum wait strictly enforced server-side (added here);
  * cancellation on client disconnect so a waiter cannot outlive its socket;
    this prototype relies on the bounded wait instead;
  * a limit on concurrent waiters and per-connection memory (each waiter is
    one asyncio task behind an existing connection);
  * cross-process wakeup for backends that accept publishes from another
    process. Here ``Bus.subscribe`` starts the backend watch for watchable
    backends; SQLite in-process publishes notify directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from typing import Any

from mansio.adapters.routes._common import (
    _bad_request,
    _operation_error,
    session_context,
)
from mansio.authz import ChannelAuthorizer
from mansio.operations import OperationContext, OperationError
from mansio.operations.messages import query as query_messages
from mansio_core.contracts import (
    ContractError,
    QueryResult,
    parse_query,
)

MAX_WAIT_SECONDS = 30.0


def _parse_wait_seconds(params: dict[str, list[str]]) -> float:
    raw = (params.get("wait_seconds") or [""])[0]
    if raw == "":
        return 0.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise ContractError("'wait_seconds' must be a number", field="wait_seconds") from exc
    if not math.isfinite(value) or value < 0:
        raise ContractError(
            "'wait_seconds' must be a non-negative finite number", field="wait_seconds"
        )
    if value > MAX_WAIT_SECONDS:
        raise ContractError(
            f"'wait_seconds' must be at most {MAX_WAIT_SECONDS:g}", field="wait_seconds"
        )
    return value


def _result(outcome: Any, qp: Any, *, empty_total: int | None = None) -> dict[str, Any]:
    messages = outcome.messages if outcome is not None else []
    total = outcome.total if outcome is not None else (empty_total or 0)
    return QueryResult(
        messages=messages,
        count=len(messages),
        total=total,
        offset=qp.offset,
        has_more=len(messages) == qp.limit,
    ).to_dict()


def register_longpoll(  # noqa: C901
    app: Any,
    *,
    bus: Any,
    token_store: Any,
    allow_unauthenticated: bool,
    max_query_limit: int,
    settings: Any = None,
    on_wait_timeout: Any = None,
    on_wait_wake: Any = None,
    on_wait_enter: Any = None,
    on_wait_leave: Any = None,
) -> None:
    """Register the isolated ``/v1/query-wait`` route on *app*."""
    operations = OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=token_store,
        allow_unauthenticated=allow_unauthenticated,
        settings=settings,
    )

    @app.get("/v1/query-wait")
    async def query_wait(request: Any) -> dict | tuple:
        params = request.query_params
        try:
            qp = parse_query(params, max_limit=max_query_limit)
            wait_seconds = _parse_wait_seconds(params)
        except ContractError as err:
            return _bad_request(err)

        principal = request.state.principal
        ctx = session_context(operations, request)
        # Validate channel/ACL on the first query. The subscription is
        # registered first so a publish between the query and the wait cannot
        # be missed; it is released in the finally block.
        loop = asyncio.get_running_loop()
        event = asyncio.Event()

        def _on_message(message: Any) -> None:
            if message.channel != qp.channel:
                return
            with contextlib.suppress(RuntimeError):
                # Event loop closed while this callback was in flight.
                loop.call_soon_threadsafe(event.set)

        sub_id = await asyncio.to_thread(ctx.bus.subscribe, qp.channel, _on_message)
        try:
            try:
                outcome = await asyncio.to_thread(query_messages, ctx, principal, qp)
            except OperationError as err:
                return _operation_error(err)

            if outcome.messages or wait_seconds <= 0:
                return _result(outcome, qp)

            initial_total = outcome.total
            deadline = loop.time() + wait_seconds
            entered = False
            if on_wait_enter is not None:
                on_wait_enter()
            entered = True
            try:
                while True:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    try:
                        await asyncio.wait_for(event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    event.clear()
                    try:
                        outcome = await asyncio.to_thread(query_messages, ctx, principal, qp)
                    except OperationError as err:
                        return _operation_error(err)
                    if outcome.messages:
                        if on_wait_wake is not None:
                            on_wait_wake()
                        return _result(outcome, qp)

                if on_wait_timeout is not None:
                    on_wait_timeout()
                return {
                    "messages": [],
                    "count": 0,
                    "total": initial_total,
                    "offset": qp.offset,
                    "has_more": False,
                }
            finally:
                if entered and on_wait_leave is not None:
                    on_wait_leave()
        finally:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(ctx.bus.unsubscribe, sub_id)
