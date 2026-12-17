"""Opt-in wake acceptance probe with append-only evidence.

A probe records one evidence row per attempt.  The default dry run performs
no live wake and invokes neither the driver nor the acknowledgement waiter.
A live run calls the driver once, waits for an acknowledgement once, and
never replays a side effect.  An enqueue ACK alone is not proof of a wake;
only an echo or ``turn/completed`` acknowledgement can produce ``passed``.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import wake
from .wake_drivers import get_driver

Clock = Callable[[], datetime | str]
EVIDENCE_NAME = "evidence.jsonl"
_ACK_ECHO = "echo"
_ACK_TURN = "turn/completed"
_FIELDS = (
    "runtime",
    "test_name",
    "date",
    "outcome",
    "route",
    "driver",
    "ack_source",
    "detail",
)


@runtime_checkable
class AckWaiter(Protocol):
    """One host-specific source of wake completion evidence."""

    def wait(self, session_id: str, timeout: float) -> str | None:
        """Wait once for an ack and return its token, or ``None`` on timeout.

        Args:
            session_id: Runtime session that should start a turn.
            timeout: Maximum number of seconds to wait.

        Returns:
            An ack string, or ``None`` when no ack arrived.
        """
        ...


@dataclass(frozen=True)
class ProbeEvidence:
    """One row of the wake acceptance matrix.

    Attributes:
        runtime: Runtime id under test.
        test_name: Deterministic probe name derived from the runtime.
        date: UTC ISO-8601 timestamp from the injected clock.
        outcome: ``passed``, ``failed``, or ``skipped``.
        route: Path chosen by :func:`mansio_client.agent.wake.route`.
        driver: Driver name used for the attempt, or its registry fallback.
        ack_source: ``echo``, ``turn/completed``, or ``none``.
        detail: Short human-readable context for the outcome.
    """

    runtime: str
    test_name: str
    date: str
    outcome: str
    route: str
    driver: str
    ack_source: str
    detail: str

    def to_record(self) -> dict[str, str]:
        """Return the JSON-compatible record written to the evidence log."""
        return {name: _text(getattr(self, name)) for name in _FIELDS}

    @classmethod
    def from_record(cls, record: object) -> ProbeEvidence | None:
        """Build evidence from a parsed JSONL record.

        Args:
            record: Decoded JSON value for one line.

        Returns:
            Parsed evidence, or ``None`` when the line is not an evidence row.
        """
        if not isinstance(record, dict):
            return None
        values = {name: _text(record.get(name)) for name in _FIELDS}
        if not values["runtime"] or not values["outcome"]:
            return None
        return cls(**values)


def _text(value: object) -> str:
    """Return *value* as text, using an empty string for ``None``."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _date(now: Clock | datetime | str | None) -> str:
    """Return a UTC ISO-8601 timestamp from an injected clock."""
    if isinstance(now, datetime):
        value: datetime | str = now
    elif isinstance(now, str):
        value = now
    elif now is None:
        value = datetime.now(timezone.utc)
    else:
        value = now()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return _text(value)


def _default_dir() -> Path:
    """Return the evidence directory from the environment or XDG state."""
    configured = os.environ.get("MANSIO_WAKE_PROBE_DIR")
    if configured and configured.strip():
        return Path(configured.strip()).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg and xdg.strip():
        return Path(xdg.strip()).expanduser() / "mansio" / "wake-probe"
    return Path.home() / ".local" / "state" / "mansio" / "wake-probe"


def evidence_path(path: Path | str | None = None) -> Path:
    """Resolve a file path or a directory argument to the JSONL evidence file.

    Args:
        path: Explicit JSONL file or directory.  When omitted, use
            ``MANSIO_WAKE_PROBE_DIR`` or
            ``XDG_STATE_HOME/mansio/wake-probe/evidence.jsonl``.

    Returns:
        The path ``append_evidence`` writes to.
    """
    if path is None:
        return _default_dir() / EVIDENCE_NAME
    candidate = Path(path).expanduser()
    if candidate.suffix.lower() == ".jsonl":
        return candidate
    return candidate / EVIDENCE_NAME


_target = evidence_path


