"""What Guru believes about one component, in the terms a learner is shown (W10).

``rollup.KCStatus`` says what may be claimed; this says what to show: untested, weak, shaky or
solid, whether that was measured or only inferred, and how wide the estimate still is. Decided
here once, so the web, the notes and a graded answer cannot disagree.

Pure: no database.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.learning.rollup import KCStatus
from app.learning.tracer import Estimate, expected_score

BAND_WIDTH = 2.0
"""Standard deviations either side of the estimate: the same caution mastery is judged with
(``Estimate.conservative``)."""

LAPSED_REASON = "You've shown this before, but a later answer went wrong. Worth another look."


class State(StrEnum):
    UNTESTED = "untested"
    WEAK = "weak"
    """More often wrong than right so far."""
    SHAKY = "shaky"
    """More often right than wrong, and not yet shown well enough to rely on."""
    SOLID = "solid"
    """Mastered, with no later answer that went badly. Never inferred."""


class Basis(StrEnum):
    MEASURED = "measured"
    INFERRED = "inferred"


class Reading(BaseModel):
    """One component's state, what it rests on, and the range of its expected score on a
    question of average difficulty. Untested has neither: there is nothing behind it."""

    model_config = ConfigDict(frozen=True)

    state: State = State.UNTESTED
    basis: Basis | None = None
    band_low: float | None = None
    band_high: float | None = None


def read(status: KCStatus, *, measured: Estimate, combined: Estimate, lapsed: bool) -> Reading:
    """The reading of a component. ``lapsed`` is a mastered one a later answer went badly on,
    whatever time alone has done to its estimate (``mastery.lapsed``)."""
    if status is KCStatus.UNTESTED:
        return Reading()
    inferred = status is KCStatus.INFERRED
    estimate = combined if inferred else measured
    if status is KCStatus.MASTERED and not lapsed:
        state = State.SOLID
    else:
        state = State.WEAK if estimate.ability < 0 else State.SHAKY
    spread = BAND_WIDTH * estimate.uncertainty
    return Reading(
        state=state,
        basis=Basis.INFERRED if inferred else Basis.MEASURED,
        band_low=expected_score(estimate.ability - spread),
        band_high=expected_score(estimate.ability + spread),
    )
