"""Request/response schemas for the dashboard's analytics endpoints."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.learning.mastery_policy import DEFAULT_STAKES, Stakes
from app.learning.rollup import KCStatus
from app.learning.understanding import Basis, State


class KCMasteryRead(BaseModel):
    """One component's estimate, and whether the learner has ever been assessed on it.

    ``ability`` is logit-scale: 0 is the *prior*, not a measurement, and it is what an unseen
    component returns. Rendered through a sigmoid that reads 50%, which is why ``assessed``
    exists — a number derived from no evidence must not be displayed as if it were one.
    """

    kc_id: uuid.UUID
    kc_name: str
    ability: float
    uncertainty: float
    mastered: bool
    assessed: bool
    # What the estimate rests on (S14). The same number can come from four different problems
    # solved unaided over weeks or from one question answered four times in ten minutes, and
    # those are not the same claim — so the counts travel with it.
    distinct_items: int = 0
    unassisted_items: int = 0
    # Self-rated reviews of this component (S56). Shown beside the demonstrated counts, never
    # added to them: a rating says the memory came back, not that the learner can do the thing.
    self_reported_attempts: int = 0
    # Demonstrated unaided after a delay. False for a component whose whole history is one
    # question in one sitting.
    retention_shown: bool = False
    # Applied unaided, correctly, in a setting from ``app.learning.transfer`` it was never
    # practised in (S14), and which one. Evidence only: not required for mastery.
    transfer_shown: bool = False
    transfer_setting: str | None = None
    # Where the component stands (W3). ``untested`` and ``in_progress`` are different states:
    # one has no evidence, the other has evidence below the bar. ``inferred`` has no answers
    # here, only what answers elsewhere suggest — shown as a guess, never as a measurement.
    status: KCStatus = KCStatus.UNTESTED
    # Why Guru is not calling this mastered, in one line (W5): set for every status short of
    # mastered, and for an achieved component whose estimate has dropped since.
    status_reason: str | None = None
    # What the learner is shown (W10): the state, whether it was measured or only inferred, and
    # the range the expected score sits in (0 to 1). ``basis`` and the band are null for an
    # untested component, which has nothing behind it.
    state: State = State.UNTESTED
    basis: Basis | None = None
    band_low: float | None = None
    band_high: float | None = None
    # Mastered and still solid, but long enough ago that a quick check would refresh it.
    check_due: bool = False
    # When mastery was first shown. Kept from then on, whatever comes after.
    achieved_at: datetime | None = None
    stakes: Stakes = DEFAULT_STAKES
    # Measured and inferred evidence together. ``ability``/``uncertainty`` above stay the
    # measured estimate mastery is decided on; these are None until something was inferred.
    combined_ability: float | None = None
    combined_uncertainty: float | None = None
    inferred_weight: float = 0.0


class TopicMasteryRead(BaseModel):
    """``assessed_kcs`` of ``total_kcs`` is the denominator a topic percentage is missing."""

    topic_id: uuid.UUID
    topic_name: str
    ability: float
    uncertainty: float
    mastered: bool
    assessed_kcs: int
    total_kcs: int
    # The fraction of components measured, and how many are in each state (W3): what the
    # estimate above rests on.
    coverage: float = 0.0
    status_counts: dict[KCStatus, int] = {}
    kcs: list[KCMasteryRead]


class SubjectMasteryRead(BaseModel):
    subject_id: uuid.UUID
    ability: float
    uncertainty: float
    mastered: bool
    assessed_kcs: int
    total_kcs: int
    coverage: float = 0.0
    status_counts: dict[KCStatus, int] = {}
    topics: list[TopicMasteryRead]


class ActivityRead(BaseModel):
    streak_days: int
    observations_last_7d: int
    observations_prior_7d: int
    momentum: str
    """"up" | "down" | "steady" | "none" — see app.learning.activity.momentum_trend."""
