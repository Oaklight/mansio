"""Channel authorization policy shared by adapters.

These rules are structural: they follow from the channel name and the
metadata stored by a ``ChannelStore`` backend, not from HTTP details.
An adapter authenticates the caller first; this module decides whether the
authenticated ``user_id`` may perform a verb on a channel.  Supertokens and
no-auth mode bypass these checks at the adapter, because they have no
``user_id`` to evaluate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from mansio_core.types import (
    is_valid_session_id,
    is_valid_user_id,
    normalize_required,
    permission_allows,
    split_namespace_stream,
)

if TYPE_CHECKING:
    from mansio_core.types import ChannelMeta, Message

    from mansio.bus import Bus

PRIVATE_CHANNEL_PREFIXES: tuple[str, ...] = ()
DM_PREFIX = "dm:"
ARCHIVE_OWNER = "_system:archive"
DM_NAME_EXPECTED = (
    "Invalid dm channel name; expected 'dm:<user_a>:<user_b>' or "
    "'dm:<user_a>:<user_b>:<session>' with valid user ids"
)


def _dm_parts(channel: str) -> tuple[str, str, str | None] | None:
    """Split a DM name into its two participants and optional target session."""
    if not channel.startswith(DM_PREFIX):
        return None
    parts = channel.split(":")
    if len(parts) not in (3, 4):
        return None
    _, first, second = parts[:3]
    if not is_valid_user_id(first) or not is_valid_user_id(second):
        return None
    target_session = parts[3] if len(parts) == 4 else None
    if target_session is not None and not is_valid_session_id(target_session):
        return None
    return first, second, target_session


def dm_participants(channel: str) -> tuple[str, str] | None:
    """Return the two participants of a well-formed DM channel.

    A DM channel name is ``dm:<a>:<b>`` (user-level, both participants may
    read it) or ``dm:<a>:<b>:<session>`` (directed to session *session* of
    user *b*).  Any other name that starts with ``dm:`` is malformed and
    returns ``None``.

    The participant slots use the same rule as token creation
    (:func:`mansio_core.types.is_valid_user_id`): 3-64 characters, lowercase
    alphanumerics and hyphens, starting and ending with an alphanumeric.
    The optional session slot uses
    :func:`mansio_core.types.is_valid_session_id`.

    This is the single parser for DM names.  Callers that must reject a
    malformed name on input use :func:`dm_channel_error`; authorization
    predicates use this function and treat ``None`` as "no participants".
    """
    parsed = _dm_parts(channel)
    if parsed is None:
        return None
    return parsed[0], parsed[1]


def dm_target_session(channel: str) -> str | None:
    """Return the session a DM is directed at, or ``None`` for a user-level DM.

    The optional fourth segment belongs to the **second** participant; the
    first participant is the sender side.  A malformed name also returns
    ``None``; input paths reject those before publishing or reading.
    """
    parsed = _dm_parts(channel)
    return None if parsed is None else parsed[2]


def dm_channel_error(channel: str) -> str | None:
    """Return a client error message for a malformed ``dm:`` channel name.

    Returns ``None`` for well-formed DM names and for names that do not use
    the ``dm:`` prefix at all.
    """
    if channel.startswith(DM_PREFIX) and dm_participants(channel) is None:
        return DM_NAME_EXPECTED
    return None


def is_private_channel(channel: str) -> bool:
    """Return True if *channel* is a DM.

    Policy streams (including ``self`` record streams) are private by
    namespace and stream type, not by a name prefix; their access rule is
    decided from channel metadata.

    Any name starting with ``dm:`` is private, including a malformed one.
    The input paths reject malformed names, but a row that already exists
    (or a caller that does not go through those paths) must not become
    public: no scoped token is a member, so only the sender is involved.
    """
    return channel.startswith(DM_PREFIX)


def is_channel_member(user_id: str, channel: str) -> bool:
    """Check if *user_id* is a participant of a DM channel.

    - ``dm:<A>:<B>`` → exactly A and B
    """
    if channel.startswith(DM_PREFIX):
        participants = dm_participants(channel)
        return participants is not None and user_id in participants
    return False


def dm_reader_allowed(user_id: str, channel: str, session_id: str | None) -> bool:
    """Check whether a reader may see a DM channel's messages.

    A user-level DM (``dm:<a>:<b>``) is readable by either participant.
    In a directed DM (``dm:<a>:<b>:<s>``) the first participant is the
    sender side and may read with any session; the second participant is
    the target and may read only when its request carries session *s*.
    """
    participants = dm_participants(channel)
    if participants is None:
        return False
    first, second = participants
    if user_id == first:
        return True
    if user_id != second:
        return False
    target = dm_target_session(channel)
    return target is None or session_id == target


def user_involved(
    user_id: str, channel: str, sender: str, *, session_id: str | None = None
) -> bool:
    """Check if an agent may see a message (public channel, sender, member).

    *session_id* narrows a directed DM: the target participant sees the
    channel only from the session it is directed at.  Existing callers that
    pass no session keep the user-level behavior.
    """
    if not is_private_channel(channel):
        return True
    if sender == user_id:
        return True
    if channel.startswith(DM_PREFIX):
        return dm_reader_allowed(user_id, channel, session_id)
    return is_channel_member(user_id, channel)


def access_allowed(
    owner: str | None,
    visibility: str | None,
    permission: str | None,
    user_id: str,
    required: str = "read",
) -> bool:
    """Decide a stored-channel access question.

    This is the single copy of the channel-store rule: backends fetch the
    rows, this function decides.  ``owner is None`` means the channel has no
    metadata row, which every backend treats as public.

    Args:
        owner: Stored channel owner, or ``None`` for an unregistered channel.
        visibility: Stored visibility (``"public"`` or ``"private"``), or
            ``None`` when the channel is unregistered.
        permission: The caller's stored permission preset/verb on the
            channel, or ``None`` when there is no ACL entry.
        user_id: Agent whose access is being decided.
        required: Verb needed (legacy ``write``/``admin`` are mapped to
            ``publish``/``manage`` by :func:`permission_allows`).

    Returns:
        True if access is granted.
    """
    if owner is None:
        return True
    if owner == ARCHIVE_OWNER and normalize_required(required) == "publish":
        return False
    if owner == user_id:
        return True
    if visibility == "public" and normalize_required(required) in ("read", "publish"):
        return True
    return permission is not None and permission_allows(permission, required)


def broadcast_write_allowed(bus: Bus | None, channel: str, user_id: str) -> bool:
    """Return True if *user_id* may write to broadcast channel *channel*.

    The channel owner (its first publisher) and agents holding an entry
    that grants ``publish`` may post.  A channel that does not exist yet is
    created for the first publisher by ``Bus.ensure_channel()``, whose
    create step is atomic, so two concurrent first publishers cannot both
    win ownership.  Backends without ``ChannelStore`` keep the old
    supertoken-only rule.
    """
    if bus is None:
        return False
    try:
        meta = bus.ensure_channel(channel, owner=user_id)
    except NotImplementedError:
        return False
    if meta.owner == ARCHIVE_OWNER:
        return False
    if meta.owner == user_id:
        return True
    # Group-expanded ACL scan, never ``access_allowed``/``check_access``:
    # broadcast channels are public, and the public shortcut would grant
    # ``publish`` to every user.
    return any(
        permission_allows(permission, "publish")
        for permission in bus.get_effective_permissions(channel, user_id)
    )


def _system_channel_denial(
    user_id: str,
    channel: str,
    msg_type: str,
    session_id: str | None,
) -> str | None:
    """Decide a scoped write to the ``_system:`` namespace.

    The legacy ``_system:cursors:*`` channels are closed permanently; stream
    positions live in subscriptions. The legacy presence log
    ``_system:agents`` is retired and read-only as well. Privileged
    principals bypass this helper entirely.
    """
    del user_id, msg_type, session_id
    if channel == "_system:agents":
        return (
            "Channel '_system:agents' is retired and read-only; "
            "write presence through /v1/presence/heartbeat"
        )
    return f"Channel '{channel}' is reserved for system use"


def _system_read_allowed(user_id: str, channel: str) -> bool:
    """Return True if *user_id* may read system channel *channel*.

    One system namespace is user state: a scoped caller may read its own
    ``_system:notifications:<user>`` channel. Legacy cursor channels, the
    retired presence log ``_system:agents`` and every other system channel
    stay closed to scoped callers; privileged principals bypass
    authorization entirely and never reach this helper.
    """
    return channel == f"_system:notifications:{user_id}"


def _directed_dm_denial(user_id: str, channel: str, session_id: str | None) -> str | None:
    """Deny a target-session participant writing outside its session."""
    target = dm_target_session(channel) if channel.startswith(DM_PREFIX) else None
    if target is None:
        return None
    participants = dm_participants(channel)
    if participants is not None and user_id == participants[1] and session_id != target:
        return f"Channel '{channel}' is directed to session '{target}'"
    return None


class ChannelAuthorizer:
    """Structural authorization policy for one Bus."""

    def __init__(self, bus: Bus) -> None:
        self._bus = bus

    def _check_access(self, user_id: str, channel: str, verb: str) -> bool:
        """Ask the channel store whether *user_id* holds *verb* on *channel*.

        A namespace-scoped stream falls back to the namespace ACL when its
        own channel ACL does not grant the verb. Backends without
        ``ChannelStore`` have no owner, visibility, or ACL rows, so every
        channel is public there; the ``NotImplementedError`` guard keeps that
        behavior if a store-backed method surfaces the same error.
        """
        try:
            if self._bus.check_access(channel, user_id, verb):
                return True
            meta = self._bus.get_channel_meta(channel)
            if meta is None or meta.namespace is None:
                return False
            return self._bus.check_namespace_access(meta.namespace, user_id, verb)
        except NotImplementedError:
            return True

    def _channel_meta(self, channel: str) -> ChannelMeta | None:
        """Return channel metadata, or ``None`` when the backend has none."""
        try:
            return self._bus.get_channel_meta(channel)
        except NotImplementedError:
            return None

    # ── publish ──────────────────────────────────────────────

    def publish_denial(
        self,
        user_id: str,
        channel: str,
        msg_type: str = "",
        *,
        session_id: str | None = None,
    ) -> str | None:
        """Return a denial message if *user_id* may not publish, else None.

        *session_id* enforces the target-session rule of a directed DM.
        A ``record`` stream is owner-only: ACL entries cannot widen it. A
        ``log`` stream uses the namespace, visibility and ACL rules. The
        retired ``_system:agents`` log is always denied.
        """
        if channel.startswith("_system:"):
            return _system_channel_denial(user_id, channel, msg_type, session_id)

        if channel.startswith("broadcast:"):
            if broadcast_write_allowed(self._bus, channel, user_id):
                return None
            return (
                f"Channel '{channel}' is reserved for the channel owner "
                "and agents granted write access"
            )

        meta = self._channel_meta(channel)
        if meta is None and split_namespace_stream(channel) is not None:
            return (
                f"Stream '{channel}' does not exist; create it in its namespace before publishing"
            )

        if is_private_channel(channel):
            if meta is not None and meta.owner == ARCHIVE_OWNER:
                return f"Channel '{channel}' is archived and read-only"
            if is_channel_member(user_id, channel):
                return _directed_dm_denial(user_id, channel, session_id)
            return f"Channel '{channel}' is private"

        if meta is not None and meta.type == "record" and meta.owner != user_id:
            return f"Channel '{channel}' is a record stream owned by '{meta.owner}'"

        # Plain and registered-prefix channels: owner, visibility, and ACL
        # live in the channel store, so the structural rules alone cannot
        # decide.  This is where visibility="private" is enforced.
        if not self._check_access(user_id, channel, "publish"):
            return f"Token for '{user_id}' cannot publish to channel '{channel}'"

        return None

    def can_publish(
        self, user_id: str, channel: str, msg_type: str = "", *, session_id: str | None = None
    ) -> bool:
        """True if *user_id* may publish *msg_type* to *channel*."""
        return self.publish_denial(user_id, channel, msg_type, session_id=session_id) is None

    # ── create ───────────────────────────────────────────────

    def create_denial(self, user_id: str, channel: str) -> str | None:
        """Return a denial message if *user_id* may not create *channel*'s row.

        Applies the structural rules of the private namespaces, the same way
        :meth:`publish_denial` does: a ``dm:`` name is allowed only for one
        of the two participants. ``_system:`` names are reserved for
        supertokens and no-auth callers, which never reach this method.

        A ``broadcast:`` topic is reserved for its first publisher: a scoped
        token claims ownership by publishing, which auto-creates the row, so
        creating one directly is denied.  A supertoken or no-auth caller may
        pre-create a topic and set its owner explicitly.

        Every policy stream must be ``<namespace>/<stream>``. A plain name is
        denied: there is no implicit namespace. Creating a stream in an
        existing namespace requires the namespace owner or ``manage``.
        """
        if channel.startswith("_system:"):
            return f"Channel '{channel}' is reserved for system use"

        if channel.startswith("broadcast:"):
            return f"Channel '{channel}' is reserved for its first publisher"

        if is_private_channel(channel):
            if not is_channel_member(user_id, channel):
                return f"Channel '{channel}' is private"
            return None

        parsed = split_namespace_stream(channel)
        if parsed is None:
            return (
                f"Channel '{channel}' is not namespaced; create streams as '<namespace>/<stream>'"
            )
        namespace, _stream = parsed
        try:
            ns = self._bus.get_namespace(namespace)
        except NotImplementedError:
            return "Namespaces are not supported by this backend"
        if ns is None:
            return f"Namespace '{namespace}' does not exist"
        if user_id != ns.owner and not self._bus.check_namespace_access(
            namespace, user_id, "manage"
        ):
            return f"Token for '{user_id}' cannot create streams in namespace '{namespace}'"

        return None

    def can_create_channel(self, user_id: str, channel: str) -> bool:
        """True if *user_id* may create *channel*'s metadata row."""
        return self.create_denial(user_id, channel) is None

    # ── claim ────────────────────────────────────────────────

    def claim_denial(self, user_id: str, channel: str) -> str | None:
        """Return a denial message if *user_id* may not claim from *channel*.

        Claiming takes work out of a queue, so the publish rule applies.
        One exception: a ``broadcast:`` channel that does not exist yet is
        denied instead of being auto-created.  ``publish_denial`` creates it
        for the first publisher (``broadcast_write_allowed``), and an
        attempted claim must not make the caller the channel owner.
        """
        if channel.startswith("broadcast:"):
            try:
                exists = self._bus.get_channel_meta(channel) is not None
            except NotImplementedError:
                exists = False
            if not exists:
                return (
                    f"Channel '{channel}' is reserved for the channel owner "
                    "and agents granted write access"
                )
        return self.publish_denial(user_id, channel)

    # ── read ─────────────────────────────────────────────────

    def can_read(self, user_id: str, channel: str, *, session_id: str | None = None) -> bool:
        """True if *user_id* may read *channel*.

        ``_system:`` names are user state and never fall through to the
        channel store: only the caller's own notification channel is
        readable. Private-prefix and ``dm:`` channels are decided by name.
        In a directed DM the target participant needs the matching
        *session_id*. A ``record`` stream is owner-only; ACL entries cannot
        widen it. A ``log`` stream consults the channel store, which enforces
        ``visibility`` and ACL entries.
        """
        if channel.startswith("_system:"):
            return _system_read_allowed(user_id, channel)
        if is_private_channel(channel):
            if channel.startswith(DM_PREFIX):
                return dm_reader_allowed(user_id, channel, session_id)
            return is_channel_member(user_id, channel)
        meta = self._channel_meta(channel)
        if meta is not None and meta.type == "record":
            return meta.owner == user_id
        return self._check_access(user_id, channel, "read")

    def can_view_message(
        self, user_id: str, channel: str, sender: str, *, session_id: str | None = None
    ) -> bool:
        """True if *user_id* may see a message in *channel* from *sender*."""
        return user_involved(user_id, channel, sender, session_id=session_id)

    def can_list_channel(
        self, user_id: str, channel: str, *, session_id: str | None = None
    ) -> bool:
        """True if *channel* appears in *user_id*'s channel listing."""
        return self.can_list_channels(user_id, [channel], session_id=session_id)[channel]

    def can_list_channels(
        self,
        user_id: str,
        channels: Sequence[str],
        *,
        session_id: str | None = None,
    ) -> dict[str, bool]:
        """Batch form of :meth:`can_list_channel`.

        Private-prefix and ``dm:`` names are decided by :meth:`can_read`, so
        a directed DM follows the same target-session rule as reading it:
        the target session sees the channel, the target's other sessions and
        a sessionless client do not, and the sender side sees it from any
        session. ``_system:`` names are routed through :meth:`can_read` too,
        so a listing never reveals another user's notification channel or
        the legacy presence log. A ``record`` stream appears only for its
        owner. Every other name is resolved in one
        ``Bus.check_access_many`` call, so listing a channel set costs a
        fixed number of backend round trips instead of one per channel; a
        stream denied there falls back once to its namespace ACL.

        Args:
            user_id: Agent whose listing is being filtered.
            channels: Channel names to decide.
            session_id: Caller's runtime session, when the request carries
                one.  It narrows a directed DM exactly as it does for reads.

        Returns:
            Mapping of channel name to the answer
            :meth:`can_list_channel` would give for that name.
        """
        result: dict[str, bool] = {}
        public: list[str] = []
        for channel in channels:
            if is_private_channel(channel) or channel.startswith("_system:"):
                result[channel] = self.can_read(user_id, channel, session_id=session_id)
            else:
                public.append(channel)
        if public:
            try:
                result.update(self._bus.check_access_many(public, user_id, "read"))
            except NotImplementedError:
                result.update({channel: True for channel in public})
            for channel in public:
                if result.get(channel):
                    continue
                meta = self._channel_meta(channel)
                if meta is None or meta.namespace is None or meta.type == "record":
                    continue
                result[channel] = self._bus.check_namespace_access(meta.namespace, user_id, "read")
        return result

    # ── delete ───────────────────────────────────────────────

    def delete_channel_denial(self, user_id: str, channel: str) -> str | None:
        """Return a denial message if *user_id* may not delete, else None.

        Name-private channels keep their membership rule and ``_system:*``
        stays closed.  Plain and registered-prefix channels need a stored
        row and the ``delete`` verb on it: that is the owner, or an ACL entry
        granting ``delete`` (the ``owner`` preset includes it; ``manage``
        alone controls the ACL, not deletion).  An unregistered channel has
        no owner and stays under the shared-channel denial.  ``broadcast:*``
        keeps its own rule and is not part of this path.
        """
        if channel.startswith("_system:"):
            return (
                f"Channel '{channel}' is a system channel; "
                "only admin tokens can delete system channels"
            )
        if is_private_channel(channel):
            if not is_channel_member(user_id, channel):
                return f"Token for '{user_id}' cannot delete channel '{channel}'"
            return None
        if channel.startswith("broadcast:"):
            return "Scoped tokens cannot delete shared channels"
        try:
            meta = self._bus.get_channel_meta(channel)
            registered = meta is not None
        except NotImplementedError:
            meta = None
            registered = False
        if meta is not None and meta.type == "record" and meta.owner != user_id:
            return f"Channel '{channel}' is a record stream owned by '{meta.owner}'"
        if registered and self._check_access(user_id, channel, "delete"):
            return None
        return "Scoped tokens cannot delete shared channels"

    def can_delete_channel(self, user_id: str, channel: str) -> bool:
        """True if *user_id* may delete *channel*."""
        return self.delete_channel_denial(user_id, channel) is None

    def can_delete_message(self, user_id: str, message: Message | None) -> bool:
        """True if *user_id* may delete *message* (sender only, as before)."""
        return message is not None and message.sender == user_id

    # ── ACL management ───────────────────────────────────────

    def can_manage_acl(self, user_id: str, channel: str) -> bool:
        """True if *user_id* holds the ``manage`` verb on *channel*."""
        meta = self._channel_meta(channel)
        if meta is not None and meta.type == "record":
            return meta.owner == user_id
        return self._check_access(user_id, channel, "manage")
