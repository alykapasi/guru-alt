"""How much one piece of evidence counts (W2): the one place that discounts an attempt.

An attempt becomes an outcome in 0..1 and a weight, and the weight is a product of factors:

* **production**: producing an answer counts fully; choosing one (``RECOGNITION_TYPES``) can
  count less, and ``outcome`` can subtract a guess floor from its score.
* **assistance**: ``1 / (1 + scaffolds)``. Hints count, and depending on the rules so do
  repeats of the same question in the sitting and a worked example shown first. An assisted
  attempt is a noisier measurement, not a smaller success, so in the tracer it moves ability
  less and shrinks uncertainty less, in either direction (TECHNICAL_DESIGN §7.2, S13).
* **delay**: a longer gap since the last exposure counts more, full from ``probe_days``.
* **transfer**: a setting the component was never practised in can count more.
* **grader**: how far the grader can be trusted, which is the weakest of three things: its
  agreement with labels on that item type (1.0 until measured: no data exists yet), what it
  can tell from the form the answer took (W8, ``modality.QUALITY``), and whether anything but
  the model's own knowledge stands behind the component (W6). The weakest and not their
  product: they are doubts about one judgement, not separate ones.
* **independence**: a repeat of one item can be discounted flatly, and ``cap_factor`` caps the
  total weight one component can take in one sitting, so cramming cannot buy confidence.

Each caller names its ``Rules``. Their defaults reproduce what each did before this module
existed: the tracer discounts hints and repeats only, and every other factor is neutral
until someone tunes it against real learner data. The values here are uncalibrated.

Pure: no database, settings or clock. The caller supplies gaps, settings and usage.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from app.learning.modality import Modality, quality


class Tier(StrEnum):
    """What kind of evidence an event is. Only ``measured`` may ever satisfy a mastery bar."""

    MEASURED = "measured"
    """Graded: something other than the learner judged the answer."""
    INFERRED = "inferred"
    """Carried over from evidence elsewhere: a linked concept's head start, or what an answer
    on a dependent component suggests about its prerequisites (W3)."""
    SELF_REPORTED = "self_reported"
    """The learner's own account: a flashcard self-rating, a described background, or what they
    said about how they learn (W4), which seeds a profile belief and never touches mastery."""


TIER_BY_EVENT: Mapping[str, Tier] = MappingProxyType(
    {
        "observation": Tier.MEASURED,
        "self_report": Tier.SELF_REPORTED,
        "placement_seed": Tier.SELF_REPORTED,
        "transfer_seed": Tier.INFERRED,
        "prerequisite_inference": Tier.INFERRED,
        "stated_claim": Tier.SELF_REPORTED,
    }
)
"""The tier of each kind of evidence event. Events written before event schema 6 carry no tier
of their own; this is how to read one for them. Other events are not evidence."""


def tier_of(event_type: str, payload: Mapping[str, object]) -> Tier | None:
    """The event's tier, as recorded, or as implied by its type for older rows."""
    recorded = payload.get("evidence")
    if isinstance(recorded, Mapping) and isinstance(tier := recorded.get("tier"), str):
        return Tier(tier)
    return TIER_BY_EVENT.get(event_type)


RECOGNITION_TYPES: frozenset[str] = frozenset({"mcq"})
"""Item types that ask the learner to choose an answer rather than produce one. Only
multiple choice offers choices; cloze and fill-in-the-blank ask for the word itself."""


@dataclass(frozen=True)
class Rules:
    """One caller's settings for every factor. The defaults are neutral except assistance."""

    repeats_are_scaffolds: bool = True
    """Count each repeat of the question in the sitting as one more scaffold (the tracer).
    When false, a repeat applies ``repeat_weight`` once instead."""
    repeat_weight: float = 1.0
    taught_first_scaffolds: float = 0.0
    """How many hints a worked example shown just before the question is worth."""
    recognition_weight: float = 1.0
    guess_floor: float = 0.0
    """The score a recognition answer gets by chance, removed by ``outcome``."""
    delay_floor: float | None = None
    """The delay factor at a zero gap, rising linearly to 1.0 at ``probe_days``. None ignores
    the gap."""
    new_setting_weight: float = 1.0
    grader_reliability: Mapping[str, float] = field(default_factory=dict)
    """Per item type, the grader's measured agreement. Missing types count 1.0."""
    unsourced_weight: float = 1.0
    """The most the grader factor can be when the component has no source at all (W6)."""
    session_cap: float | None = None
    """The most weight one component can take in one sitting. None is uncapped."""

    def __post_init__(self) -> None:
        if not 0.0 <= self.guess_floor < 1.0:
            raise ValueError("guess_floor must be in [0, 1)")
        if self.delay_floor is not None and not 0.0 <= self.delay_floor <= 1.0:
            raise ValueError("delay_floor must be in [0, 1]")
        weights = (
            self.repeat_weight,
            self.recognition_weight,
            self.new_setting_weight,
            self.unsourced_weight,
            *self.grader_reliability.values(),
        )
        if any(w <= 0.0 for w in weights) or self.taught_first_scaffolds < 0.0:
            raise ValueError("factor weights must be positive")
        if self.session_cap is not None and self.session_cap < 0.0:
            raise ValueError("session_cap must not be negative")


