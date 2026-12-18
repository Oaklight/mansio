"""Namespace listing, creation, deletion, and wire shapes."""

from __future__ import annotations

from dataclasses import dataclass

from mansio_core.contracts.base import WireResult
from mansio_core.types import Namespace, RetentionPolicy


@dataclass(frozen=True, slots=True)
class NamespacesRequest:
    """Query parameters of ``GET /v1/namespaces``."""

    template: str | None = None


@dataclass(frozen=True, slots=True)
class NamespaceCreateRequest:
    """Body of ``POST /v1/namespaces``.

    ``name`` is the bare project id (``mansio``), required for
    ``template="project"``; the stored namespace is ``project:mansio``.
    ``self`` and ``tenant`` derive their canonical names from the caller.
    """

    template: str
    name: str | None = None
    owner: str | None = None
    retention: RetentionPolicy | None = None


@dataclass(frozen=True, slots=True)
class NamespacesResult(WireResult):
    """Response of ``GET /v1/namespaces``."""

    namespaces: list[Namespace]


@dataclass(frozen=True, slots=True)
class NamespaceResult(WireResult):
    """Response carrying one namespace."""

    namespace: Namespace


@dataclass(frozen=True, slots=True)
class DeleteNamespaceResult(WireResult):
    """Response of ``DELETE /v1/namespaces/<name>``."""

    deleted: bool
    namespace: str