def append_evidence(evidence: ProbeEvidence, *, path: Path | str | None = None) -> Path:
    """Append one evidence record as 0600 JSONL.

    Args:
        evidence: Row to append.
        path: Explicit JSONL file or directory.  When omitted, use
            ``MANSIO_WAKE_PROBE_DIR`` or
            ``XDG_STATE_HOME/mansio/wake-probe/evidence.jsonl``.

    Returns:
        The path written to.
    """
    target = _target(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(evidence.to_record(), ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.chmod(target, 0o600)
        payload = line.encode("utf-8")
        while payload:
            payload = payload[os.write(fd, payload) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    return target


def read_evidence(path: Path | str) -> list[ProbeEvidence]:
    """Read evidence rows, skipping blank, malformed, or unrelated lines.

    Args:
        path: JSONL file, or a directory holding ``evidence.jsonl``.

    Returns:
        Parsed rows in file order.  An unreadable file yields an empty list.
    """
    try:
        text = _target(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    rows: list[ProbeEvidence] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            decoded = json.loads(line)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        evidence = ProbeEvidence.from_record(decoded)
        if evidence is not None:
            rows.append(evidence)
    return rows


def _tier(tier: object, manifest: object) -> str:
    """Resolve a requested tier, defaulting to the manifest's strongest."""
    if tier is None:
        supported = getattr(manifest, "tier_support", ()) or ()
        for candidate in ("steer", "aside", "nextTurn"):
            if candidate in supported:
                return candidate
        return "nextTurn"
    return _text(getattr(tier, "value", tier))


def _driver_name(driver: object, runtime: str, manifest: object) -> str:
    """Return the name to record for an injected or registered driver."""
    if driver is not None:
        name = getattr(driver, "name", None)
        if isinstance(name, str) and name:
            return name
    declared = getattr(manifest, "wake_driver", None)
    return _text(declared) or runtime


def _call_driver(
    driver: object,
    text: str,
    *,
    session_id: str,
    tier: str,
    workspace: Path | None,
) -> object:
    """Call ``driver.wake`` once with only the keyword arguments it accepts."""
    method = getattr(driver, "wake", None)
    if not callable(method):
        raise TypeError("driver has no wake() method")
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        parameters = None
    accepts_kwargs = parameters is not None and any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    kwargs: dict[str, Any] = {}
    for name, value in (
        ("session_id", session_id),
        ("tier", tier),
        ("workspace", workspace),
    ):
        if parameters is None or accepts_kwargs or name in parameters:
            kwargs[name] = value
    return method(text, **kwargs)


def _ack_source(ack: object) -> str:
    """Classify an ack token as ``echo``, ``turn/completed``, or ``none``."""
    if not isinstance(ack, str):
        return "none"
    value = ack.strip().lower()
    for token in (_ACK_TURN, _ACK_ECHO):
        if value == token or (
            value.startswith(token) and len(value) > len(token) and value[len(token)] in " :-/"
        ):
            return token
    return "none"


def run_probe(
    runtime: str,
    *,
    session_id: str,
    text: str,
    tier: object | None = None,
    live: bool = False,
    driver: object | None = None,
    ack_waiter: AckWaiter | None = None,
    timeout: float = 60.0,
    workspace: Path | None = None,
    evidence_dir: Path | str | None = None,
    now: Clock | datetime | str | None = None,
) -> ProbeEvidence:
    """Run one probe and append its evidence row.

    The default dry run never touches a driver or ack waiter.  A live run
    calls one driver once, then one ack waiter once.  Only an echo or
    ``turn/completed`` ack after a successful enqueue records ``passed``;
    no side effect is ever retried.

    Args:
        runtime: Runtime id under test.
        session_id: Session id passed to the driver and ack waiter.
        text: Payload passed to the driver.
        tier: Requested tier; ``None`` selects the runtime's strongest.
        live: Enable the single live wake attempt.
        driver: Injected wake driver; the registry is used when omitted.
        ack_waiter: Injected completion source, called once in a live run.
        timeout: Seconds passed to the ack waiter.
        workspace: Workspace passed to the driver; defaults to ``Path.cwd()``
            so the Claude wake intent uses the same key as the Stop hook.
        evidence_dir: JSONL file or directory for the evidence row.
        now: Injected clock returning a datetime or ISO-8601 string.

    Returns:
        The recorded evidence row.
    """
    manifest = wake.manifest_for(runtime)
    decision = wake.route(manifest)
    evidence = ProbeEvidence(
        runtime=runtime,
        test_name=f"wake-probe-{runtime}",
        date=_date(now),
        outcome="skipped",
        route=str(decision.path),
        driver=_driver_name(driver, runtime, manifest),
        ack_source="none",
        detail="live probe not enabled",
    )
    if live:
        selected = driver if driver is not None else get_driver(runtime)
        if selected is None:
            evidence = ProbeEvidence(
                **{
                    **evidence.to_record(),
                    "outcome": "failed",
                    "detail": f"no wake driver for {runtime}",
                }
            )
        else:
            status = "failed"
            driver_detail = ""
            try:
                result = _call_driver(
                    selected,
                    text,
                    session_id=session_id,
                    tier=_tier(tier, manifest),
                    workspace=workspace if workspace is not None else Path.cwd(),
                )
                status = _text(getattr(result, "status", "enqueued"))
                driver_detail = _text(getattr(result, "detail", result))
            except Exception as exc:
                driver_detail = f"{type(exc).__name__}: {exc}"
            ack: object = None
            ack_error = ""
            if ack_waiter is not None:
                try:
                    ack = ack_waiter.wait(session_id, timeout)
                except Exception as exc:
                    ack_error = f"ack waiter error: {type(exc).__name__}: {exc}"
            ack_source = _ack_source(ack)
            passed = status in ("enqueued", "processed") and ack_source != "none"
            context = driver_detail.strip() or f"driver status {status}"
            if ack_error:
                context = f"{context}; {ack_error}"
            elif ack is None:
                context = f"{context}; no acknowledgement"
            else:
                context = f"{context}; ack {_text(ack)}"
            evidence = ProbeEvidence(
                **{
                    **evidence.to_record(),
                    "outcome": "passed" if passed else "failed",
                    "ack_source": ack_source,
                    "detail": context,
                }
            )
    append_evidence(evidence, path=evidence_dir)
    return evidence


__all__ = [
    "EVIDENCE_NAME",
    "AckWaiter",
    "ProbeEvidence",
    "append_evidence",
    "evidence_path",
    "read_evidence",
    "run_probe",
]