UNSOURCED_WEIGHT = 0.5
"""How much an answer counts on a component only the model vouches for (W6). Uncalibrated."""

TRACER = Rules(unsourced_weight=UNSOURCED_WEIGHT)
"""The mastery tracer: hints and repeats in the sitting each add a scaffold. A worked example
first costs nothing here, as before W2: guided practice always teaches first, and its answers
count as evidence (S11). Ship-safe, untuned."""

FORMAT_REPEAT_WEIGHT = 0.5
"""How much a format attempt counts when the learner had already tried the item. Uncalibrated."""

RECOGNITION_CHECK_WEIGHT = 0.5
"""How much a delayed attempt counts when the learner only had to recognise the answer.
Uncalibrated."""

FORMAT_ANSWER = Rules(repeats_are_scaffolds=False, repeat_weight=FORMAT_REPEAT_WEIGHT)
"""An answer as evidence about its question format (W1 Part A)."""

FORMAT_PRACTICE = Rules(
    repeats_are_scaffolds=False, repeat_weight=FORMAT_REPEAT_WEIGHT, taught_first_scaffolds=1.0
)
"""A practice attempt's share of a later delayed outcome (W1 Part B): a worked example first
counts like one hint."""

FORMAT_CHECK = Rules(recognition_weight=RECOGNITION_CHECK_WEIGHT, delay_floor=0.0)
"""A delayed outcome about the formats practised before it (W1 Part B): worth little after a
day and fully from ``probe_days``, and half when it only asked for recognition."""


@dataclass(frozen=True)
class Weight:
    """An attempt's weight and the factors it is the product of, for the event payload."""

    value: float
    factors: dict[str, float]


def weigh(
    rules: Rules,
    *,
    hints_used: int | None = None,
    prior_attempts: int = 0,
    taught_first: bool = False,
    item_type: str | None = None,
    gap_days: float | None = None,
    probe_days: float | None = None,
    new_setting: bool | None = None,
    unsourced: bool = False,
    modality: Modality = Modality.WRITTEN,
) -> Weight:
    """How much one attempt counts under ``rules``, in (0, ∞), and why.

    ``gap_days`` is None for a first exposure, which has no gap to credit. ``new_setting`` is
    None when the caller did not look, and then the transfer factor is 1.0.
    """
    repeats = max(prior_attempts, 0)
    scaffolds = (
        max(hints_used or 0, 0)
        + (repeats if rules.repeats_are_scaffolds else 0)
        + (rules.taught_first_scaffolds if taught_first else 0.0)
    )
    factors = {
        "production": rules.recognition_weight if item_type in RECOGNITION_TYPES else 1.0,
        "assistance": 1.0 / (1.0 + scaffolds),
        "delay": _delay(rules, gap_days, probe_days),
        "transfer": rules.new_setting_weight if new_setting else 1.0,
        "grader": min(
            rules.grader_reliability.get(item_type, 1.0) if item_type else 1.0,
            quality(modality),
            rules.unsourced_weight if unsourced else 1.0,
        ),
        "independence": (
            rules.repeat_weight if repeats and not rules.repeats_are_scaffolds else 1.0
        ),
    }
    return Weight(value=math.prod(factors.values()), factors=factors)


def _delay(rules: Rules, gap_days: float | None, probe_days: float | None) -> float:
    if rules.delay_floor is None or gap_days is None:
        return 1.0
    if probe_days is None or probe_days <= 0.0:
        raise ValueError("a delay factor needs a positive probe_days")
    floor = rules.delay_floor
    return floor + (1.0 - floor) * (min(max(gap_days, 0.0), probe_days) / probe_days)


def cap_factor(rules: Rules, weight: float, used: float) -> float:
    """What fraction of ``weight`` fits under the sitting's cap, given ``used`` already."""
    if rules.session_cap is None or weight <= 0.0:
        return 1.0
    return min(1.0, max(0.0, rules.session_cap - used) / weight)


def outcome(rules: Rules, score: float, item_type: str | None) -> float:
    """The score with the guess floor removed from a recognition answer, in 0..1."""
    floor = rules.guess_floor
    if item_type not in RECOGNITION_TYPES or floor <= 0.0:
        return score
    return min(1.0, max(0.0, (score - floor) / (1.0 - floor)))
