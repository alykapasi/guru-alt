"""What the understanding web draws, and why one idea on it stands where it does (W10)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.learning.evidence import Tier
from app.schemas.analytics import KCMasteryRead


class WebNodeRead(KCMasteryRead):
    topic_id: uuid.UUID
    topic_name: str
    # Set for a prerequisite that lives in another subject.
    other_subject: str | None = None
    # How many layers of prerequisites come before it.
    level: int


class WebEdgeRead(BaseModel):
    prereq_kc_id: uuid.UUID
    kc_id: uuid.UUID


class SubjectWebRead(BaseModel):
    subject_id: uuid.UUID
    nodes: list[WebNodeRead]
    edges: list[WebEdgeRead]


class AttemptRead(BaseModel):
    """One past answer. ``cause`` is null where no grader said why."""

    at: datetime
    tier: Tier
    question: str | None
    answer: str | None
    score: float | None
    correct: bool | None
    unaided: bool
    cause: str | None
    quote: str | None


class InferredRead(BaseModel):
    """Evidence passed along from another component, and what it did to the guess here: the
    expected score before and after, 0 to 1. ``before`` is null for a carried-over start."""

    at: datetime
    source_name: str | None
    kind: Literal["answered_well", "answered_badly", "linked"]
    before: float | None
    after: float


class KCWhyRead(BaseModel):
    kc: KCMasteryRead
    prerequisites: list[uuid.UUID]
    attempts: list[AttemptRead]
    total_attempts: int
    inferred: list[InferredRead]
    last_unaided_success_at: datetime | None
    next_action: Literal["review", "test_out"] | None
