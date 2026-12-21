"""Offering to check the likeliest prerequisite after a failed answer (W3, built in W4).

A failure says little about which prerequisite is missing, so W3 spreads only a little blame
and leaves the rest to a probe: "this may be down to X, want to check it?". The probe is
offered by default and runs by itself only when the learner has switched ``auto_probe`` on.
Guru never switches it on: once the steering belief is fairly sure the learner likes Guru to
take the initiative, the offer also suggests the switch, once, and the learner decides.

A probe is an ordinary practice question on the prerequisite, so its answer is measured
evidence through the usual grading path. What the learner does with an offer is recorded and
read by the steering belief.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import mastery, propagation
from app.learning.grading import GradeResult
from app.learning.posterior import band
from app.learning.prerequisites import normalise
from app.llm import LLMClient
from app.llm.attribution import metered
from app.models.assessment import EvidenceKind, Item, ItemType
from app.models.knowledge import KC, Topic
from app.models.learning import LearningEvent
from app.models.lesson_plan import LessonPlan
from app.models.profile import ProfileDimension
from app.schemas.assessment import ProbeOfferRead
from app.services import knowledge as knowledge_svc
from app.services import lesson_plan as lesson_plan_svc
from app.services import preferences as preferences_svc
from app.services import session_runner

log = structlog.get_logger(__name__)

STEERING_SWITCH_MEAN = 0.7
"""How strongly the steering belief must lean toward Guru leading, once fairly sure, before an
offer also suggests switching ``auto_probe`` on. Uncalibrated."""

PROBE_REOFFER_DAYS = 7.0
"""After a probe on a route was taken, how long before the same route is offered again."""

PROBE_ITEM_TYPE = ItemType.SHORT
"""A written answer says more about a gap than a choice does, as for detours."""

Decision = Literal["accept", "decline"]


@dataclass(frozen=True)
class ProbeOffer:
    offer_id: uuid.UUID
    blocked_kc_id: uuid.UUID
    kc_id: uuid.UUID
    kc_name: str
    auto: bool
    offer_auto_switch: bool


class OfferNotFound(LookupError):
    pass


class OfferAlreadyDecided(Exception):
    """The learner already gave a different answer to this offer."""


async def _routes(
    session: AsyncSession, learner_id: uuid.UUID, blocked_kc_id: uuid.UUID
) -> tuple[set[uuid.UUID], dict[uuid.UUID, datetime], bool]:
    """``(closed, recent, switch_offered)``: prerequisites never to offer again (declined, or
    offered and unanswered), when each was last taken, and whether the switch was suggested."""
    rows = (
        await session.execute(
            select(
                LearningEvent.id,
                LearningEvent.event_type,
                LearningEvent.kc_id,
                LearningEvent.payload,
                LearningEvent.created_at,
            )
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.event_type.in_(
                    (mastery.PROBE_OFFER_EVENT, mastery.PROBE_RESPONSE_EVENT)
                ),
            )
            .order_by(LearningEvent.created_at, LearningEvent.id)
        )
    ).all()
    offers: dict[uuid.UUID, uuid.UUID] = {}
    open_offers: set[uuid.UUID] = set()
    closed: set[uuid.UUID] = set()
    recent: dict[uuid.UUID, datetime] = {}
    switch_offered = False
    for event_id, event_type, kc_id, payload, at in rows:
        if event_type == mastery.PROBE_OFFER_EVENT:
            switch_offered = switch_offered or payload.get("switch_offered") is True
            if kc_id == blocked_kc_id:
                prereq = uuid.UUID(payload["prereq_kc_id"])
                offers[event_id] = prereq
                open_offers.add(event_id)
            continue
        try:
            offer_id = uuid.UUID(str(payload.get("offer_id")))
        except ValueError:
            continue  # a payload written by hand or by a future shape; not a reason to fail
        if offer_id not in offers:
            continue
        open_offers.discard(offer_id)
        prereq = offers[offer_id]
        if payload.get("decision") == "decline":
            closed.add(prereq)
        else:
            recent[prereq] = at
    closed |= {offers[o] for o in open_offers}
    return closed, recent, switch_offered


async def _open_detours(session: AsyncSession, learner_id: uuid.UUID) -> set[tuple[str, str]]:
    plans = (
        await session.scalars(select(LessonPlan.steps).where(LessonPlan.learner_id == learner_id))
    ).all()
    return {key for steps in plans for key in lesson_plan_svc.open_detour_keys(steps or [])}


async def _likeliest(
    session: AsyncSession,
    learner_id: uuid.UUID,
    blocked_kc_id: uuid.UUID,
    candidates: list[uuid.UUID],
    edge_weight: dict[uuid.UUID, float],
    names: dict[uuid.UUID, str],
) -> uuid.UUID:
    """The grader's named prerequisite if it is among them, else the one W3 would blame most."""
    struggle = await mastery.recent_struggle(
        session, learner_id, blocked_kc_id, threshold=get_settings().detour_failure_threshold
    )
    if struggle.diagnosed_prerequisite:
        named = normalise(struggle.diagnosed_prerequisite)
        for kc_id in candidates:
            if normalise(names.get(kc_id, "")) == named:
                return kc_id
    standings = await mastery.kc_standings(session, learner_id, candidates)
    return max(
        candidates,
        key=lambda kc_id: (
            propagation.blame_mass(
                standings[kc_id].combined.uncertainty, edge_weight.get(kc_id, 1.0)
            ),
            str(kc_id),
        ),
    )


