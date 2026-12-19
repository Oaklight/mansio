"""Narrow optional adapter from agentabi sessions to the v1 runtime contract.

No import of ``agentabi`` happens at module import time and no dependency is
declared.  Callers may:

* convert one agentabi ``RuntimeCapabilities`` mapping (the additive research
  contract at agentabi ``ccf68c0``) with ``capabilities_from_agentabi``;
* wrap any object exposing ``run(prompt=...)`` (async or sync) with
  :class:`AgentAbiSessionAdapter`, or a factory returning one; or
* load a capability record from an installed agentabi build through
  ``load_agentabi_capabilities`` when that optional module is present.

Default capabilities are deliberately not ``verified``: until a deployment
runs a live probe, the safe-point policy refuses to call the runtime.  Evidence
levels stay the deployment's decision, not this adapter's assumption.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from mansio_v1.runtime import (
    RuntimeCapabilities,
    SafePoint,
    TurnRequest,
    TurnResult,
)

DEFAULT_PROMPT = "{text}"


class AgentAbiAdapterError(RuntimeError):
    """The agentabi session could not complete one turn."""


class AgentAbiUnavailable(AgentAbiAdapterError):
    """agentabi is not importable or has no runtime capability table."""


def capabilities_from_agentabi(record: Mapping[str, object]) -> RuntimeCapabilities:
    """Convert an agentabi RuntimeCapabilities mapping to v1 capabilities."""
    return RuntimeCapabilities.from_agentabi_record(record)


def load_agentabi_capabilities(runtime_key: str) -> RuntimeCapabilities:
    """Read one record from an installed agentabi capability table.

    The research branch exposes ``agentabi.runtime_capabilities``.  Published
    agentabi 0.5.0 does not have it yet, so absence is reported explicitly.
    """
    try:
        from agentabi import runtime_capabilities  # type: ignore[attr-defined]
    except (ImportError, AttributeError) as exc:
        raise AgentAbiUnavailable(
            "installed agentabi has no runtime_capabilities module"
        ) from exc
    getter = getattr(runtime_capabilities, "get_runtime_capabilities", None)
    if not callable(getter):
        raise AgentAbiUnavailable(
            "agentabi.runtime_capabilities has no get_runtime_capabilities"
        )
    record = getter(runtime_key)
    if not isinstance(record, Mapping):
        raise AgentAbiAdapterError("agentabi capability record is not a mapping")
    return capabilities_from_agentabi(record)


def _result_text(result: object) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, Mapping):
        status = result.get("status")
        if status is not None and status != "success":
            error = result.get("error") or result.get("errors") or status
            raise AgentAbiAdapterError(f"agentabi session status {status}: {error}")
        value = result.get("result_text", "")
        return value if isinstance(value, str) else str(value)
    status = getattr(result, "status", None)
    if status is not None and status != "success":
        error = getattr(result, "error", None) or status
        raise AgentAbiAdapterError(f"agentabi session status {status}: {error}")
    for attr in ("result_text", "text"):
        value = getattr(result, attr, None)
        if isinstance(value, str):
            return value
    raise AgentAbiAdapterError(f"unsupported agentabi session result: {type(result)!r}")


class AgentAbiSessionAdapter:
    """Runtime adapter that runs one agentabi session turn per request."""

    def __init__(
        self,
        *,
        name: str,
        session_factory: Callable[[], Any],
        capabilities: RuntimeCapabilities | None = None,
        prompt_builder: Callable[[TurnRequest], str] | None = None,
        response_builder: Callable[[TurnRequest, str], TurnResult] | None = None,
    ) -> None:
        if not name:
            raise ValueError("name must be non-empty")
        self._name = name
        self._session_factory = session_factory
        self._capabilities = capabilities or RuntimeCapabilities(
            runtime=name,
            transport="agentabi-session",
            idle="theoretical",
            safe_point="theoretical",
            queue_next_turn="unsupported",
            cancel="unsupported",
            resume="theoretical",
            spawn="theoretical",
            events="theoretical",
            hooks="unsupported",
        )
        self._prompt_builder = prompt_builder or (lambda req: req.text)
        self._response_builder = response_builder

    @property
    def name(self) -> str:
        return self._name

    def capabilities(self) -> RuntimeCapabilities:
        return self._capabilities

    @property
    def invoke_timeout_ms(self) -> int | None:
        return None

    def safe_point(self) -> SafePoint:
        """Observe the one-shot session as idle between turns.

        The policy still refuses invocation unless the supplied capabilities
        mark the safe point ``verified``; this reports observation only.
        """
        return SafePoint.IDLE

    def invoke(self, request: TurnRequest, safe_point: SafePoint) -> TurnResult:
        if not self._capabilities.supports(safe_point):
            raise AgentAbiAdapterError(
                f"capability record does not verify safe point {safe_point.value}"
            )
        session = self._session_factory()
        prompt = self._prompt_builder(request)
        result = session.run(prompt=prompt)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        text = _result_text(result)
        if self._response_builder is not None:
            return self._response_builder(request, text)
        return TurnResult(text=text)


__all__ = [
    "AgentAbiAdapterError",
    "AgentAbiSessionAdapter",
    "AgentAbiUnavailable",
    "capabilities_from_agentabi",
    "load_agentabi_capabilities",
]
