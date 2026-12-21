"""What a learner says about how they learn, as starting guesses (W4).

A stated *efficacy* claim ("short answers help me remember", "I like Guru to take the lead") is
a prior, not a verdict: it seeds a belief at ``STATED_PRIOR_STRENGTH``, low enough that a few
outcomes overrule it. A *tolerance* ("no videos") is a setting instead, and always wins
(``app.learning.preferences``).

A learner can say it several ways: pick from a list, set a scale, rank formats, or write it in
their own words. Each becomes the same ``Claim``, so the estimators never know how it was said.
Free text is mapped to claims by a model in ``app.services.claims``; only the claims are kept.

Pure: no database, settings or model.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

STATED_CLAIM_EVENT = "stated_claim"
"""``LearningEvent.event_type`` for one claim. Not evidence of ability: no tracer reads it."""

STATED_PRIOR_STRENGTH = 2.0
"""How many outcomes' worth a stated claim counts for: half a default prior. Uncalibrated."""

FORMAT = "format_beliefs"
STEERING = "steering"

ClaimDimension = Literal["format_beliefs", "steering"]
Via = Literal["choice", "scale", "ranking", "text", "setting"]

CLAIM_FORMATS: tuple[str, ...] = ("mcq", "cloze", "fill_blank", "short", "long")
"""Formats a format claim can name: the ones graded against a prediction. A flashcard is
self-rated, so no outcome could ever confirm or overturn a claim about it."""

STEERING_CHOICES: dict[str, float] = {"guru_leads": 0.8, "together": 0.5, "i_lead": 0.2}
"""Steering is a belief about how much the learner wants Guru to take the initiative."""

CHOSEN_MEAN = 0.7
"""A format picked from a list: "this helps me", said once, without a measure of how much."""

CLAIM_TEXT_MAX_CHARS = 1000
"""The longest free-text statement read."""

RANKING_TOP, RANKING_BOTTOM = 0.75, 0.25
"""A ranking spreads its formats evenly between these, best first."""


class InvalidClaim(ValueError):
    """A claim naming something no belief covers."""


@dataclass(frozen=True)
class Claim:
    dimension: ClaimDimension
    target: str | None
    mean: float
    via: Via

    def __post_init__(self) -> None:
        if not 0.0 <= self.mean <= 1.0:
            raise InvalidClaim(f"mean {self.mean} is outside 0..1")
        if self.dimension == FORMAT and self.target not in CLAIM_FORMATS:
            raise InvalidClaim(f"{self.target!r} is not a format a claim can name")
        if self.dimension == STEERING and self.target is not None:
            raise InvalidClaim("a steering claim names no target")


def from_choice(dimension: ClaimDimension, options: Sequence[str]) -> list[Claim]:
    if not options:
        raise InvalidClaim("nothing was chosen")
    if dimension == STEERING:
        if len(options) != 1 or options[0] not in STEERING_CHOICES:
            raise InvalidClaim(f"steering takes one of {sorted(STEERING_CHOICES)}")
        return [Claim(STEERING, None, STEERING_CHOICES[options[0]], "choice")]
    return [Claim(FORMAT, option, CHOSEN_MEAN, "choice") for option in dict.fromkeys(options)]


def from_scale(dimension: ClaimDimension, value: float, target: str | None = None) -> list[Claim]:
    return [Claim(dimension, target, float(value), "scale")]


def from_ranking(order: Sequence[str]) -> list[Claim]:
    """Formats best first. A ranking only says how the formats compare, so they spread around
    the middle rather than claiming any one helps a great deal."""
    ranked = list(dict.fromkeys(order))
    if not ranked:
        raise InvalidClaim("nothing was ranked")
    if len(ranked) == 1:
        return [Claim(FORMAT, ranked[0], RANKING_TOP, "ranking")]
    step = (RANKING_TOP - RANKING_BOTTOM) / (len(ranked) - 1)
    return [
        Claim(FORMAT, fmt, round(RANKING_TOP - i * step, 4), "ranking")
        for i, fmt in enumerate(ranked)
    ]
