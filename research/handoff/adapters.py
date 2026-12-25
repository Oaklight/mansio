"""Two deliberately different, model-free runtime adapter kinds."""

from __future__ import annotations

from typing import Any, Callable

from mansio_v1.runtime import ArtifactPayload, RuntimeCapabilities, SafePoint, TurnResult

from research.handoff.record import (
    TRANSCRIPT_MARKER,
    advance_record,
    canonical_bytes,
    decode_record,
    find_transcript_channels,
)


class SessionResumeError(RuntimeError):
    """The session adapter never treats its private session as portable state."""


class ScriptedCliAdapter:
    """Stateless CLI-like invocation: every call starts from its request bytes."""

    kind = "cli"
    invoke_timeout_ms = None

    def __init__(
        self,
        *,
        direction: str = "single",
        inject_transcript: bool = False,
        on_invoke: Callable[[Any], None] | None = None,
    ) -> None:
        self.direction = direction
        self.inject_transcript = inject_transcript
        self.on_invoke = on_invoke
        self.calls: list[Any] = []
        self.transcript_observations: list[str] = []
        self._capabilities = RuntimeCapabilities(
            runtime="scripted-cli",
            transport="fresh-process-contract",
            idle="verified",
            safe_point="verified",
            queue_next_turn="unsupported",
            cancel="unsupported",
            resume="unsupported",
            spawn="unsupported",
            events="unsupported",
            hooks="unsupported",
        )

    @property
    def name(self) -> str:
        return "scripted-cli"

    def capabilities(self) -> RuntimeCapabilities:
        return self._capabilities

    def safe_point(self) -> SafePoint:
        return SafePoint.IDLE

    def _prepare(self, request: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        record = decode_record(request.artifact_content)
        self.transcript_observations.extend(find_transcript_channels(record))
        if self.on_invoke is not None:
            self.on_invoke(request)
        self.calls.append(request)
        updated = advance_record(
            record,
            request,
            adapter_kind=self.kind,
            inject_transcript=self.inject_transcript,
        )
        return record, updated

    def _result(self, request: Any, updated: dict[str, Any]) -> TurnResult:
        step = int(updated["step"])
        if self.direction == "single":
            reply_to = "oracle"
        elif self.direction == "ab":
            reply_to = "beta" if step == 1 else "oracle"
        elif self.direction == "ba":
            reply_to = "alpha" if step == 1 else "oracle"
        else:
            raise ValueError(self.direction)
        return TurnResult(
            text=f"cli:step-{step}",
            artifact=ArtifactPayload(canonical_bytes(updated), "application/json"),
            reply_to=reply_to,
        )

    def invoke(self, request: Any, safe_point: SafePoint) -> TurnResult:
        if safe_point is not SafePoint.IDLE:
            raise ValueError("scripted CLI adapter only supports idle")
        _, updated = self._prepare(request)
        return self._result(request, updated)


class ScriptedSessionAdapter(ScriptedCliAdapter):
    """Chat/session-like adapter with private, explicitly non-resumable state."""

    kind = "session"

    def __init__(
        self,
        *,
        direction: str = "single",
        require_transcript: bool = False,
        on_invoke: Callable[[Any], None] | None = None,
    ) -> None:
        super().__init__(direction=direction, on_invoke=on_invoke)
        self.require_transcript = require_transcript
        self._sessions: dict[str, dict[str, str]] = {}
        self.resume_attempts = 0
        self._capabilities = RuntimeCapabilities(
            runtime="scripted-session",
            transport="private-in-memory-session",
            idle="verified",
            safe_point="verified",
            queue_next_turn="unsupported",
            cancel="unsupported",
            resume="unsupported",
            spawn="unsupported",
            events="unsupported",
            hooks="unsupported",
        )

    @property
    def name(self) -> str:
        return "scripted-session"

    def resume(self, session_id: str) -> None:
        self.resume_attempts += 1
        raise SessionResumeError(f"private session {session_id!r} is not portable")

    def _prepare(self, request: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if request.message_id in self._sessions:
            self.resume_attempts += 1
            raise SessionResumeError("a new worker cannot resume the old session")
        self._sessions[request.message_id] = {
            "private": TRANSCRIPT_MARKER,
            "message_id": request.message_id,
        }
        record = decode_record(request.artifact_content)
        self.transcript_observations.extend(find_transcript_channels(record))
        if self.require_transcript and not find_transcript_channels(record):
            from research.handoff.record import TranscriptDependenceError

            raise TranscriptDependenceError(
                "session worker was not given the private transcript channel"
            )
        if self.on_invoke is not None:
            self.on_invoke(request)
        self.calls.append(request)
        updated = advance_record(
            record,
            request,
            adapter_kind=self.kind,
            require_transcript=self.require_transcript,
        )
        return record, updated

    def _result(self, request: Any, updated: dict[str, Any]) -> TurnResult:
        result = super()._result(request, updated)
        return TurnResult(
            text=f"session:step-{updated['step']}",
            artifact=result.artifact,
            reply_to=result.reply_to,
        )


def make_adapter(
    kind: str, *, direction: str = "single", **kwargs: Any
) -> ScriptedCliAdapter:
    if kind == "cli":
        return ScriptedCliAdapter(direction=direction, **kwargs)
    if kind == "session":
        return ScriptedSessionAdapter(direction=direction, **kwargs)
    raise ValueError(f"unknown adapter kind {kind!r}")
