"""File tool surface: workspace JSONL inboxes with a bus bridge.

This module uses only the standard library. The bridge talks to any object
that provides ``channel_send`` and ``channel_poll`` (normally ``MansioClient``),
so it stays independent of the client and transport implementations.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # pragma: no cover - one of the two branches exists on every platform
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()

INBOX_NAME = "inbox.jsonl"
OUTBOX_NAME = "outbox.jsonl"
FILE_ID_KEY = "mansio_file_id"
FILE_SESSION_KEY = "mansio_file_session"


class FileRecordError(ValueError):
    """A JSONL record has an unexpected shape."""


@dataclass(frozen=True)
class FileMessage:
    """One record in a workspace inbox or outbox.

    ``id`` is the dedupe key on both sides of the bridge. ``bridged`` marks an
    outbox record that has been published, so replay does not publish it again.
    """

    id: str
    channel: str
    sender: str = ""
    content: str = ""
    session_id: str = ""
    tier: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    bridged: bool = False
    bus_id: str | None = None

    def to_record(self) -> dict[str, Any]:
        """Return the JSONL record for this message."""
        record: dict[str, Any] = {
            "id": self.id,
            "channel": self.channel,
            "sender": self.sender,
            "content": self.content,
            "session_id": self.session_id,
        }
        if self.tier:
            record["tier"] = self.tier
        if self.metadata:
            record["metadata"] = self.metadata
        if self.bridged:
            record["bridged"] = True
        if self.bus_id is not None:
            record["bus_id"] = self.bus_id
        return record

    @classmethod
    def from_record(cls, record: object) -> FileMessage:
        """Parse one JSONL record.

        Raises:
            FileRecordError: If the record is not an object or lacks an id.
        """
        if not isinstance(record, dict):
            raise FileRecordError("record must be a JSON object")
        message_id = record.get("id")
        if not isinstance(message_id, str) or not message_id:
            raise FileRecordError("record id must be a non-empty string")
        channel = record.get("channel", "")
        metadata = record.get("metadata")
        return cls(
            id=message_id,
            channel=channel if isinstance(channel, str) else str(channel),
            sender=str(record.get("sender", "")),
            content=str(record.get("content", "")),
            session_id=str(record.get("session_id", "")),
            tier=str(record.get("tier", "")),
            metadata=metadata if isinstance(metadata, dict) else {},
            bridged=bool(record.get("bridged", False)),
            bus_id=record.get("bus_id") if isinstance(record.get("bus_id"), str) else None,
        )


@dataclass(frozen=True)
class BridgeResult:
    """Counts for one bridge cycle."""

    published: int = 0
    received: int = 0


def paths(workspace: Path | str) -> tuple[Path, Path]:
    """Return the ``(inbox, outbox)`` paths for a workspace."""
    root = Path(workspace) / ".mansio"
    return root / INBOX_NAME, root / OUTBOX_NAME


def _thread_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _locked(path: Path, *, exclusive: bool) -> Iterator[int]:
    """Yield a file descriptor holding a shared or exclusive record lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fallback = None
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        else:  # pragma: no cover - POSIX is the tested path
            fallback = _thread_lock(path)
            fallback.acquire()
        yield fd
    finally:
        if fallback is not None:  # pragma: no cover
            fallback.release()
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_text(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8")


def _records(fd: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in _read_text(fd).splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FileRecordError(f"invalid JSONL line: {exc}") from exc
        records.append(parsed)
    return records


def _write_records(fd: int, records: Iterable[dict[str, Any]]) -> None:
    text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, text.encode("utf-8"))
    os.fsync(fd)


def append(path: Path | str, message: FileMessage) -> bool:
    """Append one message unless its id is already present.

    Returns:
        ``True`` when the record was written, ``False`` on a duplicate id.
    """
    target = Path(path)
    with _locked(target, exclusive=True) as fd:
        records = _records(fd)
        if any(record.get("id") == message.id for record in records):
            return False
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, (json.dumps(message.to_record(), ensure_ascii=False) + "\n").encode("utf-8"))
        os.fsync(fd)
        return True


