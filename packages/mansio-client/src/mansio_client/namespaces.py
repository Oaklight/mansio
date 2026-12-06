"""Namespace lifecycle and namespace-level ACL helpers.

A namespace is the L2 policy boundary that owns a set of streams.  Its
template decides which stream types it may contain and which streams are
provisioned at creation (``project``, ``tenant`` or ``self``).  A user's
private ``self`` namespace holds their ``notebook`` and ``memory`` record
streams; see :mod:`mansio_client.semantic`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, cast

from mansio_core.types import ACLEntry, Namespace

if TYPE_CHECKING:
    from mansio_client._state import ClientState


class NamespaceTransport(Protocol):
    """Transport calls the namespace mixin makes."""

    def namespace_create(
        self, name: str | None = None, template: str = "project"
    ) -> dict[str, Any]: ...

    def namespace_list(self, template: str | None = None) -> list[dict[str, Any]]: ...

    def namespace_get(self, name: str) -> dict[str, Any]: ...

    def namespace_delete(self, name: str) -> bool: ...

    def namespace_acl_get(self, name: str) -> list[ACLEntry]: ...

    def namespace_acl_add(self, name: str, user_id: str, permission: str = "read") -> ACLEntry: ...

    def namespace_acl_remove(self, name: str, user_id: str) -> bool: ...


def _parse_namespace(data: dict[str, Any]) -> Namespace:
    """Build a :class:`Namespace` from a transport document."""
    return Namespace(
        name=data["name"],
        template=data["template"],
        owner=data.get("owner"),
        account_id=data.get("account_id"),
        created_at=data.get("created_at", ""),
    )


class NamespaceMixin:
    """Create, inspect, delete namespaces and manage their ACL defaults."""

    def namespace_create(
        self: ClientState, name: str | None = None, template: str = "project"
    ) -> Namespace:
        """Create a namespace and provision its template streams.

        Args:
            name: Project namespace name, required when *template* is
                ``"project"``.  A ``self`` namespace is named
                ``self:<user>`` and a ``tenant`` namespace
                ``tenant:<account>``; the server derives both.
            template: ``"project"``, ``"tenant"`` or ``"self"``.

        Returns:
            The namespace, or the existing one when a ``self`` or
            ``tenant`` namespace already exists (those templates are
            ensure-like; a duplicate project name is an error).
        """
        transport = cast("NamespaceTransport", self._transport)
        return _parse_namespace(transport.namespace_create(name, template))

    def namespace_list(self: ClientState, template: str | None = None) -> list[Namespace]:
        """List namespaces visible to the caller, optionally by *template*."""
        transport = cast("NamespaceTransport", self._transport)
        return [_parse_namespace(row) for row in transport.namespace_list(template)]

    def namespace_get(self: ClientState, name: str) -> Namespace:
        """Return one namespace's metadata."""
        transport = cast("NamespaceTransport", self._transport)
        return _parse_namespace(transport.namespace_get(name))

    def namespace_delete(self: ClientState, name: str) -> bool:
        """Delete a namespace, its streams and their messages."""
        transport = cast("NamespaceTransport", self._transport)
        return transport.namespace_delete(name)

    def namespace_acl_get(self: ClientState, name: str) -> list[ACLEntry]:
        """Return the namespace's default ACL entries.

        Namespace entries are defaults inherited by the namespace's
        streams; a stream may override them with its own ACL.
        """
        transport = cast("NamespaceTransport", self._transport)
        return transport.namespace_acl_get(name)

    def namespace_acl_add(
        self: ClientState, name: str, user_id: str, permission: str = "read"
    ) -> ACLEntry:
        """Add or update one namespace ACL default."""
        transport = cast("NamespaceTransport", self._transport)
        return transport.namespace_acl_add(name, user_id, permission)

    def namespace_acl_remove(self: ClientState, name: str, user_id: str) -> bool:
        """Remove one namespace ACL default."""
        transport = cast("NamespaceTransport", self._transport)
        return transport.namespace_acl_remove(name, user_id)

    def _ensure_self_namespace(self: ClientState) -> str:
        """Ensure this user's ``self`` namespace exists and return its name.

        Creating a ``self`` namespace is idempotent on the server, so the
        client remembers that it succeeded and does not repeat the call.
        """
        name = f"self:{self._user_id}"
        if not self._self_namespace_ready:
            self.namespace_create(template="self")
            self._self_namespace_ready = True
        return name

    def _self_stream(self: ClientState, stream: str) -> str:
        """Return ``self:<user>/<stream>``, provisioning the namespace first."""
        return f"{self._ensure_self_namespace()}/{stream}"
