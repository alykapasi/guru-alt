"""The understanding web: a subject's ideas, how they depend on each other, and why each one
stands where it does (W10).

Reads only. Where a component stands comes from ``analytics.kc_reads``, the same reading every
other page shows, and everything in ``kc_why`` is a stored event: no model is asked to explain.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import Float, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import attempt_text, mastery
from app.learning.evidence import Tier, tier_of
from app.learning.modality import Modality, parse_modality
from app.learning.prerequisites import acyclic
from app.learning.rubric_grading import PASS_THRESHOLD
from app.learning.tracer import expected_score
from app.learning.understanding import Basis, State
from app.models.assessment import Item
from app.models.knowledge import KC, Subject, Topic
from app.models.learning import LearningEvent
from app.schemas.analytics import KCMasteryRead
from app.schemas.understanding import (
    AttemptRead,
    InferredRead,
    KCWhyRead,
    SubjectWebRead,
    WebEdgeRead,
    WebNodeRead,
)
from app.services import analytics
from app.services import knowledge as knowledge_svc

MAX_ATTEMPTS = 5
MAX_INFERRED = 5


async def subject_web(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> SubjectWebRead:
    """Every component of the subject and the prerequisites between them, with any prerequisite
    from another subject this learner can see. The edges are the ones a plan can honour: a
    cycle loses the same edge here as it does there (S23)."""
    stored = await knowledge_svc.list_edges_for_subject(session, subject_id)
    outside = {e.prereq_kc_id for e in stored}
    rows = (
        await session.execute(
            select(KC, Topic, Subject)
            .join(Topic, KC.topic_id == Topic.id)
            .join(Subject, Topic.subject_id == Subject.id)
            .where((Subject.id == subject_id) | KC.id.in_(outside))
            .order_by(Topic.name, KC.name)
        )
    ).all()
    shown = [
        (kc, topic, subject)
        for kc, topic, subject in rows
        if knowledge_svc.is_visible_to(subject, learner_id)
    ]
    ids = {kc.id for kc, _, _ in shown}
    edges, _ = acyclic(
        [(e.prereq_kc_id, e.kc_id) for e in stored if e.prereq_kc_id in ids and e.kc_id in ids]
    )
    levels = _levels(ids, edges)
    reads = await analytics.kc_reads(
        session, learner_id, [kc for kc, _, _ in shown], now=datetime.now(UTC)
    )
    return SubjectWebRead(
        subject_id=subject_id,
        nodes=[
            WebNodeRead(
                **reads[kc.id].model_dump(),
                topic_id=topic.id,
                topic_name=topic.name,
                other_subject=subject.name if subject.id != subject_id else None,
                level=levels[kc.id],
            )
            for kc, topic, subject in shown
        ],
        edges=[WebEdgeRead(prereq_kc_id=a, kc_id=b) for a, b in edges],
    )


def _levels(
    ids: set[uuid.UUID], edges: Sequence[tuple[uuid.UUID, uuid.UUID]]
) -> dict[uuid.UUID, int]:
    """The longest chain of prerequisites before each component. ``edges`` has no cycles."""
    levels = dict.fromkeys(ids, 0)
    for _ in ids:
        moved = False
        for prereq, kc in edges:
            if levels[kc] <= levels[prereq]:
                levels[kc] = levels[prereq] + 1
                moved = True
        if not moved:
            break
    return levels


async def kc_why(session: AsyncSession, learner_id: uuid.UUID, kc: KC) -> KCWhyRead:
    """Why one component stands where it does, from stored evidence only."""
    read = (await analytics.kc_reads(session, learner_id, [kc], now=datetime.now(UTC)))[kc.id]
    attempts, total = await _attempts(session, learner_id, kc.id)
    return KCWhyRead(
        kc=read,
        prerequisites=[
            e.prereq_kc_id for e in await knowledge_svc.list_prerequisites(session, kc.id)
        ],
        attempts=attempts,
        total_attempts=total,
        inferred=await _inferred(session, learner_id, kc.id),
        last_unaided_success_at=await _last_unaided_success(session, learner_id, kc.id),
        next_action=_next_action(read, parse_modality(kc.evidence)),
    )


def _next_action(read: KCMasteryRead, shown_by: Modality) -> Literal["review", "test_out"] | None:
    """Test out where Guru has only a guess or a near miss; review where answers went wrong, a
    refresh is due, or it is something to do rather than answer (W8)."""
    if read.state is State.SOLID:
        return "review" if read.check_due else None
    if shown_by is not Modality.WRITTEN:
        return "review"
    if read.state is State.WEAK and read.basis is Basis.MEASURED:
        return "review"
    return "test_out"


async def _attempts(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> tuple[list[AttemptRead], int]:
    mine = (
        LearningEvent.learner_id == learner_id,
        LearningEvent.kc_id == kc_id,
        LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
    )
    total = await session.scalar(select(func.count()).select_from(LearningEvent).where(*mine))
    when = mastery.observed_when()
    events = (
        await session.execute(
            select(LearningEvent, when, mastery.unassisted_clause())
            .where(*mine)
            .order_by(when.desc(), LearningEvent.id)
            .limit(MAX_ATTEMPTS)
        )
    ).all()
    item_ids = {uuid.UUID(e.payload["item_id"]) for e, _, _ in events if e.payload.get("item_id")}
    items = {
        item.id: item
        for item in (await session.scalars(select(Item).where(Item.id.in_(item_ids)))).all()
    }
    out: list[AttemptRead] = []
    for event, at, unaided in events:
        payload = event.payload
        item = items.get(uuid.UUID(payload["item_id"])) if payload.get("item_id") else None
        judged = event.event_type == "observation"
        score = payload.get("score")
        score = float(score) if judged and score is not None else None
        correct = score >= PASS_THRESHOLD if score is not None else None
        diagnosis = payload.get("diagnosis")
        out.append(
            AttemptRead(
                at=at.replace(tzinfo=UTC),
                tier=tier_of(event.event_type, payload) or Tier.SELF_REPORTED,
                question=item.stem if item is not None else None,
                answer=attempt_text.answer_text(
                    payload.get("response"), item.answer_key if item is not None else None
                ),
                score=score,
                correct=correct,
                unaided=judged and bool(unaided),
                cause=None if correct else attempt_text.cause_text(diagnosis),
                quote=None if correct else attempt_text.quoted(diagnosis),
            )
        )
    return out, int(total or 0)


async def _inferred(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> list[InferredRead]:
    when = mastery.observed_when()
    events = (
        await session.execute(
            select(LearningEvent, when)
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == kc_id,
                LearningEvent.event_type.in_(
                    (mastery.INFERENCE_EVENT, mastery.TRANSFER_SEED_EVENT)
                ),
            )
            .order_by(when.desc(), LearningEvent.id)
            .limit(MAX_INFERRED)
        )
    ).all()
    sources = {uuid.UUID(e.payload["source_kc_id"]) for e, _ in events}
    names = {
        id_: name
        for id_, name in (
            await session.execute(select(KC.id, KC.name).where(KC.id.in_(sources)))
        ).all()
    }
    out: list[InferredRead] = []
    for event, at in events:
        payload = event.payload
        linked = event.event_type == mastery.TRANSFER_SEED_EVENT
        out.append(
            InferredRead(
                at=at.replace(tzinfo=UTC),
                source_name=names.get(uuid.UUID(payload["source_kc_id"])),
                kind=(
                    "linked"
                    if linked
                    else "answered_well"
                    if payload["posterior_ability"] >= payload["prior_ability"]
                    else "answered_badly"
                ),
                before=None if linked else expected_score(payload["prior_ability"]),
                after=expected_score(
                    payload["ability"] if linked else payload["posterior_ability"]
                ),
            )
        )
    return out


async def _last_unaided_success(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> datetime | None:
    at = await session.scalar(
        select(func.max(mastery.observed_when())).where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.kc_id == kc_id,
            LearningEvent.event_type == "observation",
            LearningEvent.payload["score"].astext.cast(Float) >= PASS_THRESHOLD,
            mastery.unassisted_clause(),
        )
    )
    return at.replace(tzinfo=UTC) if at is not None else None
