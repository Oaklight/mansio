"""Namespace use cases: template provisioning and namespace ACL defaults."""

from __future__ import annotations

from datetime import datetime, timezone

from mansio_core.contracts import (
    ACLAddEntry,
    ACLAddRequest,
    ACLAddResult,
    ACLRemoveResult,
    DeleteNamespaceResult,
    NamespaceCreateRequest,
    NamespaceResult,
    NamespacesRequest,
    NamespacesResult,
)
from mansio_core.types import (
    NAMESPACE_TEMPLATE_RETENTION_DEFAULTS,
    NAMESPACE_TEMPLATES,
    ACLEntry,
    Namespace,
    RetentionPolicy,
    is_valid_project_namespace_name,
    project_namespace_name,
    self_namespace_name,
    tenant_namespace_name,
)

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _require_namespace(ctx: OperationContext, name: str) -> Namespace:
    """Return *name*'s namespace or raise ``not_found``."""
    try:
        namespace = ctx.bus.get_namespace(name)
    except NotImplementedError as exc:
        raise NotImplementedError("Namespaces are not supported by this backend") from exc
    if namespace is None:
        raise OperationError("not_found", f"Namespace '{name}' not found")
    return namespace


def _can_read(ctx: OperationContext, principal: Principal, namespace: Namespace) -> bool:
    """Whether *principal* may see *namespace* and its streams."""
    user_id = principal.user_id
    if user_id is None:
        return True
    if namespace.owner == user_id:
        return True
    if namespace.template == "self":
        return False
    if namespace.template == "tenant":
        return principal.account_id == namespace.account_id
    try:
        return ctx.bus.check_namespace_access(namespace.name, user_id, "read")
    except NotImplementedError:
        return False


def _require_read(ctx: OperationContext, principal: Principal, namespace: Namespace) -> None:
    if not _can_read(ctx, principal, namespace):
        raise OperationError("not_found", f"Namespace '{namespace.name}' not found")


def _require_manage(ctx: OperationContext, principal: Principal, namespace: Namespace) -> None:
    user_id = principal.user_id
    if user_id is None or namespace.owner == user_id:
        return
    try:
        allowed = ctx.bus.check_namespace_access(namespace.name, user_id, "manage")
    except NotImplementedError:
        allowed = False
    if not allowed:
        raise OperationError(
            "forbidden", f"Agent '{user_id}' lacks manage permission on '{namespace.name}'"
        )


def _seed_acl(ctx: OperationContext, principal: Principal, namespace: Namespace) -> None:
    """Grant the namespace owner, and for a tenant every current member."""
    now = _now_iso()
    owner = namespace.owner
    if owner:
        ctx.bus.add_namespace_acl_entry(
            ACLEntry(
                channel=namespace.name,
                user_id=owner,
                permission="owner",
                granted_at=now,
                granted_by=principal.user_id,
            )
        )
    if namespace.template != "tenant" or not namespace.account_id:
        return
    store = ctx.token_store
    if store is None:
        return
    for row in store.list_users(account_key=True):
        if row.get("account_id") != namespace.account_id:
            continue
        user_id = str(row["user_id"])
        if user_id == owner:
            continue
        ctx.bus.add_namespace_acl_entry(
            ACLEntry(
                channel=namespace.name,
                user_id=user_id,
                permission="member",
                granted_at=now,
                granted_by=principal.user_id,
            )
        )


def list_namespaces(
    ctx: OperationContext, principal: Principal, request: NamespacesRequest
) -> NamespacesResult:
    """List namespaces visible to the caller, newest last."""
    try:
        namespaces = ctx.bus.list_namespaces()
    except NotImplementedError as exc:
        raise NotImplementedError("Namespaces are not supported by this backend") from exc
    if request.template is not None:
        namespaces = [ns for ns in namespaces if ns.template == request.template]
    visible = [ns for ns in namespaces if _can_read(ctx, principal, ns)]
    return NamespacesResult(namespaces=visible)


def get_namespace(ctx: OperationContext, principal: Principal, name: str) -> NamespaceResult:
    """Return one namespace or the same 404 a missing namespace gets."""
    namespace = _require_namespace(ctx, name)
    _require_read(ctx, principal, namespace)
    return NamespaceResult(namespace=namespace)


