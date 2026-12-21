"""The record of a test-out (W5): a short unaided probe a
learner asks for on one component.

A run is up to ``STEPS`` questions and stops at the first miss. Its answers go through the
ordinary answer path and are ordinary measured evidence; this module only remembers which
questions were part of a run and how far it got, as ``test_out`` events. Those are not evidence
themselves, so no evidence reader counts them.

A miss corrects Guru's estimate like any graded answer and costs nothing else: the observation
is flagged, and ``mastery.recent_struggle`` does not count it toward sending the learner on a
detour. It never touches an achievement.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.learning import LearningEvent

TEST_OUT_EVENT = "test_out"

STEPS = 3
OPEN_FOR = timedelta(hours=24)
"""How long an unfinished run can be picked up before the next request starts a new one."""

Outcome = Literal["continue", "passed", "corrected"]


@dataclass(frozen=True)
class Step:
    """Where a run stands: the question last served, and what its answer did, if answered."""

    run_id: uuid.UUID
    kc_id: uuid.UUID
    item_id: uuid.UUID
    passes: int
    """Questions passed unaided so far."""
    outcome: Outcome | None
    """``None`` while the question is unanswered."""
    at: datetime
    attempt_id: uuid.UUID | None = None
    """The answer's idempotency key, if it had one, so a retry gets the same report back."""


def _step(event: LearningEvent) -> Step | None:
    """One stored event, or ``None`` for a shape this version does not know."""
    raw: dict[str, Any] = event.payload
    if event.kc_id is None:
        return None
    try:
        return Step(
            run_id=uuid.UUID(str(raw["run_id"])),
            kc_id=event.kc_id,
            item_id=uuid.UUID(str(raw["item_id"])),
            passes=int(raw["passes"]),
            outcome=raw["outcome"],
            at=datetime.fromisoformat(str(raw["at"])),
            attempt_id=uuid.UUID(raw["attempt_id"]) if raw.get("attempt_id") else None,
        )
    except (KeyError, TypeError, ValueError):
        return None


async def _latest(session: AsyncSession, learner_id: uuid.UUID, *where: Any) -> Step | None:
    events: Sequence[LearningEvent] = (
        await session.scalars(
            select(LearningEvent).where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.event_type == TEST_OUT_EVENT,
                *where,
            )
        )
    ).all()
    # By the time in the payload: `created_at` is the transaction's clock and ties.
    return max(filter(None, map(_step, events)), key=lambda s: s.at, default=None)


async def latest_for_kc(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> Step | None:
    return await _latest(session, learner_id, LearningEvent.kc_id == kc_id)


async def latest_for_item(
    session: AsyncSession, learner_id: uuid.UUID, item_id: uuid.UUID
) -> Step | None:
    return await _latest(
        session, learner_id, LearningEvent.payload["item_id"].astext == str(item_id)
    )


def is_open(step: Step, now: datetime) -> bool:
    return step.outcome in (None, "continue") and now - step.at < OPEN_FOR


def record(session: AsyncSession, learner_id: uuid.UUID, step: Step) -> None:
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=step.kc_id,
            event_type=TEST_OUT_EVENT,
            payload={
                "run_id": str(step.run_id),
                "item_id": str(step.item_id),
                "passes": step.passes,
                "outcome": step.outcome,
                "at": step.at.isoformat(),
                "attempt_id": str(step.attempt_id) if step.attempt_id else None,
            },
        )
    )


def record_answer(
    session: AsyncSession,
    learner_id: uuid.UUID,
    step: Step,
    *,
    score: float,
    unaided: bool,
    attempt_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> None:
    """Record what an answer did to the run. Not committed: it lands with the observation.

    A pass that had help counts as evidence, discounted as usual, but not toward the run,
    whose whole point is showing it alone.
    """
    passes = step.passes
    outcome: Outcome = "continue"
    if score < get_settings().detour_failure_threshold:
        outcome = "corrected"
    elif unaided:
        passes += 1
        if passes >= STEPS:
            outcome = "passed"
    record(
        session,
        learner_id,
        Step(
            run_id=step.run_id,
            kc_id=step.kc_id,
            item_id=step.item_id,
            passes=passes,
            outcome=outcome,
            at=now or datetime.now(UTC),
            attempt_id=attempt_id,
        ),
    )