def read(path: Path | str) -> list[FileMessage]:
    """Read all records from one JSONL file."""
    with _locked(Path(path), exclusive=False) as fd:
        return [FileMessage.from_record(record) for record in _records(fd)]


def pending(path: Path | str) -> list[FileMessage]:
    """Return outbox records that have not been published yet."""
    return [message for message in read(path) if not message.bridged]


def mark_bridged(path: Path | str, message_id: str, *, bus_id: str | None = None) -> bool:
    """Mark one outbox record as published, under the same exclusive lock.

    Returns:
        ``True`` when a matching record was updated.
    """
    target = Path(path)
    with _locked(target, exclusive=True) as fd:
        records = _records(fd)
        changed = False
        for record in records:
            if record.get("id") == message_id:
                record["bridged"] = True
                if bus_id is not None:
                    record["bus_id"] = bus_id
                changed = True
        if changed:
            _write_records(fd, records)
        return changed


def _content_of(message: object) -> str:
    payload = getattr(message, "payload", "")
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "text", "body"):
            if key in payload:
                return str(payload[key])
    return json.dumps(payload, ensure_ascii=False)


def bridge_once(
    client: Any,
    workspace: Path | str,
    *,
    channels: Iterable[str] | None = None,
) -> BridgeResult:
    """Run one outbox-to-bus and bus-to-inbox sync cycle.

    Outbox records are published with their file id in message metadata and
    marked as bridged, so a replay cannot republish them. Bus messages are
    written into the inbox keyed by bus message id, so a repeated poll cannot
    duplicate them. ``channels=None`` polls every visible non-system stream;
    there is no implicit channel name.
    """
    inbox, outbox = paths(workspace)
    if channels is None:
        channels = [
            channel
            for channel in client.channel_list(include_system=False)
            if isinstance(channel, str)
        ]
    published = 0
    for message in pending(outbox):
        metadata = dict(message.metadata)
        metadata[FILE_ID_KEY] = message.id
        if message.session_id:
            metadata[FILE_SESSION_KEY] = message.session_id
        bus_id = client.channel_send(
            message.channel,
            message.content,
            metadata=metadata,
        )
        mark_bridged(outbox, message.id, bus_id=str(bus_id))
        published += 1

    received = 0
    for channel in channels:
        for message in client.channel_poll(channel):
            record = FileMessage(
                id=str(message.id),
                channel=str(getattr(message, "channel", channel)),
                sender=str(getattr(message, "sender", "")),
                content=_content_of(message),
                session_id=str(getattr(message, "session_id", "") or ""),
                tier=str(getattr(message, "tier", "") or ""),
                metadata=getattr(message, "metadata", None) or {},
            )
            if append(inbox, record):
                received += 1
    return BridgeResult(published=published, received=received)


def bridge_loop(
    client: Any,
    workspace: Path | str,
    *,
    channels: Iterable[str] | None = None,
    interval: float = 1.0,
    timeout: float = 0.0,
    once: bool = False,
    stop: threading.Event | None = None,
    on_cycle: Callable[[BridgeResult], None] | None = None,
) -> BridgeResult:
    """Run :func:`bridge_once` until ``once``, *timeout* or *stop* ends it.

    The last cycle's counts are returned; messages stay in the JSONL files
    after the loop exits, so a later loop can resume without losing them.
    ``channels=None`` polls every visible non-system stream.
    """
    deadline = None if timeout <= 0 else time.monotonic() + timeout
    result = BridgeResult()
    while True:
        result = bridge_once(client, workspace, channels=channels)
        if on_cycle is not None:
            on_cycle(result)
        if once or (stop is not None and stop.is_set()):
            break
        if deadline is not None and time.monotonic() >= deadline:
            break
        if stop is not None:
            stop.wait(interval)
        else:
            time.sleep(interval)
    return result
