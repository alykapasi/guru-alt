"""Filling in a branch of a coarse map (W6): when the learner opens it, or the plan runs low.

Only that branch is added. Its components join the learner's plan at the end of the objective,
so what they were already working through does not move.
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import prerequisites
from app.learning.curriculum_map import Branch, expand_branch
from app.llm import LLMClient
from app.llm.attribution import attributed, metered
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.lesson_plan import LessonPlan
from app.services import knowledge, lesson_plan

log = structlog.get_logger(__name__)

CLAIM = timedelta(minutes=5)
"""How long one attempt holds a branch. Longer than a model call may take, so a second request
cannot pay for the same branch, and short enough that a crashed worker does not strand it."""

LOW_PLAN_STEPS = 2
"""With this many new components or fewer left to do, the next branch is mapped ahead."""

BranchEnqueuer = Callable[[uuid.UUID], Awaitable[None]]


class AlreadyMapping(Exception):
    """Another request is mapping this branch now."""


class BranchFailed(Exception):
    """The model gave nothing usable. The branch stays unmapped and can be tried again."""


async def _claim(session: AsyncSession, topic_id: uuid.UUID) -> bool:
    now = datetime.now(UTC)
    claimed = await session.scalar(
        update(Topic)
        .where(
            Topic.id == topic_id,
            Topic.mapped.is_(False),
            or_(Topic.expanding_at.is_(None), Topic.expanding_at < now - CLAIM),
        )
        .values(expanding_at=now)
        .returning(Topic.id)
    )
    await session.commit()
    return claimed is not None


@metered("curriculum")
async def expand(session: AsyncSession, llm: LLMClient, topic_id: uuid.UUID) -> Topic:
    """Map one branch, in one model call. A branch already mapped is returned as it is."""
    topic = await session.get_one(Topic, topic_id, populate_existing=True)
    if topic.mapped:
        return topic
    if not await _claim(session, topic_id):
        await session.refresh(topic)
        if topic.mapped:
            return topic
        raise AlreadyMapping
    try:
        await _fill(session, llm, topic_id)
    except BaseException:
        await session.rollback()
        await session.execute(update(Topic).where(Topic.id == topic_id).values(expanding_at=None))
        await session.commit()
        raise
    return await session.get_one(Topic, topic_id, populate_existing=True)


async def _fill(session: AsyncSession, llm: LLMClient, topic_id: uuid.UUID) -> None:
    topic = await session.get_one(Topic, topic_id)
    subject = await session.get_one(Subject, topic.subject_id)
    owner = subject.owner_learner_id
    topics = await knowledge.list_topics(session, subject.id)
    existing = list(await knowledge.list_kcs_for_subject(session, subject.id))
    named = [(str(kc.id), kc.name) for kc in existing]
    goal, left_out = subject.goal or subject.name, subject.left_out or ""
    branches = [Branch(t.name, t.description or "") for t in topics]
    branch = Branch(topic.name, topic.description or "")
    await session.commit()  # nothing is held open while the model answers

    with attributed(learner_id=owner):
        found = await expand_branch(
            llm,
            goal=goal,
            branches=branches,
            branch=branch,
            existing=[name for _, name in named],
            left_out=left_out,
        )
    if found is None:
        raise BranchFailed

    topic = await session.get_one(Topic, topic_id, with_for_update=True, populate_existing=True)
    if topic.mapped:
        return  # the claim lapsed and another attempt finished first
    added: list[KC] = []
    slugs: set[str] = set()
    for new in found:
        slug = knowledge.free_slug(new.name, slugs)
        concept = await knowledge.resolve_concept(session, new.name)
        kc = KC(
            topic_id=topic_id,
            slug=slug,
            name=new.name,
            description=new.description or None,
            concept_id=concept.id if concept else None,
            evidence=new.evidence,
            criteria=list(new.criteria) or None,
        )
        session.add(kc)
        added.append(kc)
    await session.flush()

    index, _ = prerequisites.index_by_name([*named, *((str(kc.id), kc.name) for kc in added)])
    wanted = [
        (prereq, str(kc.id))
        for kc, new in zip(added, found, strict=True)
        for prereq in prerequisites.resolve(str(kc.id), new.requires, index)[0]
    ]
    # Every edge ends at a new component, so a ring can only be among the new ones.
    kept, dropped = prerequisites.acyclic(wanted)
    if dropped:
        log.warning("branches.cyclic_prerequisites_dropped", count=len(dropped))
    for prereq, dependent in dict.fromkeys(kept):
        session.add(KCEdge(prereq_kc_id=uuid.UUID(prereq), kc_id=uuid.UUID(dependent)))
    topic.mapped = True
    topic.expanding_at = None
    await session.flush()
    if owner is not None:
        await _extend_plan(session, owner, subject.id, added, kept)
    await session.commit()
    if owner is not None:
        await lesson_plan.revise_plan(session, learner_id=owner, subject_id=subject.id)


async def _extend_plan(
    session: AsyncSession,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    added: list[KC],
    edges: list[tuple[str, str]],
) -> None:
    """Put the new components at the end of the plan's objective, prerequisites first."""
    plan = await session.scalar(
        select(LessonPlan)
        .where(LessonPlan.learner_id == learner_id, LessonPlan.subject_id == subject_id)
        .with_for_update()
    )
    if plan is None:
        return
    ordered = lesson_plan.engine.topo_sort(
        [kc.id for kc in added],
        [lesson_plan.engine.Edge(uuid.UUID(a), uuid.UUID(b)) for a, b in edges],
        {kc.id: i for i, kc in enumerate(added)},
    )
    have = set(plan.objective_kc_ids)
    plan.objective_kc_ids = [
        *plan.objective_kc_ids,
        *(str(kc_id) for kc_id in ordered if str(kc_id) not in have),
    ]


