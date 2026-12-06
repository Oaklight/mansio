"""Internal tier model and host mappings for agent wake-ups.

The internal tiers are deliberately smaller than any one host's vocabulary.
A manifest declares which tiers a runtime supports natively; :func:`resolve`
degrades an unsupported request to ``NEXT_TURN`` and :func:`map_to_host`
translates a directive into a host primitive.  A host without a mid-turn
primitive is never described as ``steer``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum

MAX_STEER_CHARS = 8000
MAX_ASIDE_PREVIEW_CHARS = 400


class Tier(str, Enum):
    """The three internal delivery tiers.

    ``NEXT_TURN`` uses the ``nextTurn`` spelling in manifests and tags.
    """

    STEER = "steer"
    ASIDE = "aside"
    NEXT_TURN = "nextTurn"

    @classmethod
    def from_value(cls, value: object) -> Tier:
        """Parse a tier from an enum, a manifest string, or an alias.

        Raises:
            ValueError: If *value* names an unknown tier.
        """
        if isinstance(value, cls):
            return value
        text = str(value).strip()
        aliases = {
            "next_turn": cls.NEXT_TURN,
            "next-turn": cls.NEXT_TURN,
            "nextturn": cls.NEXT_TURN,
        }
        if text in aliases:
            return aliases[text]
        return cls(text)

    @property
    def trigger_turn_default(self) -> bool:
        """Whether this tier starts a turn unless the caller says otherwise."""
        return self is Tier.STEER

    @property
    def injection(self) -> InjectionPolicy:
        """How much message text may be injected for this tier."""
        return INJECTION_POLICIES[self]


@dataclass(frozen=True)
class TierDirective:
    """One requested tier plus the orthogonal ``trigger_turn`` flag."""

    tier: Tier
    trigger_turn: bool
    degraded_from: Tier | None = None

    @classmethod
    def of(
        cls,
        requested: Tier | str,
        *,
        tier_support: Iterable[Tier | str] | None = None,
        trigger_turn: bool | None = None,
    ) -> TierDirective:
        """Build a directive, degrading to ``NEXT_TURN`` when unsupported.

        Args:
            requested: Tier asked for by a caller or a manifest.
            tier_support: Natively supported tiers.  ``None`` means unknown,
                so the request is kept as-is.
            trigger_turn: Explicit flag; defaults to the tier's own default.
        """
        tier = Tier.from_value(requested)
        if tier_support is not None:
            supported = {Tier.from_value(value) for value in tier_support}
            if tier not in supported and tier is not Tier.NEXT_TURN:
                return cls(Tier.NEXT_TURN, False, degraded_from=tier)
        flag = tier.trigger_turn_default if trigger_turn is None else trigger_turn
        return cls(tier, flag)

    def with_trigger_turn(self, value: bool) -> TierDirective:
        """Return a copy with a different ``trigger_turn`` flag."""
        return replace(self, trigger_turn=value)


def resolve(
    requested: Tier | str,
    tier_support: Iterable[Tier | str] | None = None,
    *,
    trigger_turn: bool | None = None,
) -> TierDirective:
    """Resolve a requested tier against a manifest's native tier support."""
    return TierDirective.of(requested, tier_support=tier_support, trigger_turn=trigger_turn)


@dataclass(frozen=True)
class InjectionPolicy:
    """How much of a message body a tier may inject."""

    mode: str
    max_chars: int


INJECTION_POLICIES: dict[Tier, InjectionPolicy] = {
    Tier.STEER: InjectionPolicy("full", MAX_STEER_CHARS),
    Tier.ASIDE: InjectionPolicy("preview", MAX_ASIDE_PREVIEW_CHARS),
    Tier.NEXT_TURN: InjectionPolicy("pointer", 0),
}


@dataclass(frozen=True)
class HostMapping:
    """The host primitive chosen for one directive."""

    host: str
    primitive: str
    deliver_as: str | None
    trigger_turn: bool
    native: bool
    mechanism: str


_OMP_DELIVER_AS = {
    Tier.STEER: "steer",
    Tier.ASIDE: "aside",
    Tier.NEXT_TURN: "followUp",
}
_CODEX_PRIMITIVES = {
    Tier.STEER: "turn/steer",
    Tier.ASIDE: "thread/inject_items",
    Tier.NEXT_TURN: "turn/start",
}


def map_to_host(directive: TierDirective, host: str) -> HostMapping:
    """Map one directive onto a host primitive.

    OMP/pi uses ``sendMessage(deliverAs=..., triggerTurn=...)``; official pi
    spells the next-turn path ``followUp``.  Codex app-server uses
    ``turn/steer``, ``thread/inject_items`` and ``turn/start``.  Claude Code
    has a turn-boundary wake only, so it maps every tier to
    ``wake-with-context`` and never claims ``steer``.

    Args:
        directive: Resolved tier and trigger flag.
        host: ``omp``/``pi``, ``codex``/``codex-app-server``,
            ``claude``/``claude-code``, or any other host id.

    Returns:
        A mapping whose ``native`` flag is false when the host has no
        matching mid-turn primitive.
    """
    name = host.strip().lower()
    if name in {"omp", "pi"}:
        return HostMapping(
            host=host,
            primitive="sendMessage",
            deliver_as=_OMP_DELIVER_AS[directive.tier],
            trigger_turn=directive.trigger_turn,
            native=True,
            mechanism=f"sendMessage(deliverAs={_OMP_DELIVER_AS[directive.tier]}, "
            f"triggerTurn={directive.trigger_turn})",
        )
    if name in {"codex", "codex-app-server", "codex_app_server"}:
        primitive = _CODEX_PRIMITIVES[directive.tier]
        return HostMapping(
            host=host,
            primitive=primitive,
            deliver_as=None,
            trigger_turn=directive.trigger_turn,
            native=True,
            mechanism=primitive,
        )
    if name in {"claude", "claude-code"}:
        return HostMapping(
            host=host,
            primitive="wake-with-context",
            deliver_as=None,
            trigger_turn=False,
            native=False,
            mechanism="Stop.block / asyncRewake exit 2 / additionalContext",
        )
    return HostMapping(
        host=host,
        primitive="tag-annotation",
        deliver_as=None,
        trigger_turn=False,
        native=False,
        mechanism="tag annotation and next_turn_only",
    )
