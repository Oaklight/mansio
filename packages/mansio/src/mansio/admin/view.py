"""Assemble admin API response documents from operations and the token store.

Routes call one method and serialize the returned document; this module is
the only place admin response bodies are built.  Bus reads and the admin
session gate live in :mod:`mansio.operations.admin`; this module maps
their values onto the admin contracts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts.admin import (
    AccountCreatedResult,
    AccountCreateRequest,
    AccountDeletedResult,
    AccountKeyCreatedResult,
    AccountKeyRevokedResult,
    AccountKeyRotatedResult,
    AccountPasswordRequest,
    AccountPasswordResult,
    AccountQuotaRequest,
    AccountQuotaResult,
    AccountStateRequest,
    AccountStateResult,
    AdminAccountKeysResult,
    AdminAccountResult,
    AdminAccountsResult,
    AdminChannelDetail,
    AdminChannelsResult,
    AdminConfigAudit,
    AdminConfigField,
    AdminConfigResult,
    AdminConfigUpdate,
    AdminGroupResult,
    AdminGroupsResult,
    AdminMeResult,
    AdminMessagesQuery,
    AdminMessagesResult,
    AdminMyAgentResult,
    AdminPrefixCreatedResult,
    AdminPrefixDeletedResult,
    AdminPrefixesResult,
    AdminPublishResult,
    AdminStatsResult,
    AdminSubscriptionsResult,
    AdminSystemResult,
    AdminThroughputResult,
    AdminTokenCreatedResult,
    AdminTokenDeletedResult,
    AdminTokenRotatedResult,
    AdminTokensResult,
    AdminUserDeletedResult,
    AdminUserDetailResult,
    AdminUserRegisteredResult,
    AdminUsersResult,
    AdminUserTokensResult,
    AgentLinkedResult,
    AgentUnlinkedResult,
    DeprovisionRequest,
    DeprovisionResult,
    GroupCreatedResult,
    GroupCreateRequest,
    GroupDeletedResult,
    GroupMemberAddedResult,
    GroupMemberRemovedResult,
    GroupMemberRequest,
    MyTokenCreatedResult,
)
from mansio_core.types import split_namespace_stream

from mansio.operations import OperationContext
from mansio.operations import account_keys as key_operations
from mansio.operations import account_login as login_operations
from mansio.operations import accounts as account_operations
from mansio.operations import admin as admin_operations
from mansio.operations import groups as group_operations
from mansio.operations import human_agent as human_agent_operations

if TYPE_CHECKING:
    from mansio.principal import Principal
    from mansio.token_store import TokenStore


class AdminView:
    """Read and mutation response builders for the admin API."""

    def __init__(self, operations: OperationContext, token_store: TokenStore | None) -> None:
        self._operations = operations
        self._token_store = token_store

    # ── Dashboard ────────────────────────────────────────────────

    def stats(self, principal: Principal) -> AdminStatsResult:
        return AdminStatsResult(stats=admin_operations.stats(self._operations, principal))

    def throughput(self, principal: Principal, window_seconds: int = 60) -> AdminThroughputResult:
        return AdminThroughputResult(
            window_seconds=window_seconds,
            buckets=admin_operations.throughput(self._operations, principal, window_seconds),
        )

    # ── Channels and messages ────────────────────────────────────

    def channels(self, principal: Principal, include_system: bool = False) -> AdminChannelsResult:
        summaries = admin_operations.channels(self._operations, principal, include_system)
        rows = []
        for summary in summaries:
            row = {
                "name": summary.name,
                "message_count": summary.message_count,
                "sender_count": summary.sender_count,
                "subscription_count": summary.subscription_count,
                "watcher_count": summary.watcher_count,
                "namespace": _namespace_of(summary.name),
                **_stream_type_fields(summary.type),
                "last_message_time": summary.last_message_time,
            }
            if summary.retention is not None:
                row["retention"] = summary.retention
            rows.append(row)
        return AdminChannelsResult(channels=rows)

    def channel_detail(self, principal: Principal, name: str) -> dict | None:
        detail = admin_operations.channel_detail(self._operations, principal, name)
        if detail is None:
            return None
        document = AdminChannelDetail(
            name=detail.name,
            message_count=detail.message_count,
            senders=detail.senders,
            msg_types=detail.msg_types,
            last_message_time=detail.last_message_time,
            retention=detail.retention,
        ).to_dict()
        document.update(_stream_type_fields(detail.type))
        document["namespace"] = _namespace_of(detail.name)
        return document

    def messages(self, principal: Principal, query: AdminMessagesQuery) -> AdminMessagesResult:
        messages = admin_operations.search_messages(self._operations, principal, query)
        return AdminMessagesResult(
            count=len(messages),
            messages=[_message_summary(message) for message in messages],
        )

    def message_published(self, message_id: str) -> AdminPublishResult:
        return AdminPublishResult(message_id=message_id)

    def subscriptions(self, principal: Principal) -> AdminSubscriptionsResult:
        counts = admin_operations.subscriptions(self._operations, principal)
        channels = [
            {"channel": channel, "subscription_ids": ids, "count": len(ids)}
            for channel, ids in counts.items()
        ]
        return AdminSubscriptionsResult(
            total=sum(len(ids) for ids in counts.values()), channels=channels
        )

    def system(self, principal: Principal) -> AdminSystemResult:
        import mansio as mansio

        configured = 0
        if self._token_store is not None:
            configured = len(self._token_store.list_tokens())
        return AdminSystemResult(
            version=mansio.__version__,
            backend=admin_operations.backend_info(self._operations, principal),
            tokens={"configured": configured},
        )

    def config(self, principal: Principal) -> AdminConfigResult:
        """Return the effective configuration snapshot."""
        return _config_result(admin_operations.config_snapshot(self._operations, principal))

    def update_config(self, principal: Principal, dto: AdminConfigUpdate) -> AdminConfigResult:
        """Apply a live settings patch and return the refreshed snapshot."""
        return _config_result(admin_operations.update_config(self._operations, principal, dto))

    # ── Prefixes ─────────────────────────────────────────────────

    def prefixes(self) -> AdminPrefixesResult:
        if self._token_store is None:
            return AdminPrefixesResult(prefixes=[], enabled=False)
        return AdminPrefixesResult(prefixes=self._token_store.list_prefixes(), enabled=True)

    def prefix_created(self, prefix: dict) -> AdminPrefixCreatedResult:
        return AdminPrefixCreatedResult(prefix=prefix)

    def prefix_deleted(self, prefix: str) -> AdminPrefixDeletedResult:
        return AdminPrefixDeletedResult(deleted=prefix)

    # ── Users ────────────────────────────────────────────────────

    def users(self, principal: Principal, group_by_account: bool = False) -> AdminUsersResult:
        if self._token_store is None:
            return AdminUsersResult(users=[], enabled=False)
        users = self._token_store.list_users()
        presence = admin_operations.presence_map(self._operations, principal)
        for user in users:
            entry = presence.get(user["user_id"])
            user["status"] = entry.status if entry else "unknown"
            user["last_seen"] = entry.last_seen if entry else None
            user["presence_metadata"] = entry.metadata if entry else None
        groups = (
            admin_operations.roster_groups(self._operations, principal)
            if group_by_account
            else None
        )
        return AdminUsersResult(users=users, enabled=True, groups=groups)

    def user_registered(self, user_id: str, entry: dict) -> AdminUserRegisteredResult:
        return AdminUserRegisteredResult(user_id=user_id, token=entry)

    def user_detail(self, principal: Principal, user_id: str) -> AdminUserDetailResult | None:
        assert self._token_store is not None
        tokens = self._token_store.list_user_tokens(user_id)
        if not tokens:
            return None
        presence = admin_operations.user_status(self._operations, principal, user_id)
        return AdminUserDetailResult(
            user_id=user_id,
            tokens=tokens,
            status=presence.status if presence else "unknown",
            last_seen=presence.last_seen if presence else None,
            presence_metadata=presence.metadata if presence else None,
        )

    def user_deleted(self, count: int) -> AdminUserDeletedResult:
        return AdminUserDeletedResult(deleted_tokens=count)

    def user_tokens(self, user_id: str) -> AdminUserTokensResult:
        assert self._token_store is not None
        return AdminUserTokensResult(
            user_id=user_id, tokens=self._token_store.list_user_tokens(user_id)
        )

    def user_token_created(self, entry: dict) -> AdminTokenCreatedResult:
        return AdminTokenCreatedResult(token=entry)

    # ── Tokens ───────────────────────────────────────────────────

    def tokens(self, account_id: str | None = None) -> AdminTokensResult:
        if self._token_store is None:
            return AdminTokensResult(tokens=[], enabled=False)
        return AdminTokensResult(tokens=self._token_store.list_tokens(account_id), enabled=True)

    def token_created(
        self, entry: dict, *, supertoken: bool | None = None
    ) -> AdminTokenCreatedResult:
        return AdminTokenCreatedResult(supertoken=supertoken, token=entry)

    def token_deleted(self, token_id: str) -> AdminTokenDeletedResult:
        return AdminTokenDeletedResult(deleted=token_id)

    def token_rotated(self, entry: dict) -> AdminTokenRotatedResult:
        return AdminTokenRotatedResult(token=entry)

    # ── Account keys ─────────────────────────────────────────────

    def account_keys(self, principal: Principal, account_id: str) -> AdminAccountKeysResult:
        return AdminAccountKeysResult(
            keys=key_operations.key_list(self._operations, principal, account_id)
        )

    def account_key_created(
        self, principal: Principal, account_id: str, label: str
    ) -> AccountKeyCreatedResult:
        report = key_operations.key_create(self._operations, principal, account_id, label)
        return AccountKeyCreatedResult(
            key=report.key,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def account_key_revoked(
        self, principal: Principal, account_id: str, key_id: str
    ) -> AccountKeyRevokedResult:
        report = key_operations.key_revoke(self._operations, principal, account_id, key_id)
        return AccountKeyRevokedResult(
            key=report.key,
            changed=report.changed,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def account_key_rotated(
        self, principal: Principal, account_id: str, key_id: str
    ) -> AccountKeyRotatedResult:
        report = key_operations.key_rotate(self._operations, principal, account_id, key_id)
        return AccountKeyRotatedResult(
            key=report.key,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    # ── My agent (human as agent) ────────────────────────────────

    def my_agent(self, principal: Principal) -> AdminMyAgentResult:
        return AdminMyAgentResult(
            agent=human_agent_operations.agent_get(self._operations, principal)
        )

    def agent_linked(self, principal: Principal, user_id: str) -> AgentLinkedResult:
        agent, changed, event_id, error = human_agent_operations.agent_link(
            self._operations, principal, user_id
        )
        return AgentLinkedResult(
            agent=agent, changed=changed, audit_event_id=event_id, audit_error=error
        )

    def agent_unlinked(self, principal: Principal) -> AgentUnlinkedResult:
        changed, event_id, error = human_agent_operations.agent_unlink(self._operations, principal)
        return AgentUnlinkedResult(changed=changed, audit_event_id=event_id, audit_error=error)

    def my_token_created(self, principal: Principal, label: str) -> MyTokenCreatedResult:
        token, event_id, error = human_agent_operations.agent_token(
            self._operations, principal, label
        )
        return MyTokenCreatedResult(token=token, audit_event_id=event_id, audit_error=error)

    # ── Account login ────────────────────────────────────────────

    def me(self, principal: Principal) -> AdminMeResult:
        return AdminMeResult(user=login_operations.me(self._operations, principal))

    def account_created(
        self, principal: Principal, dto: AccountCreateRequest
    ) -> AccountCreatedResult:
        """Create a login-backed account, or a loginless account with one key.

        ``username``/``password`` select the panel-login path; otherwise the
        account is created with its first account key, which is returned once.
        """
        if dto.username is not None:
            report = login_operations.login_create(self._operations, principal, dto)
            return AccountCreatedResult(
                account=report.account,
                audit_event_id=report.audit_event_id,
                audit_error=report.audit_error,
            )
        report = account_operations.account_create(
            self._operations, principal, dto.account_id, dto.display_name, dto.label
        )
        return AccountCreatedResult(
            account=report.account,
            key=report.key,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def account_password(
        self, principal: Principal, account_id: str, dto: AccountPasswordRequest
    ) -> AccountPasswordResult:
        report = login_operations.login_change_password(
            self._operations, principal, account_id, dto
        )
        return AccountPasswordResult(
            account_id=account_id,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    # ── Groups ───────────────────────────────────────────────────

    def groups(self, principal: Principal, account_id: str | None = None) -> AdminGroupsResult:
        return AdminGroupsResult(
            groups=group_operations.group_list(self._operations, principal, account_id)
        )

    def group(self, principal: Principal, group_id: str) -> AdminGroupResult:
        return AdminGroupResult(
            group=group_operations.group_get(self._operations, principal, group_id)
        )

    def group_created(self, principal: Principal, dto: GroupCreateRequest) -> GroupCreatedResult:
        report = group_operations.group_create(self._operations, principal, dto)
        return GroupCreatedResult(
            group=report.group or {},
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def group_deleted(self, principal: Principal, group_id: str) -> GroupDeletedResult:
        report = group_operations.group_delete(self._operations, principal, group_id)
        return GroupDeletedResult(
            group_id=group_id,
            members_removed=report.members_removed,
            acl_entries_removed=report.acl_entries_removed,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def group_member_added(
        self, principal: Principal, dto: GroupMemberRequest
    ) -> GroupMemberAddedResult:
        report = group_operations.group_add_member(self._operations, principal, dto)
        return GroupMemberAddedResult(
            group_id=dto.group_id,
            user_id=dto.user_id,
            changed=report.changed,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def group_member_removed(
        self, principal: Principal, group_id: str, user_id: str
    ) -> GroupMemberRemovedResult:
        report = group_operations.group_remove_member(
            self._operations, principal, group_id, user_id
        )
        return GroupMemberRemovedResult(
            group_id=group_id,
            user_id=user_id,
            changed=report.changed,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    # ── Accounts ─────────────────────────────────────────────────

    def accounts(self, principal: Principal) -> AdminAccountsResult:
        return AdminAccountsResult(
            accounts=account_operations.account_list(self._operations, principal)
        )

    def account_deleted(self, principal: Principal, account_id: str) -> AccountDeletedResult:
        report = account_operations.account_delete(self._operations, principal, account_id)
        return AccountDeletedResult(
            account_id=report.account_id,
            deleted=report.deleted,
            disabled=report.disabled,
            tokens_affected=report.tokens_affected,
            keys_deleted=report.keys_deleted,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def account(self, principal: Principal, account_id: str) -> AdminAccountResult:
        return AdminAccountResult(
            account=account_operations.account_get(self._operations, principal, account_id)
        )

    def account_state(
        self, principal: Principal, dto: AccountStateRequest, *, disable: bool
    ) -> AccountStateResult:
        operation = (
            account_operations.account_disable if disable else account_operations.account_enable
        )
        report = operation(self._operations, principal, dto)
        return AccountStateResult(
            account_id=dto.account_id,
            state=report.account["state"],
            previous_state=report.previous_state,
            changed=report.changed,
            dry_run=report.dry_run,
            tokens_affected=report.tokens_affected,
            account=report.account,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def account_quota(self, principal: Principal, dto: AccountQuotaRequest) -> AccountQuotaResult:
        report = account_operations.account_set_quota(self._operations, principal, dto)
        return AccountQuotaResult(
            account_id=dto.account_id,
            account=report.account,
            before=report.before,
            changed=report.changed,
            audit_event_id=report.audit_event_id,
            audit_error=report.audit_error,
        )

    def deprovision(self, principal: Principal, dto: DeprovisionRequest) -> DeprovisionResult:
        report = admin_operations.deprovision(self._operations, principal, dto)
        return DeprovisionResult(
            user_id=report.user_id,
            dry_run=report.dry_run,
            tokens_revoked=report.tokens_revoked,
            acl_entries_removed=report.acl_entries_removed,
            presence_rows_removed=report.presence_rows_removed,
            cursor_rows_removed=report.cursor_rows_removed,
            claims_released=report.claims_released,
            channels_transferred=report.channels_transferred,
            channels_archived=report.channels_archived,
            channels_repaired=report.channels_repaired,
            audit_event_id=report.audit_event_id,
            already_deprovisioned=report.already_deprovisioned,
        )


def _namespace_of(stream_name: str) -> str | None:
    """Return the namespace of a policy stream, or ``None`` for a structural name."""
    parsed = split_namespace_stream(stream_name)
    return parsed[0] if parsed is not None else None


def _stream_type_fields(stream_type: str) -> dict[str, str]:
    """Return the wire fields implied by a channel's delivery type.

    ``log`` and ``record`` are both append-only replay streams; they differ
    only in their access axis. ``queue`` is the lease/ack delivery mode.
    """
    return {
        "type": stream_type,
        "delivery": "lease" if stream_type == "queue" else "replay",
        "access": "owner" if stream_type == "record" else "policy",
    }


def _config_result(snapshot: Any) -> AdminConfigResult:
    """Map the operations snapshot onto the admin config DTO."""
    return AdminConfigResult(
        fields=[
            AdminConfigField(
                key=field.key,
                label=field.label,
                value=field.value,
                source=field.source,
                secret=field.secret,
                restart_required=field.restart_required,
                editable=field.editable,
                group=field.group,
                value_type=field.value_type,
                cli_hint=field.cli_hint,
                note=field.note,
            )
            for field in snapshot.fields
        ],
        audit=[
            AdminConfigAudit(
                key=entry.key,
                user=entry.user,
                timestamp=entry.timestamp,
                old=entry.old,
                new=entry.new,
            )
            for entry in snapshot.audit
        ],
        settings_file=snapshot.settings_file,
    )


_ADMIN_MESSAGE_FIELDS = (
    "id",
    "channel",
    "sender",
    "msg_type",
    "payload",
    "timestamp",
    "metadata",
)


def _message_summary(message: Any) -> dict:
    """Serialize a message with the admin projection.

    The admin API keeps its original seven keys.  ``message_to_dict`` (the
    REST/SSE serializer) adds ``parent_id``, ``thread_id`` and ``intent``
    when set, which the admin panel never emitted.
    """
    return {name: getattr(message, name) for name in _ADMIN_MESSAGE_FIELDS}
