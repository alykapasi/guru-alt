"""Assessment endpoints: author items and answer them through the adaptive loop."""

import uuid

import structlog
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentLearner, LLMClientDep, SessionDep
from app.core.config import get_settings
from app.learning.grading import InvalidResponse, SelfGradeError
from app.learning.rubric_grading import RubricGradingError
from app.models.assessment import AUTO_GRADABLE, RUBRIC_GRADABLE, SELF_GRADABLE, ItemType
from app.schemas.assessment import (
    AnswerSubmit,
    GradeRead,
    ItemCreate,
    ItemRead,
    KCEstimateRead,
    ProbeDecisionRead,
    ProbeDecisionSubmit,
    ProbeOfferRead,
    ReviewItemRead,
)
from app.services import assessment as svc
from app.services import probes as probes_svc
from app.services import session_runner as session_runner_svc

log = structlog.get_logger(__name__)

GRADABLE = AUTO_GRADABLE | RUBRIC_GRADABLE | SELF_GRADABLE
"""Every item type the answer loop can grade: objective, open (rubric), and self-rated."""

router = APIRouter(tags=["assessment"])


@router.post("/items", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(data: ItemCreate, session: SessionDep, learner: CurrentLearner):
    """Author an item. It is this learner's alone — being signed in is not authority to write
    a question, and an answer key, that other learners are then examined against (S33)."""
    try:
        item = await svc.create_item(session, data, author_learner_id=learner.id)
    except InvalidResponse as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "unknown kc_id or rubric_id, or duplicate KC"
        ) from exc
    return svc.item_to_read(item)


@router.get("/items/{item_id}", response_model=ItemRead)
async def get_item(item_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    item = await svc.get_item_for(session, item_id, learner_id=learner.id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    return svc.item_to_read(item)


@router.post("/items/{item_id}/answer", response_model=GradeRead)
async def answer_item(
    item_id: uuid.UUID,
    submission: AnswerSubmit,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
):
    # Scoped like the read: answering another learner's private item would write a mastery
    # observation from a question nobody vouched for (S33).
    item = await svc.get_item_for(session, item_id, learner_id=learner.id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    if ItemType(item.item_type) not in GRADABLE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{item.item_type} items need self-grading (not yet available)",
        )
    # Read before grading: a duplicate attempt rolls back inside, expiring the item and learner.
    item_type, learner_id = ItemType(item.item_type), learner.id
    try:
        result, states = await svc.answer_item(session, learner.id, item, submission, llm=llm)
    except (InvalidResponse, SelfGradeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except RubricGradingError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "automatic grading failed; please retry"
        ) from exc
    estimates = [KCEstimateRead.model_validate(s) for s in states]
    return GradeRead(
        score=result.score,
        correct=result.correct,
        detail=result.detail,
        estimates=estimates,
        component_scores=result.component_scores,
        diagnoses=result.diagnoses,
        probe=await _probe_offer(session, learner_id, item_type, result.score, estimates),
    )


async def _probe_offer(
    session: AsyncSession,
    learner_id: uuid.UUID,
    item_type: ItemType,
    score: float,
    estimates: list[KCEstimateRead],
) -> ProbeOfferRead | None:
    """The probe offer for a failed, graded answer. Best-effort: the grade has committed, and
    a failed offer must not turn it into an error."""
    if item_type in SELF_GRADABLE:
        return None  # a self-rating is not evidence of a gap (S56)
    try:
        offer = await probes_svc.offer_after_answer(
            session, learner_id, kc_ids=[e.kc_id for e in estimates], score=score
        )
    except Exception:
        log.exception("probes.offer_failed", learner_id=str(learner_id))
        await session.rollback()
        return None
    if offer is None:
        return None
    return ProbeOfferRead(
        offer_id=offer.offer_id,
        kc_id=offer.kc_id,
        kc_name=offer.kc_name,
        auto=offer.auto,
        offer_auto_switch=offer.offer_auto_switch,
    )


@router.post("/probe-offers/{offer_id}", response_model=ProbeDecisionRead)
async def decide_probe(
    offer_id: uuid.UUID,
    submission: ProbeDecisionSubmit,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
):
    """Take or decline Guru's offer to check a prerequisite. Taking it returns the question."""
    try:
        kc_id, item = await probes_svc.decide(
            session, learner.id, offer_id, submission.decision, llm
        )
    except probes_svc.OfferNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "probe offer not found") from exc
    except probes_svc.OfferAlreadyDecided as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "this offer was already answered the other way"
        ) from exc
    return ProbeDecisionRead(kc_id=kc_id, item=None if item is None else svc.item_to_read(item))


class RevealRead(BaseModel):
    """A flashcard's reverse face, handed over only when the learner asks for it."""

    back: str


@router.post("/items/{item_id}/reveal", response_model=RevealRead)
async def reveal_item(item_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """Serve a flashcard's answer at the moment the learner asks to see it (S54).

    A round trip rather than a field on the item, because ``public_presentation`` withholds the
    back on purpose: shipping it with the question and hiding it behind a button would put the
    answer one devtools panel away and make the reveal theatre. Flashcards only — every other
    item type's answer key stays withheld until the answer is submitted, and a reveal endpoint
    that could reach an MCQ's key would be the hole this module exists to prevent.
    """
    # Scoped like the read and the answer: another learner's item must 404, not reveal (S33).
    item = await svc.get_item_for(session, item_id, learner_id=learner.id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    # A whitelist, not a denylist: SELF_GRADABLE names only the flashcard today, so an
    # unrecognised or future item type is refused rather than let through by default.
    if ItemType(item.item_type) not in SELF_GRADABLE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "only a flashcard has an answer to reveal"
        )
    back = (item.answer_key or {}).get("back")
    if not isinstance(back, str) or not back:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "this flashcard has no stored answer"
        )
    return RevealRead(back=back)


@router.get("/reviews/due", response_model=list[ReviewItemRead])
async def due_reviews(session: SessionDep, learner: CurrentLearner, llm: LLMClientDep):
    """KCs whose FSRS-scheduled review has come due, soonest first, each paired with an
    answerable item where one was eagerly resolved — a flashcard normally, an open question
    where the component keeps failing (see ``session_runner.due_review_items`` and the
    ``reviews_due_item_limit`` cost bound).

    Administrator access resolves the same items under the configured cost bound; the
    authenticated request records its action intent before this endpoint runs.
    """
    limit = get_settings().reviews_due_item_limit
    pairs = await session_runner_svc.due_review_items(
        session, llm, learner_id=learner.id, item_limit=limit
    )
    return [
        ReviewItemRead(
            kc_id=review.kc_id,
            due_at=review.due_at,
            ability=review.ability,
            uncertainty=review.uncertainty,
            kind=review.kind,
            item=svc.item_to_read(item) if item is not None else None,
        )
        for review, item in pairs
    ]
