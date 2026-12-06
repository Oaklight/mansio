"""Namespace creation, metadata, and namespace ACL routes."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mansio_core.contracts import (
    ACLAddResult,
    ACLRemoveResult,
    ACLResult,
    ContractError,
    NamespaceResult,
    NamespacesResult,
    parse_acl_add,
    parse_namespace_create,
    parse_namespaces,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationContext, OperationError
from mansio.operations.namespaces import (
    add_namespace_acl_entry,
    get_namespace_acl,
    list_namespaces,
    remove_namespace_acl_entry,
)
from mansio.operations.namespaces import create_namespace as create_namespace_operation
from mansio.operations.namespaces import delete_namespace as delete_namespace_operation
from mansio.operations.namespaces import get_namespace as get_namespace_operation

from ._common import _bad_request, _error, _json_body, _operation_error

if TYPE_CHECKING:
    from mansio._vendor.httpserver import Request

    from . import RouteContext

_NAMESPACE_UNSUPPORTED = "Backend does not support namespaces"


def _operations(ctx: RouteContext) -> OperationContext:
    return OperationContext(
        bus=ctx.bus,
        authz=ctx.authz,
        token_store=ctx.token_store,
        allow_unauthenticated=ctx.allow_unauthenticated,
        settings=ctx.settings,
    )


def register(app: App, ctx: RouteContext) -> None:
    """Register namespace and namespace ACL routes."""
    operations = _operations(ctx)
    _register_namespace_routes(app, operations)
    _register_namespace_acl_routes(app, operations)


def _register_namespace_routes(app: App, operations: OperationContext) -> None:
    @app.get("/v1/namespaces")
    async def namespaces(request: Request) -> dict | tuple:
        try:
            query = parse_namespaces(request.query_params)
        except ContractError as err:
            return _bad_request(err)
        try:
            result = await asyncio.to_thread(
                list_namespaces, operations, request.state.principal, query
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return NamespacesResult(namespaces=result.namespaces).to_dict()

    @app.post("/v1/namespaces")
    async def create_namespace(request: Request) -> dict | tuple:
        try:
            payload = parse_namespace_create(_json_body(request))
        except ContractError as err:
            return _bad_request(err)
        try:
            result = await asyncio.to_thread(
                create_namespace_operation,
                operations,
                request.state.principal,
                payload,
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return NamespaceResult(namespace=result.namespace).to_dict(), 201

    @app.get("/v1/namespaces/<name>")
    async def get_namespace(request: Request, name: str = "") -> dict | tuple:
        try:
            result = await asyncio.to_thread(
                get_namespace_operation, operations, request.state.principal, name
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return NamespaceResult(namespace=result.namespace).to_dict()

    @app.delete("/v1/namespaces/<name>")
    async def delete_namespace(request: Request, name: str = "") -> dict | tuple:
        try:
            result = await asyncio.to_thread(
                delete_namespace_operation, operations, request.state.principal, name
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return result.to_dict()


def _register_namespace_acl_routes(app: App, operations: OperationContext) -> None:
    @app.get("/v1/namespaces/<name>/acl")
    async def namespace_acl(request: Request, name: str = "") -> dict | tuple:
        try:
            entries = await asyncio.to_thread(
                get_namespace_acl, operations, request.state.principal, name
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return ACLResult(acl=entries).to_dict()

    @app.post("/v1/namespaces/<name>/acl")
    async def namespace_acl_add(request: Request, name: str = "") -> dict | tuple:
        try:
            payload = parse_acl_add(_json_body(request))
        except ContractError as err:
            return _bad_request(err)
        try:
            result = await asyncio.to_thread(
                add_namespace_acl_entry,
                operations,
                request.state.principal,
                name,
                payload,
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return ACLAddResult(status=result.status, entry=result.entry).to_dict()

    @app.delete("/v1/namespaces/<name>/acl/<user_id>")
    async def namespace_acl_remove(
        request: Request, name: str = "", user_id: str = ""
    ) -> dict | tuple:
        try:
            result = await asyncio.to_thread(
                remove_namespace_acl_entry,
                operations,
                request.state.principal,
                name,
                user_id,
            )
        except OperationError as err:
            return _operation_error(err)
        except NotImplementedError:
            return _error("Not Implemented", _NAMESPACE_UNSUPPORTED, 501)
        return ACLRemoveResult(status=result.status).to_dict()