async def next_unmapped(session: AsyncSession, subject_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(
        select(Topic.id)
        .where(Topic.subject_id == subject_id, Topic.mapped.is_(False))
        .order_by(Topic.position.nulls_last(), Topic.slug)
        .limit(1)
    )


def running_low(plan: LessonPlan) -> bool:
    """Few enough new components left that the next branch should be ready before they finish."""
    planned = {s["kc_id"] for s in plan.steps if s["step_type"] == "new"}
    left = sum(1 for s in plan.steps if s["step_type"] == "new" and s["status"] != "done")
    return left + sum(1 for k in plan.objective_kc_ids if k not in planned) <= LOW_PLAN_STEPS


async def map_ahead(session: AsyncSession, enqueue: BranchEnqueuer, plan: LessonPlan) -> None:
    """Queue the next branch if this plan is running low and one is waiting. Best effort."""
    if not running_low(plan):
        return
    subject = await session.get(Subject, plan.subject_id)
    if subject is None or subject.owner_learner_id != plan.learner_id:
        return
    waiting = await next_unmapped(session, plan.subject_id)
    if waiting is None:
        return
    topic = await session.get_one(Topic, waiting)
    if topic.expanding_at is not None and topic.expanding_at > datetime.now(UTC) - CLAIM:
        return
    try:
        await enqueue(plan.subject_id)
    except Exception:
        log.exception("branches.enqueue_failed", subject_id=str(plan.subject_id))


async def map_next(session: AsyncSession, llm: LLMClient, subject_id: uuid.UUID) -> Topic | None:
    """Map the next branch in the background. ``None`` when there was nothing to do or the
    model gave nothing usable; the plan asks again the next time it is read."""
    subject = await session.get(Subject, subject_id)
    if subject is None or subject.owner_learner_id is None:
        return None
    plan = await session.scalar(
        select(LessonPlan).where(
            LessonPlan.subject_id == subject_id,
            LessonPlan.learner_id == subject.owner_learner_id,
        )
    )
    # A job queued twice finds the first one's branch in the plan, and stops here.
    if plan is None or not running_low(plan):
        return None
    topic_id = await next_unmapped(session, subject_id)
    if topic_id is None:
        return None
    try:
        with attributed(background=True):
            return await expand(session, llm, topic_id)
    except AlreadyMapping:
        return None
    except BranchFailed:
        # Held for a while: the plan is read after every answer, and each read would otherwise
        # pay for another try. The learner can still open the branch once the claim lapses.
        await _claim(session, topic_id)
        return None