async def _steering_leans_to_guru(session: AsyncSession, learner_id: uuid.UUID) -> bool:
    row = await session.scalar(
        select(ProfileDimension).where(
            ProfileDimension.learner_id == learner_id, ProfileDimension.key == "steering"
        )
    )
    return (
        row is not None
        and band(row.uncertainty) == "fairly sure"
        and isinstance(row.value, int | float)
        and row.value >= STEERING_SWITCH_MEAN
    )


async def offer_after_answer(
    session: AsyncSession, learner_id: uuid.UUID, *, kc_ids: list[uuid.UUID], score: float
) -> ProbeOffer | None:
    """Offer a probe after a failed answer, or ``None``. Commits what it records.

    Not offered when the answer passed, when no tagged component has a prerequisite left to
    suspect (mastered, declined, offered and unanswered, recently probed, or already an open
    detour), or after a self-rating, which never reaches here.
    """
    if score >= get_settings().detour_failure_threshold:
        return None
    now = datetime.now(UTC).replace(tzinfo=None)
    detours = await _open_detours(session, learner_id)
    for blocked in kc_ids:
        edges = await knowledge_svc.list_prerequisites(session, blocked)
        if not edges:
            continue
        closed, recent, switch_offered = await _routes(session, learner_id, blocked)
        cutoff = now - timedelta(days=PROBE_REOFFER_DAYS)
        candidates = [
            e.prereq_kc_id
            for e in edges
            if e.prereq_kc_id not in closed
            and recent.get(e.prereq_kc_id, cutoff) <= cutoff
            and (str(e.prereq_kc_id), str(blocked)) not in detours
        ]
        mastered = await lesson_plan_svc.mastered_kc_ids(session, learner_id, candidates)
        candidates = [kc_id for kc_id in candidates if kc_id not in mastered]
        if not candidates:
            continue
        names = {kc.id: kc.name for kc in await knowledge_svc.get_kcs(session, candidates)}
        prereq = await _likeliest(
            session,
            learner_id,
            blocked,
            candidates,
            {e.prereq_kc_id: e.weight for e in edges},
            names,
        )
        subject_id = await session.scalar(
            select(Topic.subject_id).join(KC, KC.topic_id == Topic.id).where(KC.id == blocked)
        )
        setting = (await preferences_svc.effective(session, learner_id, subject_id))["auto_probe"]
        auto = setting.value == "on"
        suggest = (
            not auto and not switch_offered and await _steering_leans_to_guru(session, learner_id)
        )
        offer = LearningEvent(
            id=uuid.uuid4(),
            learner_id=learner_id,
            kc_id=blocked,
            event_type=mastery.PROBE_OFFER_EVENT,
            payload={
                "prereq_kc_id": str(prereq),
                "auto": auto,
                "switch_offered": suggest,
            },
        )
        session.add(offer)
        if auto:
            session.add(_response(learner_id, offer, "auto"))
        await session.commit()
        return ProbeOffer(offer.id, blocked, prereq, names.get(prereq, ""), auto, suggest)
    return None


async def offer_for_grade(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    kc_ids: list[uuid.UUID],
    result: GradeResult,
) -> ProbeOfferRead | None:
    """``offer_after_answer`` for a graded answer, wherever it was given. Best-effort: the grade
    has committed, and a failed offer must not turn it into an error. A self-rating, or a photo
    that could not be marked, is not evidence of a gap (S56, W8)."""
    if not result.recorded or result.evidence_kind is EvidenceKind.SELF_REPORTED:
        return None
    try:
        offer = await offer_after_answer(session, learner_id, kc_ids=kc_ids, score=result.score)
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


def _response(learner_id: uuid.UUID, offer: LearningEvent, decision: str) -> LearningEvent:
    return LearningEvent(
        learner_id=learner_id,
        kc_id=offer.kc_id,
        event_type=mastery.PROBE_RESPONSE_EVENT,
        payload={
            "offer_id": str(offer.id),
            "prereq_kc_id": offer.payload["prereq_kc_id"],
            "decision": decision,
        },
    )


@metered("probe_item", learner="learner_id")
async def decide(
    session: AsyncSession,
    learner_id: uuid.UUID,
    offer_id: uuid.UUID,
    decision: Decision,
    llm: LLMClient,
) -> tuple[uuid.UUID, Item | None]:
    """Record the learner's answer to an offer; on accept, the question that checks the gap.

    Asking again with the same answer repeats it rather than recording it twice, so a retry is
    safe; accepting a probe that ran by itself just returns its question. A different answer to
    one already given raises ``OfferAlreadyDecided``.
    """
    offer = await session.scalar(
        select(LearningEvent).where(
            LearningEvent.id == offer_id,
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type == mastery.PROBE_OFFER_EVENT,
        )
    )
    if offer is None:
        raise OfferNotFound(offer_id)
    previous = await session.scalar(
        select(LearningEvent.payload["decision"].astext).where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type == mastery.PROBE_RESPONSE_EVENT,
            LearningEvent.payload["offer_id"].astext == str(offer_id),
        )
    )
    taken = {"accept", "auto"}
    if previous is not None and (previous in taken) != (decision == "accept"):
        raise OfferAlreadyDecided(offer_id)
    if previous is None:
        session.add(_response(learner_id, offer, decision))
        await session.commit()
    prereq_id = uuid.UUID(offer.payload["prereq_kc_id"])
    if decision != "accept":
        return prereq_id, None
    kc = await knowledge_svc.get_kc(session, prereq_id)
    if kc is None:
        return prereq_id, None
    item = await session_runner.item_for_kc(
        session,
        llm,
        learner_id=learner_id,
        kc=kc,
        preferred_type=PROBE_ITEM_TYPE,
        target_difficulty=await session_runner.practice_target_for_kc(
            session, learner_id=learner_id, kc_id=prereq_id
        ),
    )
    return prereq_id, item
