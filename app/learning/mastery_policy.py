"""How strict Guru is before it says "mastered", and why it is holding back (W5).

A subject carries a stakes level, and ``mastery_policy`` is the one place a level becomes a
rule: the bar the conservative estimate must reach, and the unaided evidence there must be
besides. Reaching the bar is enough for the planner to move on (*ready*); saying "mastered"
needs the evidence as well.

Pure apart from reading settings. The curiosity and safety numbers are uncalibrated.
"""

import math
from dataclasses import dataclass
from enum import StrEnum

from app.core.config import get_settings
from app.learning.modality import SAFETY_MIN_QUALITY, UNSEEN, Modality, judged, quality
from app.learning.rollup import KCStatus


class Stakes(StrEnum):
    """What a wrong "you've got this" would cost, loosest first."""

    CURIOSITY = "curiosity"
    EXAM = "exam"
    """An exam or professional use. The default, and the rule every subject had before W5."""
    SAFETY = "safety"
    """Getting it wrong could injure someone. A floor: a learner cannot go below it."""


DEFAULT_STAKES = Stakes.EXAM

STAKES_LABELS: dict[Stakes, str] = {
    Stakes.CURIOSITY: "for curiosity",
    Stakes.EXAM: "for an exam or work",
    Stakes.SAFETY: "safety-relevant",
}

CURIOSITY_BAR = 0.25
SAFETY_BAR = 1.0
SAFETY_MIN_CHECKS = 3
SAFETY_MIN_DAYS = 7.0


UNSOURCED_REASON = (
    "You've answered well, but nothing backs this up yet except Guru's own knowledge. It can "
    "count as mastered once a source is found or you add your own."
)


SAFETY_UNSEEN_REASON = (
    "A photo can't show enough to sign this off safely. Ask a coach or instructor to watch you "
    "in person."
)


def certifiable(modality: Modality, stakes: Stakes) -> bool:
    """Whether Guru can say "mastered" of a component shown this way (W8). Never without a
    grader for it, and a skill that could injure someone needs one that has proved itself."""
    if stakes is Stakes.SAFETY:
        return quality(modality) >= SAFETY_MIN_QUALITY
    return judged(modality)


def uncertifiable_reason(modality: Modality) -> str:
    """Why ``certifiable`` said no, for the learner."""
    if judged(modality):
        return SAFETY_UNSEEN_REASON
    return (
        f"Guru can't check this yet: it would have to {UNSEEN[modality]}. What you tell it is "
        "kept, and doesn't count as proof."
    )


@dataclass(frozen=True)
class MasteryPolicy:
    bar: float
    """What the conservative measured estimate must reach."""
    min_checks: int
    """Unaided, judged answers needed."""
    min_items: int
    """How many different questions those answers must cover. 0 asks nothing of it."""
    min_days: float
    """Days between the first and the last of them."""

    def evidence_met(self, *, checks: int, items: int, span_days: float | None) -> bool:
        return (
            checks >= self.min_checks
            and items >= self.min_items
            and span_days is not None
            and span_days >= self.min_days
        )


def mastery_policy(stakes: Stakes) -> MasteryPolicy:
    """The rule for one stakes level. Every reader of a mastery bar gets it from here."""
    settings = get_settings()
    if stakes is Stakes.SAFETY:
        return MasteryPolicy(
            bar=SAFETY_BAR,
            min_checks=SAFETY_MIN_CHECKS,
            min_items=SAFETY_MIN_CHECKS,
            min_days=SAFETY_MIN_DAYS,
        )
    return MasteryPolicy(
        bar=CURIOSITY_BAR if stakes is Stakes.CURIOSITY else settings.mastery_conservative_bar,
        min_checks=2,
        min_items=0,
        min_days=settings.retention_min_days,
    )


def parse_stakes(value: object) -> Stakes | None:
    """The level a stored or model-written value names, or ``None``."""
    try:
        return Stakes(str(value).strip().lower())
    except ValueError:
        return None


def effective_stakes(subject: Stakes | None, chosen: Stakes | None) -> Stakes:
    """The learner's choice, else the subject's own level, else the default. A
    safety-relevant subject stays so whatever was chosen."""
    if subject is Stakes.SAFETY:
        return subject
    return chosen or subject or DEFAULT_STAKES


def status_reason(
    status: KCStatus,
    policy: MasteryPolicy,
    *,
    ready: bool,
    provisional: bool,
    checks: int,
    items: int,
    days_since_first: float | None,
) -> str | None:
    """One line on why a component is not "mastered", or ``None`` when there is nothing to say.

    Every status short of mastered gets one: a conservative rule the learner cannot see reads
    as stalling. A mastered component whose estimate has since dropped gets one too, so the
    kept achievement does not hide that a refresh is due.
    """
    if status is KCStatus.MASTERED:
        return None if ready else "You've shown this before. A quick check would refresh it."
    if provisional:
        return "Carried over from a linked concept. Confirm it with a few answers here."
    if status is KCStatus.UNTESTED:
        return "Not checked yet."
    if status is KCStatus.INFERRED:
        return "Only a guess from related answers. Try a question on this one."
    if checks == 0:
        return "So far only with help. Try one on your own."
    if not ready:
        return "A few more correct answers on this."
    missing = max(1, policy.min_checks - checks, policy.min_items - items)
    wait = math.ceil(max(0.0, policy.min_days - (days_since_first or 0.0)))
    days = "a day" if wait == 1 else f"{wait} days"
    if missing == 1:
        when = f", {days} or more from now" if wait else ""
        return f"One more unaided check on this{when}."
    when = f", the last one {days} or more from now" if wait else ""
    return f"{missing} more unaided checks on this, each a different question{when}."
