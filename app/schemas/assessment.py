"""Request/response schemas for assessment items and grading."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.learning import transfer
from app.learning.diagnosis import Diagnosis
from app.models.assessment import AUTO_GRADABLE, ItemType


class ItemKCRef(BaseModel):
    """A KC this item assesses, with its apportioning weight."""

    kc_id: uuid.UUID
    weight: float = Field(default=1.0, gt=0.0)


class ItemCreate(BaseModel):
    item_type: ItemType
    stem: str = Field(min_length=1)
    kcs: list[ItemKCRef] = Field(min_length=1)
    answer_key: dict | None = None
    difficulty: float = 0.0
    rubric_id: uuid.UUID | None = None
    # A setting from ``app.learning.transfer.SETTINGS`` (S14); None is abstract.
    setting: str | None = None

    @model_validator(mode="after")
    def _objective_items_need_a_key(self) -> "ItemCreate":
        if self.item_type in AUTO_GRADABLE and not self.answer_key:
            raise ValueError(f"{self.item_type} items require an answer_key")
        if self.setting is not None and self.setting not in transfer.NAMES:
            raise ValueError(f"unknown setting {self.setting!r}")
        return self


class ItemKCRead(BaseModel):
    kc_id: uuid.UUID
    weight: float


class ItemRead(BaseModel):
    """An item as presented to a learner — the ``answer_key`` is deliberately withheld.

    ``presentation`` carries the part of the answer key the learner legitimately needs to
    answer (an MCQ's ``choices``, never its ``correct`` index). See
    :func:`app.learning.item_presentation.public_presentation`.
    """

    id: uuid.UUID
    item_type: ItemType
    stem: str
    difficulty: float
    rubric_id: uuid.UUID | None
    kcs: list[ItemKCRead]
    presentation: dict | None = None
    # Authorship provenance; generated does not imply shared visibility.
    origin: str = "generated"


class AnswerSubmit(BaseModel):
    """A learner's response. ``response`` shape depends on the item type (see grading).

    ``attempt_id`` is an optional idempotency key. Generate one per attempt on the client and
    reuse it across retries: the same id submitted twice grades and updates mastery once, and
    the second request returns the first one's grade. Without it a dropped response or an
    impatient double-click hands the learner extra mastery evidence for one piece of work.
    """

    response: dict
    latency_ms: int | None = Field(default=None, ge=0)
    hints_used: int | None = Field(default=None, ge=0)
    attempt_id: uuid.UUID | None = None


class KCEstimateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kc_id: uuid.UUID
    ability: float
    uncertainty: float


class ProbeOfferRead(BaseModel):
    """Guru's offer, after a failed answer, to check the likeliest prerequisite (W3/W4).

    ``auto`` means it is already running because the learner switched that on: open the probe
    with ``POST /probe-offers/{offer_id}`` and ``accept``. ``offer_auto_switch`` asks the
    learner, once, whether Guru should run such checks without asking.
    """

    offer_id: uuid.UUID
    kc_id: uuid.UUID
    kc_name: str
    auto: bool
    offer_auto_switch: bool


class TestOutRead(BaseModel):
    """Where a test-out stands after an answer (W5)."""

    run_id: uuid.UUID
    kc_id: uuid.UUID
    passes: int
    steps: int
    outcome: Literal["continue", "passed", "corrected"]
    """``continue``: ask for the next question. ``corrected``: a miss, which lowered Guru's
    estimate and changed nothing else."""
    message: str


class TestOutQuestionRead(BaseModel):
    """The question to answer now, through the ordinary answer endpoint, without hints."""

    run_id: uuid.UUID
    kc_id: uuid.UUID
    passes: int
    steps: int
    item: ItemRead


class GradeRead(BaseModel):
    """The grade plus the per-KC mastery the answer produced.

    ``component_scores`` is how each knowledge component did, where the grader could tell them
    apart (S10) — empty for an MCQ and for anything else with one outcome, because inventing a
    breakdown from a single verdict would be presenting a guess as a measurement.
    """

    score: float
    correct: bool
    detail: dict
    estimates: list[KCEstimateRead]
    component_scores: dict[uuid.UUID, float] = Field(default_factory=dict)
    # Why each component fell short (S09). Empty for deterministic grading, which knows the
    # answer was wrong and nothing about why.
    diagnoses: dict[uuid.UUID, Diagnosis] = Field(default_factory=dict)
    # An offer to check a prerequisite this failure may be down to (W3/W4). None after a pass,
    # a self-rating, or when nothing upstream is left to suspect.
    probe: ProbeOfferRead | None = None
    # False when a photo did not show enough to mark (W8): nothing was recorded either way, and
    # ``detail.criteria`` says what to show in the next one.
    recorded: bool = True
    # Set when the question was part of a test-out (W5).
    test_out: TestOutRead | None = None


class ReviewItemRead(BaseModel):
    """A KC whose FSRS review is due (the review-queue projection).

    ``item`` is an answerable practice item resolved for the KC — a flashcard normally, an
    open question where the component has been failing its reviews and a self-rating would
    record the fall without the reason (see ``session_runner.review_item_type``) — or ``None``
    past the request's item-resolution
    cap (``reviews_due_item_limit``) — the due list itself is bounded separately (much more
    generously, see ``mastery.due_reviews``'s ``due_reviews_limit``), only item resolution
    beyond ``reviews_due_item_limit`` is skipped.
    """

    kc_id: uuid.UUID
    due_at: datetime
    ability: float
    uncertainty: float
    kind: Literal["review", "retention_check", "transfer_check"] = "review"
    """``retention_check`` — a delayed independent check of retention (S14): an unseen written
    question, answered without help."""
    item: ItemRead | None = None


class AttemptPhotoRead(BaseModel):
    """A photo sent as the answer to a hands-on task (W8)."""

    id: uuid.UUID
    item_id: uuid.UUID | None
    # Whether it has been marked. A marked photo cannot be sent again.
    marked: bool
    created_at: datetime
    file_path: str


class ProbeDecisionSubmit(BaseModel):
    decision: Literal["accept", "decline"]


class ProbeDecisionRead(BaseModel):
    """The prerequisite and, on accept, the question that checks it (None when declined, or
    when nothing answerable exists for it)."""

    kc_id: uuid.UUID
    item: ItemRead | None = None