def create_namespace(
    ctx: OperationContext, principal: Principal, dto: NamespaceCreateRequest
) -> NamespaceResult:
    """Create a namespace and provision its template streams.

    ``self`` and ``tenant`` are ensure-like: an existing namespace with the
    same owner/account is returned unchanged. A project name is globally
    unique and a duplicate is a conflict.
    """
    if dto.template not in NAMESPACE_TEMPLATES:
        allowed = ", ".join(sorted(NAMESPACE_TEMPLATES))
        raise OperationError("bad_request", f"template must be one of: {allowed}")

    user_id = principal.user_id
    if dto.template == "self":
        if user_id is None:
            raise OperationError("bad_request", "A self namespace requires a user-scoped principal")
        name = self_namespace_name(user_id)
        owner = user_id
        account_id = principal.account_id
    elif dto.template == "tenant":
        if principal.account_id is None:
            raise OperationError(
                "bad_request", "A tenant namespace requires an account-scoped principal"
            )
        name = tenant_namespace_name(principal.account_id)
        owner = user_id or dto.owner
        if owner is None:
            raise OperationError("bad_request", "'owner' is required for a tenant namespace")
        account_id = principal.account_id
    else:
        if not dto.name or not is_valid_project_namespace_name(dto.name):
            raise OperationError(
                "bad_request",
                "Project name must be the bare id (e.g. 'mansio'), "
                "3-64 chars, lowercase, starting with a letter and using "
                "only letters, digits or '-'",
            )
        name = project_namespace_name(dto.name)
        owner = user_id or dto.owner
        if owner is None:
            raise OperationError("bad_request", "'owner' is required for a project namespace")
        account_id = principal.account_id

    try:
        existing = ctx.bus.get_namespace(name)
    except NotImplementedError as exc:
        raise NotImplementedError("Namespaces are not supported by this backend") from exc
    if existing is not None:
        if dto.template != "project" and existing.template == dto.template:
            return NamespaceResult(namespace=existing)
        raise OperationError("conflict", f"Namespace '{name}' already exists")

    default_retention: RetentionPolicy | None = NAMESPACE_TEMPLATE_RETENTION_DEFAULTS.get(
        dto.template
    )
    namespace = Namespace(
        name=name,
        template=dto.template,
        owner=owner,
        account_id=account_id,
        created_at=_now_iso(),
        retention=dto.retention if dto.retention is not None else default_retention,
    )
    try:
        ctx.bus.create_namespace(namespace)
    except ValueError as exc:
        raise OperationError("conflict", str(exc)) from exc
    _seed_acl(ctx, principal, namespace)
    return NamespaceResult(namespace=namespace)


def delete_namespace(
    ctx: OperationContext, principal: Principal, name: str
) -> DeleteNamespaceResult:
    """Delete a namespace, its streams and its messages."""
    namespace = _require_namespace(ctx, name)
    _require_manage(ctx, principal, namespace)
    deleted = ctx.bus.delete_namespace(name)
    if not deleted:
        raise OperationError("not_found", f"Namespace '{name}' not found")
    return DeleteNamespaceResult(deleted=True, namespace=name)


# ── Namespace ACL ─────────────────────────────────────────────


def get_namespace_acl(ctx: OperationContext, principal: Principal, name: str) -> list[ACLEntry]:
    """Return namespace-level ACL defaults."""
    namespace = _require_namespace(ctx, name)
    _require_read(ctx, principal, namespace)
    return ctx.bus.get_namespace_acl(name)


def add_namespace_acl_entry(
    ctx: OperationContext, principal: Principal, name: str, dto: ACLAddRequest
) -> ACLAddResult:
    """Add one namespace ACL entry."""
    namespace = _require_namespace(ctx, name)
    _require_manage(ctx, principal, namespace)
    entry = ACLEntry(
        channel=name,
        user_id=dto.user_id,
        permission=dto.permission,
        granted_at=_now_iso(),
        granted_by=principal.user_id,
    )
    ctx.bus.add_namespace_acl_entry(entry)
    return ACLAddResult(
        status="ok",
        entry=ACLAddEntry(channel=name, user_id=entry.user_id, permission=entry.permission),
    )


def remove_namespace_acl_entry(
    ctx: OperationContext, principal: Principal, name: str, user_id: str
) -> ACLRemoveResult:
    """Remove one namespace ACL entry."""
    namespace = _require_namespace(ctx, name)
    _require_manage(ctx, principal, namespace)
    removed = ctx.bus.remove_namespace_acl_entry(name, user_id)
    if not removed:
        raise OperationError("not_found", f"ACL entry for '{user_id}' not found on '{name}'")
    return ACLRemoveResult(status="ok")
