"""Typing surface shared by the :class:`MansioClient` mixins.

All state lives on :class:`~mansio_client.client.MansioClient`; the mixin
modules only declare what they use.  Everything here is defined under
``TYPE_CHECKING`` so the modules stay free of runtime coupling.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from typing import Literal, overload

    from mansio_core.transport import Transport
    from mansio_core.types import ACLEntry, Message, Namespace, Subscription

    from mansio_client.coalesce import _Coalescer
    from mansio_client.loop import LoopSuspected, _LoopGuard
    from mansio_client.resource import ResourceManager
    from mansio_client.subscriptions import PollBatch, UnreadReport

    class ClientState(Protocol):
        """The attributes and methods the mixins rely on."""

        _user_id: str
        _session_id: str | None
        _display_name: str
        _transport: Transport
        _self_namespace_ready: bool
        _subscriptions: dict[str, Subscription]
        _subscription_index: dict[tuple[str, str, str], str]
        _persisted: dict[str, str]
        _coalescers: dict[str, _Coalescer]
        _loop_guard: _LoopGuard | None
        _on_loop_suspected: Callable[[LoopSuspected], None] | None
        _resource_manager: ResourceManager | None
        _resource_manager_lock: threading.Lock

        @staticmethod
        def _dm_channel(user_a: str, user_b: str) -> str: ...

        @staticmethod
        def _directed_dm_channel(sender: str, recipient: str, session_id: str) -> str: ...

        def _restore_subscriptions(self) -> None: ...

        def namespace_create(self, name: str | None = ..., template: str = ...) -> Namespace: ...

        def namespace_list(self, template: str | None = ...) -> list[Namespace]: ...

        def namespace_get(self, name: str) -> Namespace: ...

        def namespace_delete(self, name: str) -> bool: ...

        def namespace_acl_get(self, name: str) -> list[ACLEntry]: ...

        def namespace_acl_add(self, name: str, user_id: str, permission: str = ...) -> ACLEntry: ...

        def namespace_acl_remove(self, name: str, user_id: str) -> bool: ...

        def _ensure_self_namespace(self) -> str: ...

        def _self_stream(self, stream: str) -> str: ...

        @staticmethod
        def _tag_filter(
            kind: str | None = ...,
            project: str | None = ...,
            task: str | None = ...,
            assignee: str | None = ...,
            reviewer: str | None = ...,
            schema_version: int | None = ...,
            msg_type: str | None = ...,
            thread_id: str | None = ...,
            intent: str | None = ...,
            include_own: bool = ...,
        ) -> dict | None: ...

        def _find_or_create_pull_subscription(
            self, stream: str, filter: dict | None
        ) -> Subscription: ...

        def _advance_subscription(self, subscription_id: str, cursor: str) -> None: ...

        def _persist_subscription_advance(self, subscription_id: str) -> bool: ...

        def _flush_subscription_advances(self) -> None: ...

        def _remember_messages(self, msgs: list[Message]) -> None: ...

        def channel_send(
            self,
            channel: str,
            content: str,
            msg_type: str = ...,
            metadata: dict | None = ...,
            parent_id: str | None = ...,
            intent: str | None = ...,
        ) -> str: ...

        def dm_send(
            self,
            to_user: str,
            content: str,
            *,
            session_id: str | None = ...,
            msg_type: str = ...,
            metadata: dict | None = ...,
        ) -> str: ...

        @staticmethod
        def _request_params(
            status: str, params: dict | None, params_ref: object | None
        ) -> dict | None: ...

        def _resource_reply_to(
            self,
            reply_to: object | None,
            *,
            hub: object | None,
            session_id: str | None,
            required: bool,
        ) -> str | None: ...

        def resource_manager(self) -> ResourceManager: ...

        def resource_request(
            self,
            channel: str,
            *,
            job_id: object,
            resource: object,
            params: dict | None = ...,
            params_ref: object | None = ...,
            hub: object | None = ...,
            session_id: str | None = ...,
            reply_to: object | None = ...,
            status: object = ...,
            correlation: object | None = ...,
            content: str | None = ...,
        ) -> str: ...

        def resource_request_dm(
            self,
            to_user: str,
            *,
            job_id: object,
            resource: object,
            params: dict | None = ...,
            params_ref: object | None = ...,
            session_id: str | None = ...,
            reply_to: object | None = ...,
            status: object = ...,
            correlation: object | None = ...,
            content: str | None = ...,
        ) -> str: ...

        def channel_read(
            self,
            channel: str,
            limit: int = ...,
            after: str | None = ...,
            order: Literal["oldest", "newest"] = ...,
            thread_id: str | None = ...,
            intent: str | None = ...,
            include_own: bool = ...,
            msg_type: str | None = ...,
        ) -> list[Message]: ...

        def channel_poll(
            self,
            channel: str,
            *,
            include_own: bool = ...,
            kind: str | None = ...,
            project: str | None = ...,
            task: str | None = ...,
            assignee: str | None = ...,
            reviewer: str | None = ...,
            schema_version: int | None = ...,
            msg_type: str | None = ...,
            thread_id: str | None = ...,
            intent: str | None = ...,
            limit: int = ...,
        ) -> list[Message]: ...

        def channel_poll_batch(
            self,
            channel: str,
            *,
            include_own: bool = ...,
            kind: str | None = ...,
            project: str | None = ...,
            task: str | None = ...,
            assignee: str | None = ...,
            reviewer: str | None = ...,
            schema_version: int | None = ...,
            msg_type: str | None = ...,
            thread_id: str | None = ...,
            intent: str | None = ...,
            limit: int = ...,
        ) -> PollBatch: ...

        def check_unread(self, *, include_own: bool = ...) -> dict[str, int]: ...

        def check_unread_report(self, *, include_own: bool = ...) -> UnreadReport: ...

        @overload
        def channel_list(self) -> list[str]: ...
        @overload
        def channel_list(self, *, detail: Literal[False]) -> list[str]: ...
        @overload
        def channel_list(self, *, detail: Literal[True]) -> list[dict]: ...

        def subscribe(
            self,
            channel: str,
            callback: Callable[[Message], None] | Callable[[list[Message]], None],
            on_error: Callable[[Message, Exception], None] | None = ...,
            *,
            include_own: bool = ...,
            coalesce_ms: int = ...,
        ) -> str: ...
