"""The lesson plan: DB-facing orchestration around the pure policy layer.

Mirrors ``mastery.py``/``profile.py``'s split from their pure/LLM logic — the graph
algorithms and step-revision policy live in ``app.learning.lesson_plan``; this module owns
the I/O (candidate KCs, mastery, profile, persistence).

Two entry points with very different cost: ``generate_lesson_plan`` is the expensive,
on-demand path (an LLM call for objective selection, plus prerequisite-closure/topo-sort);
``revise_plan`` is the cheap, auto-triggered path (no LLM, no topo-sort recompute) that keeps
an *existing* plan's status/order/hints current as evidence arrives (graded answers, due
reviews, profile shifts) — see ``app.learning.lesson_plan.revise_steps``.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, cast

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import lesson_plan as engine
from app.learning import mastery, prerequisites, propagation, skills, starting_point
from app.learning.mastery_policy import Stakes
from app.learning.modality import Modality, criteria_of, judged, parse_modality
from app.learning.placement_inference import KCCandidate
from app.learning.posterior import seeded_rng
from app.llm import LLMClient
from app.llm.attribution import metered
from app.models.knowledge import KC, Subject, Topic
from app.models.lesson_plan import LessonPlan
from app.schemas.lesson_plan import GoalStatusRead, LessonPlanRead
from app.services import concept_links as concept_links_svc
from app.services import knowledge as knowledge_svc
from app.services import preferences as preferences_svc
from app.services import profile as profile_svc

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class PlanGroundingContext:
    """The learner's current active step, shaped for folding into a tutor-turn system prompt
    (and, via ``kc_id``, for the session runner to resolve a practice item)."""

    subject_name: str
    kc_id: uuid.UUID
    kc_name: str
    step_type: engine.StepType
    target_difficulty: float | None
    hint_density: str | None
    preferred_item_type: str | None
    # A provisional component (S24): practice asks before it explains.
    check_first: bool = False
    # A delayed retention check (S14): practice asks before it explains, with a written question.
    retention_check: bool = False
    # A transfer check (S14): asked cold, in a setting it was never practised in.
    transfer_check: bool = False
    # How to teach a component shown by doing it (W8). Empty for a written one.
    skill_note: str = ""


async def _get_plan(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> LessonPlan | None:
    return await session.scalar(
        select(LessonPlan).where(
            LessonPlan.learner_id == learner_id, LessonPlan.subject_id == subject_id
        )
    )


async def plans_with_open_steps_on(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Subject ids of this learner's plans carrying an OPEN detour step on any of ``kc_ids``.

    An external detour step for a foreign prerequisite (S24) lives in the plan of the subject
    it *blocks*, not the subject that owns the prerequisite KC — so
    ``knowledge.subjects_for_kcs`` (which resolves a KC to the subject that owns it) never
    reaches that plan. Without this, answering the prerequisite mastered it but never revised
    the plan whose active step it was, and that plan's active step stayed the prerequisite
    forever. A learner has few plans, so a scan of them all is simplest — and plenty fast —
    next to a JSONB containment query on ``LessonPlan.steps``.
    """
    ids = {str(kc_id) for kc_id in kc_ids}
    if not ids:
        return set()
    plans = await session.scalars(select(LessonPlan).where(LessonPlan.learner_id == learner_id))
    return {
        plan.subject_id
        for plan in plans
        if any(
            step.get("step_type") == "detour"
            and step.get("status") in engine.OPEN_DETOUR_STATUSES
            and step.get("kc_id") in ids
            for step in plan.steps
        )
    }


async def mastered_kc_ids(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of ``kc_ids`` the learner has demonstrated well enough to move on from.

    The planner's "mastered", at the bar for the subject's stakes. It is not the claim the
    learner is shown (``KCStanding.status``), which also needs unaided evidence over time (W5).

    Public because it is the one definition planning uses, and a second caller
    (``app.services.checkpoints``, deciding whether a paused question is still worth asking)
    re-implementing the comparison would give the planner and the resumer the power to
    disagree about whether a learner had finished something.

    It needs ability evidence at the bar, and seeds never reach the estimate it reads. This
    asks about *now* on purpose — retention and freshness belong to the goal's question, not
    the planner's, and a planner that waited days for a second demonstration could never
    finish a step.

    It also means the planner never reopens a component for being old. Decay caps uncertainty
    and never lowers ability, so a component measured well above the bar stays mastered here
    however long ago that was. That is deliberate: staleness is reported, by ``goal_status``,
    not acted on, and re-surfacing idle material is FSRS's due-review scheduling.

    A provisional component (a head start carried over a concept link, not yet confirmed here
    — S24) is never mastered.
    """
    ids = list(kc_ids)
    if not ids:
        return set()
    standings = await mastery.kc_standings(session, learner_id, ids)
    return {kc_id for kc_id, standing in standings.items() if standing.ready}


async def goal_status(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    objective_kc_ids: Sequence[str],
    closed_at: datetime | None,
    now: datetime | None = None,
) -> GoalStatusRead:
    """What the learner has demonstrated toward this goal, and how current it still is.

    Achievement deliberately ignores freshness. If it did not, a long objective could never
    be achieved: the first component learned would go stale before the last was reached, and
    the goal would sit permanently one component short with no way to catch up. Historical
    achievement and stale current evidence are two different things V0_DECISIONS asks for,
    and the learner is shown both.
    """
    now = now or datetime.now(UTC)
    kc_ids = [uuid.UUID(kc_id) for kc_id in objective_kc_ids]
    if not kc_ids:
        return GoalStatusRead(
            objective_kc_count=0,
            achieved_kc_count=0,
            current_kc_count=0,
            stale_kc_count=0,
            achieved_at=None,
            closed_at=closed_at,
        )
    settings = get_settings()
    max_age = timedelta(days=settings.goal_evidence_max_age_days)
    standings = await mastery.kc_standings(session, learner_id, kc_ids, now=now)

    achieved_dates = [s.achieved_at for s in standings.values() if s.achieved_at is not None]
    current = 0
    stale = 0
    for standing in standings.values():
        if standing.measured_at is None or standing.provisional:
            continue
        if now - standing.measured_at <= max_age:
            # Decayed to now: "can they do this today".
            current += int(standing.ready)
        else:
            # As of the measurement: "we saw them do this, and it was a long time ago".
            stale += int(standing.at_measurement.conservative >= standing.policy.bar)
    return GoalStatusRead(
        objective_kc_count=len(kc_ids),
        achieved_kc_count=len(achieved_dates),
        current_kc_count=current,
        stale_kc_count=stale,
        # The goal is achieved only when every component is, and it is dated by the last one
        # to arrive — the moment the whole objective was first true at once.
        achieved_at=max(achieved_dates) if len(achieved_dates) == len(kc_ids) else None,
        closed_at=closed_at,
    )


async def plan_read(
    session: AsyncSession, plan: LessonPlan, *, now: datetime | None = None
) -> LessonPlanRead:
    """The API's view of a plan, including a freshly computed goal status.

    Assembled here rather than in the routes so the two that return a plan cannot drift into
    reporting different things, and returned as the schema rather than folded onto the ORM
    object so nothing downstream mistakes a computed status for a stored column.
    """
    status = await goal_status(
        session,
        learner_id=plan.learner_id,
        objective_kc_ids=plan.objective_kc_ids,
        closed_at=plan.goal_closed_at,
        now=now,
    )
    guidance = await preferences_svc.guidance_for(session, plan.learner_id, plan.subject_id)
    return LessonPlanRead.model_validate(plan).model_copy(
        update={"goal_status": status, "guidance": guidance}
    )


async def set_goal_closed(
    session: AsyncSession, *, learner_id: uuid.UUID, subject_id: uuid.UUID, closed: bool
) -> LessonPlan | None:
    """Record or withdraw the learner's closure of this plan's goal.

    Touches one column and nothing else — no estimate, no achievement, no step status. A
    closed goal is still computed and still reported in full; the UI leads with the closure,
    the engine does not know about it.
    """
    plan = await _get_plan(session, learner_id, subject_id)
    if plan is None:
        return None
    plan.goal_closed_at = datetime.now(UTC) if closed else None
    await session.commit()
    await session.refresh(plan)
    return plan


class DueReviews(NamedTuple):
    """This subject's due reviews, soonest first, and which of them are retention or transfer
    checks (S14). A KC is in at most one of the two sets; a retention check wins."""

    kc_ids: list[uuid.UUID]
    retention_checks: frozenset[uuid.UUID]
    transfer_checks: frozenset[uuid.UUID] = frozenset()


async def _due_review_kc_ids(
    session: AsyncSession,
    learner_id: uuid.UUID,
    subject_kc_ids: set[uuid.UUID],
    *,
    now: datetime | None = None,
) -> DueReviews:
    """FSRS reviews and delayed retention and transfer checks (S14), soonest-due first,
    filtered to this subject's KCs (every source is global). A KC due several ways is one
    entry, at its earliest date."""
    reviews = await mastery.due_reviews(session, learner_id, now=now)
    # Only this subject's components (S62): a learner with fifteen subjects revised one plan by
    # reading the evidence for all of them and throwing fourteen-fifteenths away.
    retention, transfer = await mastery.due_checks(
        session, learner_id, kc_ids=subject_kc_ids, now=now
    )
    earliest: dict[uuid.UUID, datetime] = {}
    for kc_id, due_at in [(r.kc_id, r.due_at) for r in reviews] + [
        (c.kc_id, c.due_at) for c in [*retention, *transfer]
    ]:
        if kc_id not in subject_kc_ids:
            continue
        when = mastery.naive_utc(due_at)
        earliest[kc_id] = min(when, earliest.get(kc_id, when))
    retention_ids = frozenset(c.kc_id for c in retention if c.kc_id in subject_kc_ids)
    return DueReviews(
        kc_ids=sorted(earliest, key=lambda kc_id: earliest[kc_id]),
        retention_checks=retention_ids,
        transfer_checks=frozenset(c.kc_id for c in transfer if c.kc_id in subject_kc_ids)
        - retention_ids,
    )


async def _scaffolding(session: AsyncSession, learner_id: uuid.UUID) -> engine.ScaffoldingHints:
    snapshot = await profile_svc.get_snapshot(session, learner_id)
    values = {d.key: d.value for d in snapshot}
    beliefs = {d.key: d.belief for d in snapshot if d.belief is not None}
    # Seeded by learner and UTC day (W1): a plan is revised on every graded answer, and a fresh
    # draw each time would flip a parameter mid-session. A day stays stable; tomorrow explores.
    rng = seeded_rng(learner_id, datetime.now(UTC).date().isoformat())
    return engine.scaffolding_from_profile(values, beliefs=beliefs, rng=rng)


def open_detour_keys(steps: Iterable[Any]) -> set[tuple[str, str]]:
    """``(prerequisite, blocked)`` for every detour step still open — taken (pending/active)
    or merely offered (proposed); see ``engine.OPEN_DETOUR_STATUSES``.

    Compared either side of a revision to tell a detour that was *inserted* from one that was
    merely decided: ``revise_steps`` drops a detour whose step is already open, whose KC has
    since been mastered, or — for a stale proposal — whose blocked step already closed some
    other way (``S11`` pruning), and a decision that changed nothing is not something the
    learner was sent on.
    """
    return {
        (str(step.get("kc_id")), str(step.get("detour_for")))
        for step in steps
        if step.get("step_type") == "detour" and step.get("status") in engine.OPEN_DETOUR_STATUSES
    }


def _closed_detours(steps: Iterable[Any]) -> dict[tuple[str, str, str], str]:
    """``(prerequisite, blocked, offered_at) -> outcome`` for every detour step that has
    closed — one entry **per step**, not per route.

    A route closed ``"mastered"`` or ``"disproved"`` is not barred from reopening
    (``mastery.closed_detour_routes`` only closes on skipped), so the learner can be sent back
    to the same ``(prereq, blocked)`` pair a second time. Keying this on the route alone collapsed
    that second step's later close into the first step's dict entry, so the diff in
    ``_apply_revision`` saw no *new* key and silently wrote no event for it — a second skip or
    disproval on a re-detoured route was never remembered.

    ``offered_at`` is what disambiguates the two steps: ``revise_steps`` stamps it on every
    detour insertion, in both guidance modes, and two detours on one route can never be
    inserted in the same revision (the ``already_open`` check), so it is unique per route. A
    fix round 1 attempt used an occurrence index among same-route steps for offers with no
    ``opened_at`` instead — but ``revise_steps`` re-sorts closed steps by their *previous*
    order on every call, so that index was not stable between the "before" and "after" reads
    of the same steps and could itself misattribute a closure. Falling back to ``opened_at``
    (never present without ``offered_at`` on anything written by this code) and then to
    ``""`` only matters for a detour step written before either stamp existed, which reopening
    the route key for is acceptable — those predate proposals entirely.
    """
    closed: dict[tuple[str, str, str], str] = {}
    for step in steps:
        if step.get("step_type") != "detour" or not step.get("detour_outcome"):
            continue
        route = (str(step.get("kc_id")), str(step.get("detour_for")))
        disambiguator = step.get("offered_at") or step.get("opened_at") or ""
        closed[(*route, disambiguator)] = str(step.get("detour_outcome"))
    return closed


def _apply_plan_level_hints(plan: LessonPlan, scaffolding: engine.ScaffoldingHints) -> None:
    plan.pacing = scaffolding.pacing
    plan.example_tags = scaffolding.example_tags


async def _external_detours(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    steps: Sequence[Mapping[str, Any]],
) -> list[engine.Detour]:
    """Prerequisites of this plan's open steps that live in another subject and still need
    teaching (S24): not linked to a component here, not mastered, visible to the learner, and
    not already skipped for that step. What is left is planned as an external detour.

    A skip decided *this* revision is read straight off ``steps`` rather than waiting for
    ``mastery.closed_detour_routes`` to see it: ``decide_detour`` mutates the step to
    ``"skipped"`` before ``_apply_revision`` ever calls this function, but the matching outcome
    event is only written afterwards, from the diff between "before" and the very steps this
    call is helping produce — a DB-only check would still see the route open and hand the
    learner straight back to what they just declined, in the same call that recorded the
    decline. ``closed_detour_routes`` still covers every skip from an *earlier* revision, which
    a freshly generated plan's bare steps (no detour history at all) cannot.
    """
    locally_skipped: dict[uuid.UUID, set[uuid.UUID]] = {}
    for s in steps:
        if s.get("step_type") != "detour" or s.get("detour_outcome") != "skipped":
            continue
        locally_skipped.setdefault(uuid.UUID(str(s.get("detour_for"))), set()).add(
            uuid.UUID(str(s["kc_id"]))
        )
    open_new = {
        uuid.UUID(s["kc_id"])
        for s in steps
        if s["step_type"] == "new" and s["status"] not in ("done", "skipped")
    }
    if not open_new:
        return []
    local = {kc.id for kc in await knowledge_svc.list_kcs_for_subject(session, subject_id)}
    foreign = [
        (e.prereq_kc_id, e.kc_id)
        for e in await knowledge_svc.list_edges_for_subject(session, subject_id)
        if e.prereq_kc_id not in local and e.kc_id in open_new
    ]
    if not foreign:
        return []
    prereq_ids = {prereq for prereq, _ in foreign}
    linked = await concept_links_svc.links_in_effect(session, learner_id, prereq_ids)
    mastered = await mastered_kc_ids(session, learner_id, prereq_ids)
    subjects = {
        kc.id: subject
        for kc, subject in (
            await session.execute(
                select(KC, Subject)
                .join(Topic, KC.topic_id == Topic.id)
                .join(Subject, Topic.subject_id == Subject.id)
                .where(KC.id.in_(prereq_ids))
            )
        ).all()
    }
    out: list[engine.Detour] = []
    closed: dict[uuid.UUID, set[uuid.UUID]] = {}
    for prereq, blocked in foreign:
        if linked.get(prereq, set()) & local or prereq in mastered:
            continue
        subject = subjects.get(prereq)
        if subject is None or not knowledge_svc.is_visible_to(subject, learner_id):
            continue
        if prereq in locally_skipped.get(blocked, set()):
            continue
        if blocked not in closed:
            closed[blocked] = await mastery.closed_detour_routes(session, learner_id, blocked)
        if prereq in closed[blocked]:
            continue
        out.append(
            engine.Detour(
                prereq_kc_id=prereq,
                blocked_kc_id=blocked,
                reason=engine.DETOUR_EXTERNAL,
                source_subject_id=subject.id,
                source_subject_name=subject.name,
            )
        )
    return out


async def local_edges(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> list[engine.Edge]:
    """The prerequisites that order this subject's plan, with nothing cyclic in them.

    Validated before the order is relied on (S23): a stored cycle is not hypothetical, and
    dropping the closing edges leaves an order justified by the constraints that remain, rather
    than one ``topo_sort`` invented for components it could not place.

    A prerequisite living in another subject cannot be ordered *inside* this plan directly —
    the plan is a sequence of this subject's components. Three things can happen to it (S24):
    linked to a component here the learner has accepted (``links_in_effect``), it orders the
    plan through that local equivalent, exactly like a local edge; otherwise it is planned
    separately as an external detour (``_external_detours``); and where even that is not
    possible (mastered, not visible, already declined) it is absent from the plan. Carrying the
    bare edge into the closure put a KC with no tiebreak entry into the sort and raised
    ``TypeError``. What is dropped is reported by ``knowledge.cross_subject_prerequisites``:
    which subject should absorb the other's component is a curriculum decision.
    """
    local = {kc.id for kc in await knowledge_svc.list_kcs_for_subject(session, subject_id)}
    stored = await knowledge_svc.list_edges_for_subject(session, subject_id)
    pairs = [(e.prereq_kc_id, e.kc_id) for e in stored if e.prereq_kc_id in local]
    foreign = [e for e in stored if e.prereq_kc_id not in local]
    if foreign:
        log.info(
            "lesson_plan.cross_subject_prerequisites_dropped",
            subject_id=str(subject_id),
            dropped=[(str(e.prereq_kc_id), str(e.kc_id)) for e in foreign],
        )
        linked = await concept_links_svc.links_in_effect(
            session, learner_id, {e.prereq_kc_id for e in foreign}
        )
        pairs += [
            (equivalent, e.kc_id)
            for e in foreign
            for equivalent in sorted(linked.get(e.prereq_kc_id, set()) & local)
        ]
    kept, dropped = prerequisites.acyclic(pairs)
    if dropped:
        log.warning(
            "lesson_plan.cyclic_prerequisites_dropped",
            subject_id=str(subject_id),
            dropped=[(str(prereq), str(dependent)) for prereq, dependent in dropped],
        )
    return [engine.Edge(prereq_kc_id=prereq, kc_id=dependent) for prereq, dependent in kept]


class _Readiness(NamedTuple):
    """What decides which component comes next (W7)."""

    edges: list[engine.Edge]
    passed_over: dict[uuid.UUID, engine.PassedOver]
    test_out: set[uuid.UUID]
    likely: set[uuid.UUID]


async def _readiness(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    kc_ids: Sequence[uuid.UUID],
) -> _Readiness:
    """What the plan may pass over, and why: where the starting probe placed the learner, and
    components they keep getting right alone. Neither is a claim of mastery, and both are read
    fresh, so a later miss brings an easy component back. A skill Guru has no way to check (W8)
    is passed over once the learner says it went well, or the plan would wait on it for ever."""
    settings = get_settings()
    placed = await starting_point.result(session, learner_id, subject_id)
    easy = await mastery.on_a_run(
        session,
        learner_id,
        kc_ids,
        threshold=settings.detour_failure_threshold,
        passes=settings.jump_forward_passes,
    )
    standings = await mastery.kc_standings(session, learner_id, kc_ids)
    passed_over: dict[uuid.UUID, engine.PassedOver] = {}
    if placed is not None:
        passed_over.update(dict.fromkeys(placed.placed, "placed"))
    passed_over.update(dict.fromkeys(easy, "easy"))
    unseen = [k for k, s in standings.items() if not judged(s.modality)]
    said_well = await mastery.reported_well(session, learner_id, unseen)
    passed_over.update(dict.fromkeys(said_well, "reported"))
    done = {k for k, s in standings.items() if s.modality is not Modality.WRITTEN}
    return _Readiness(
        edges=await local_edges(session, learner_id, subject_id),
        passed_over=passed_over,
        test_out=(easy | (set(placed.test_out) if placed is not None else set())) - done,
        likely={k for k, s in standings.items() if s.combined.conservative >= s.policy.bar},
    )


@metered("lesson_plan", learner="learner_id")
async def generate_lesson_plan(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    goal: str | None,
) -> LessonPlan:
    """Regenerate a learner's plan for a subject from scratch (query-or-create; replaces
    ``goal``/``steps``/the plan-level hints in place — no versioning)."""
    kcs = list(await knowledge_svc.list_kcs_for_subject(session, subject_id))
    # list_kcs_for_subject already orders by (topic.slug, kc.slug); reuse that order as the
    # topo-sort tiebreak rather than re-deriving it (and re-touching kc.topic, unloaded here).
    tiebreak = {kc.id: i for i, kc in enumerate(kcs)}
    all_kc_ids = set(tiebreak)

    target_ids = all_kc_ids
    if goal and kcs:
        candidates = [KCCandidate(id=kc.id, name=kc.name, description=kc.description) for kc in kcs]
        selected, _usage = await engine.select_objectives(llm, goal, candidates)
        if selected:
            target_ids = set(selected)

    edges = await local_edges(session, learner_id, subject_id)
    closure = engine.prerequisite_closure(target_ids, edges)
    # The whole objective is recorded; only its first window becomes steps. revise_plan pulls
    # the rest in as work completes, so the target — which topo-sorts last — is still reached.
    objective = engine.topo_sort(closure, edges, tiebreak)
    kc_order = objective[: get_settings().lesson_plan_max_steps]
    bare_steps = engine.build_initial_steps(kc_order)
    readiness = await _readiness(
        session, learner_id=learner_id, subject_id=subject_id, kc_ids=objective
    )

    # The learner's setting for this subject, else their default (S02). Read from preferences,
    # not the plan row, so a regenerate keeps it (S24) and a change of default reaches it.
    plan = await _get_plan(session, learner_id, subject_id)
    guidance = await preferences_svc.guidance_for(session, learner_id, subject_id)

    mastered = await mastered_kc_ids(session, learner_id, kc_order)
    due_reviews = await _due_review_kc_ids(session, learner_id, all_kc_ids)
    scaffolding = await _scaffolding(session, learner_id)
    provisional = await mastery.provisional_kc_ids(session, learner_id, kc_order)
    steps = engine.revise_steps(
        bare_steps,
        mastered_kc_ids=mastered,
        due_review_kc_ids=due_reviews.kc_ids,
        retention_check_kc_ids=due_reviews.retention_checks,
        transfer_check_kc_ids=due_reviews.transfer_checks,
        scaffolding=scaffolding,
        guidance=guidance,
        external_detours=await _external_detours(
            session, learner_id=learner_id, subject_id=subject_id, steps=bare_steps
        ),
        provisional_kc_ids=provisional,
        passed_over=readiness.passed_over,
        test_out_kc_ids=readiness.test_out,
        edges=readiness.edges,
        likely_kc_ids=readiness.likely,
        choose_next=True,
    )
    steps = await _extend(
        session,
        learner_id=learner_id,
        objective_kc_ids=[str(kc_id) for kc_id in objective],
        steps=steps,
        mastered=mastered,
        due_reviews=due_reviews,
        scaffolding=scaffolding,
        guidance=guidance,
        provisional=provisional,
        readiness=readiness,
        now=datetime.now(UTC),
    )

    if plan is None:
        plan = LessonPlan(learner_id=learner_id, subject_id=subject_id)
        session.add(plan)
    # A regenerate of the *same* goal is a revision, not a new intention, so it keeps the
    # learner's closure. A different goal has not been closed by anyone.
    if plan.goal != goal:
        plan.goal_closed_at = None
    plan.goal = goal
    plan.objective_kc_ids = [str(kc_id) for kc_id in objective]
    plan.steps = cast("list[dict[str, Any]]", steps)
    _apply_plan_level_hints(plan, scaffolding)

    await session.commit()
    await session.refresh(plan)
    return plan


async def _extend(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    objective_kc_ids: Sequence[str],
    steps: list[engine.StepDict],
    mastered: set[uuid.UUID],
    due_reviews: DueReviews,
    scaffolding: engine.ScaffoldingHints,
    guidance: engine.Guidance,
    provisional: set[uuid.UUID],
    readiness: _Readiness,
    now: datetime,
) -> list[engine.StepDict]:
    """Pull in the rest of the objective while there is room for it.

    Repeated, because a component arriving from the deferred tail may already be mastered or
    passed over, which leaves its room free: a learner placed far into a long goal would
    otherwise be handed a window of skipped steps and nothing to do.
    """
    while extension := engine.horizon_extension(
        objective_kc_ids, steps, max_open_steps=get_settings().lesson_plan_max_steps
    ):
        extension_ids = [uuid.UUID(kc_id) for kc_id in extension]
        mastered = mastered | await mastered_kc_ids(session, learner_id, extension_ids)
        # Neither `detour` nor `external_detours`: the pass before this one already inserted
        # them, and re-deciding here would append a second step for the same prerequisite.
        steps = engine.revise_steps(
            [*steps, *engine.build_initial_steps(extension_ids, first=len(steps))],
            mastered_kc_ids=mastered,
            due_review_kc_ids=due_reviews.kc_ids,
            retention_check_kc_ids=due_reviews.retention_checks,
            transfer_check_kc_ids=due_reviews.transfer_checks,
            scaffolding=scaffolding,
            guidance=guidance,
            provisional_kc_ids=provisional,
            passed_over=readiness.passed_over,
            test_out_kc_ids=readiness.test_out,
            edges=readiness.edges,
            likely_kc_ids=readiness.likely,
            now=now,
        )
    return steps


async def _revision_inputs(
    session: AsyncSession, *, learner_id: uuid.UUID, subject_id: uuid.UUID, plan: LessonPlan
) -> tuple[set[uuid.UUID], DueReviews, engine.ScaffoldingHints, set[uuid.UUID]]:
    """The four reads every revision needs: current mastery of this plan's open ``"new"`` and
    ``"detour"`` step KCs, this subject's due reviews, the learner's scaffolding hints, and
    which of those KCs are still provisional — gathered once here so :func:`revise_plan` and
    :func:`decide_detour` do not each read them their own way.

    Detour KCs are included in the mastery read because an external detour's component (S24)
    is never a ``"new"`` step in *this* plan — it lives in another subject — so without this an
    external detour could never close as mastered.

    Returns ``mastered`` rather than folding it into :func:`_apply_revision`'s own work,
    because ``revise_plan`` needs it a step earlier than that — to ask
    :func:`_prerequisite_detour` whether a fresh detour trigger applies at all.
    """
    step_kc_ids = {
        uuid.UUID(step["kc_id"])
        for step in plan.steps
        if step["step_type"] in ("new", "detour") and step["status"] not in ("done", "skipped")
    }
    new_kc_ids = {uuid.UUID(step["kc_id"]) for step in plan.steps if step["step_type"] == "new"}
    all_kc_ids = {kc.id for kc in await knowledge_svc.list_kcs_for_subject(session, subject_id)}
    mastered = await mastered_kc_ids(session, learner_id, new_kc_ids | step_kc_ids)
    due_reviews = await _due_review_kc_ids(session, learner_id, all_kc_ids)
    scaffolding = await _scaffolding(session, learner_id)
    provisional = await mastery.provisional_kc_ids(session, learner_id, step_kc_ids)
    return mastered, due_reviews, scaffolding, provisional


async def revise_plan(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    choose_next: bool = False,
) -> LessonPlan | None:
    """Re-derive an *existing* plan's status/order/hints from current mastery/due-reviews/
    profile — no LLM call, no topo-sort recompute. No-ops (returns ``None``) if the learner
    has no plan for this subject yet; evidence on a subject nobody has planned shouldn't
    create one implicitly.

    Also advances the horizon: components of the objective that did not fit the step cap move
    in as earlier ones finish, so a goal bigger than the cap is worked through rather than
    truncated (:func:`engine.horizon_extension`). And closes any open detour the learner's own
    recent, unassisted evidence has disproved (S11) — see :func:`_apply_revision`.

    ``choose_next`` picks the next component afresh even with one open (W7), for when where to
    start has just been decided. Otherwise a component under way is left alone.
    """
    plan = await _get_plan(session, learner_id, subject_id)
    if plan is None:
        return None

    mastered, due_reviews, scaffolding, provisional = await _revision_inputs(
        session, learner_id=learner_id, subject_id=subject_id, plan=plan
    )

    # Decided against the plan *before* revision, on purpose: the answer that triggered this
    # was given for whatever step was active then, and that is the component the evidence is
    # about. Reading it after revision would ask about a step the learner has not seen.
    detour = await _prerequisite_detour(
        session, learner_id=learner_id, plan=plan, mastered=mastered
    )
    return await _apply_revision(
        session,
        learner_id=learner_id,
        plan=plan,
        mastered=mastered,
        due_reviews=due_reviews,
        scaffolding=scaffolding,
        detour=detour,
        provisional=provisional,
        choose_next=choose_next,
    )


async def _apply_revision(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    plan: LessonPlan,
    mastered: set[uuid.UUID],
    due_reviews: DueReviews,
    scaffolding: engine.ScaffoldingHints,
    detour: engine.Detour | None,
    provisional: set[uuid.UUID],
    outcomes_before: dict[tuple[str, str, str], str] | None = None,
    choose_next: bool = False,
) -> LessonPlan:
    """The revision core shared by :func:`revise_plan` and :func:`decide_detour`: re-derive
    step status/order/hints, close any open detour the learner's own recent evidence has
    disproved, record whatever detour opened or closed as a result, and persist.

    ``detour`` is the *trigger* to insert (or ``None``) — ``decide_detour`` passes ``None``
    since the learner's decision is itself the event driving this revision, not a fresh
    struggle signal to act on. Only that trigger path reads ``plan.steps`` as an "open
    detours, before" snapshot (for the insertion diff below), so only it needs one. Any
    cross-subject prerequisite still owed (S24) is always re-derived from ``plan.steps`` and
    passed as ``external_detours`` on the first ``revise_steps`` call below, whichever caller
    this is — unlike ``detour``, an external is not a fresh signal from one particular turn.

    ``outcomes_before`` defaults to a read of ``plan.steps`` as handed in, which is right for
    ``revise_plan``. ``decide_detour`` passes its own snapshot taken *before* applying
    ``engine.decide_detour`` — by the time ``plan.steps`` reaches here it already carries the
    learner's decision (a skip's own ``detour_outcome``), so reading "before" off it here would
    see the very outcome this call is supposed to be noticing as new.
    """
    guidance = await preferences_svc.guidance_for(session, learner_id, plan.subject_id)
    open_detours_before = open_detour_keys(plan.steps)
    if outcomes_before is None:
        outcomes_before = _closed_detours(plan.steps)
    now = datetime.now(UTC)
    # Every open (taken, not merely offered) detour, keyed by when it began. Disproval only
    # counts evidence from at or after that moment, so an old pass cannot close a new detour.
    opened = {
        uuid.UUID(step["kc_id"]): datetime.fromisoformat(step["opened_at"])
        for step in plan.steps
        if step.get("step_type") == "detour"
        and step.get("status") in ("pending", "active")
        and step.get("opened_at")
    }
    settings = get_settings()
    disproved = await mastery.passed_since(
        session,
        learner_id,
        opened,
        threshold=settings.detour_failure_threshold,
        passes=settings.detour_disprove_passes,
    )

    readiness = await _readiness(
        session,
        learner_id=learner_id,
        subject_id=plan.subject_id,
        kc_ids=list(
            {uuid.UUID(k) for k in plan.objective_kc_ids}
            | {uuid.UUID(s["kc_id"]) for s in plan.steps if s["step_type"] == "new"}
        ),
    )
    revised = engine.revise_steps(
        cast("list[engine.StepDict]", plan.steps),
        mastered_kc_ids=mastered,
        due_review_kc_ids=due_reviews.kc_ids,
        retention_check_kc_ids=due_reviews.retention_checks,
        transfer_check_kc_ids=due_reviews.transfer_checks,
        scaffolding=scaffolding,
        detour=detour,
        external_detours=await _external_detours(
            session, learner_id=learner_id, subject_id=plan.subject_id, steps=plan.steps
        ),
        guidance=guidance,
        disproved_kc_ids=disproved,
        provisional_kc_ids=provisional,
        now=now,
        passed_over=readiness.passed_over,
        test_out_kc_ids=readiness.test_out,
        edges=readiness.edges,
        likely_kc_ids=readiness.likely,
        choose_next=choose_next,
    )
    # Only now is it known which steps this revision finished, and so how much room the
    # horizon has for the rest of the objective. Extending before that would never see any.
    revised = await _extend(
        session,
        learner_id=learner_id,
        objective_kc_ids=plan.objective_kc_ids,
        steps=revised,
        mastered=mastered,
        due_reviews=due_reviews,
        scaffolding=scaffolding,
        guidance=guidance,
        provisional=provisional,
        readiness=readiness,
        now=now,
    )
    # Recorded on *insertion*, not on decision: ``revise_steps`` declines a detour whose step
    # is already open or whose KC turned out to be mastered, and counting a decision that
    # changed nothing would make the cap fire on detours the learner was never sent on.
    if detour is not None:
        inserted = open_detour_keys(revised) - open_detours_before
        if (str(detour.prereq_kc_id), str(detour.blocked_kc_id)) in inserted:
            mastery.record_detour(
                session,
                learner_id=learner_id,
                blocked_kc_id=detour.blocked_kc_id,
                prereq_kc_id=detour.prereq_kc_id,
                reason=detour.reason,
                consecutive_failures=detour.consecutive_failures,
                proposed=guidance == "exploration",
            )
    # Every detour that closed just now — mastered, disproved, or skipped — is a decision
    # about the plan, not evidence about the learner (test_outcomes_are_decisions_not_evidence),
    # and gets its own event distinct from the answers that may have caused it.
    for (prereq, blocked, disambiguator), outcome in _closed_detours(revised).items():
        if (prereq, blocked, disambiguator) not in outcomes_before:
            mastery.record_detour_outcome(
                session,
                learner_id=learner_id,
                blocked_kc_id=uuid.UUID(blocked),
                prereq_kc_id=uuid.UUID(prereq),
                outcome=outcome,
            )

    plan.steps = cast("list[dict[str, Any]]", revised)
    _apply_plan_level_hints(plan, scaffolding)
    plan.revision_pending = False  # whatever was owed, this recomputation covers it

    await session.commit()
    await session.refresh(plan)
    return plan


async def set_guidance(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    guidance: engine.Guidance,
) -> LessonPlan | None:
    """Set how much say the learner has over a prerequisite detour in this subject (S11).

    Writes the learner's guidance preference for the subject (S02); the plan row's own column
    is no longer read. No step is rewritten, so an open proposal or an already-taken detour is
    left exactly as it was (switching modes mid-decision does not retroactively rewrite it).
    The next revision reads the new mode.
    """
    plan = await _get_plan(session, learner_id, subject_id)
    if plan is None:
        return None
    await preferences_svc.set_preference(
        session, learner_id, "guidance", guidance, subject_id=subject_id
    )
    await session.refresh(plan)
    return plan


async def decide_detour(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    prereq_kc_id: uuid.UUID,
    decision: Literal["accept", "skip"],
    now: datetime | None = None,
) -> LessonPlan | None:
    """Apply the learner's decision on an offered or open detour (S11), then run the same
    revision :func:`revise_plan` performs — minus a fresh detour trigger, since this call is
    itself the event driving the revision, not a new struggle signal to act on.

    Raises :class:`engine.DetourNotOpen` when ``prereq_kc_id`` names a detour that is not open,
    or an ``"accept"`` on one that was never offered (the engine's own guard).
    """
    plan = await _get_plan(session, learner_id, subject_id)
    if plan is None:
        return None

    # Snapshotted *before* the decision is applied: a skip stamps its own ``detour_outcome``
    # onto the step below, and reading "before" off the plan after that would see the very
    # outcome this call is meant to notice as new (never recording the event at all).
    outcomes_before = _closed_detours(plan.steps)

    plan.steps = cast(
        "list[dict[str, Any]]",
        engine.decide_detour(
            cast("list[engine.StepDict]", plan.steps),
            prereq_kc_id=prereq_kc_id,
            decision=decision,
            now=now or datetime.now(UTC),
        ),
    )

    mastered, due_reviews, scaffolding, provisional = await _revision_inputs(
        session, learner_id=learner_id, subject_id=subject_id, plan=plan
    )

    return await _apply_revision(
        session,
        learner_id=learner_id,
        plan=plan,
        outcomes_before=outcomes_before,
        mastered=mastered,
        due_reviews=due_reviews,
        provisional=provisional,
        scaffolding=scaffolding,
        detour=None,
    )


async def _prerequisite_detour(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    plan: LessonPlan,
    mastered: set[uuid.UUID],
) -> engine.Detour | None:
    """Whether this learner should be sent to a prerequisite before the step they are on (S11).

    Ordered so the cheap checks come first. Most revisions run after an answer that went fine,
    and those must not pay for the graph queries: the struggle read is one indexed query on
    events the learner already produced, and everything else is skipped unless it finds
    something.
    """
    active = next(
        (
            step
            for step in plan.steps
            if step.get("status") == "active" and step.get("step_type") == "new"
        ),
        None,
    )
    if active is None:
        return None  # a review or an existing detour is active; nothing is blocked here
    blocked_id = uuid.UUID(active["kc_id"])
    if blocked_id in mastered:
        return None  # they just finished it — the failure that prompted this is history

    settings = get_settings()
    struggle = await mastery.recent_struggle(
        session, learner_id, blocked_id, threshold=settings.detour_failure_threshold
    )
    if (
        not struggle.diagnosed_prerequisite
        and struggle.consecutive_failures < settings.detour_min_failures
    ):
        return None

    edges = await knowledge_svc.list_prerequisites(session, blocked_id)
    prereq_ids = [edge.prereq_kc_id for edge in edges]
    if not prereq_ids:
        return None  # nothing upstream to detour to, so the difficulty is here

    # Drop the ones already tried to exhaustion for this component. The trigger reads the
    # *current* run of failures, which resets nothing about history: a learner stuck on a
    # component whose prerequisite is not the real problem was detoured to it again after
    # every failed attempt. Applied to the candidates rather than to the decision so that a
    # graded prerequisite name pointing at an exhausted component falls through to the next
    # plausible one instead of suppressing the detour entirely.
    tried = await mastery.detour_attempts(session, learner_id, blocked_id)
    prereq_ids = [
        kc_id for kc_id in prereq_ids if tried.get(kc_id, 0) < settings.detour_max_repeats
    ]
    if not prereq_ids:
        return None  # every route upstream has been tried; the difficulty is not up there

    # And the ones the learner has already declined (S11): re-offering a skipped route would
    # ask them a question they have answered. A route that closed ``mastered`` or
    # ``disproved`` is not filtered — mastering it is success, and a disproval is an inference
    # that can be wrong; ``detour_max_repeats`` above is what stops either repeating forever.
    closed = await mastery.closed_detour_routes(session, learner_id, blocked_id)
    prereq_ids = [kc_id for kc_id in prereq_ids if kc_id not in closed]
    if not prereq_ids:
        return None  # every remaining route was already declined

    # Likeliest first (W3): the prerequisite that would take most of a failure's blame —
    # the least certain, scaled by its edge — the way ``propagation.blame`` spreads it.
    standings = await mastery.kc_standings(session, learner_id, prereq_ids)
    edge_weight = {edge.prereq_kc_id: edge.weight for edge in edges}
    prereq_ids.sort(
        key=lambda kc_id: (
            -propagation.blame_mass(
                standings[kc_id].combined.uncertainty, edge_weight.get(kc_id, 1.0)
            )
        )
    )
    names = {kc.id: kc.name for kc in await knowledge_svc.get_kcs(session, prereq_ids)}
    return engine.prerequisite_detour(
        blocked_kc_id=blocked_id,
        prerequisites=prereq_ids,
        prerequisite_names=names,
        mastered=await mastered_kc_ids(session, learner_id, prereq_ids),
        diagnosed_name=struggle.diagnosed_prerequisite,
        consecutive_failures=struggle.consecutive_failures,
        min_failures=settings.detour_min_failures,
    )


async def mark_revision_pending(
    session: AsyncSession, *, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> None:
    """Record that this plan is behind the evidence, so the next read brings it up to date.

    Set only when a revision failed *after* its triggering answer had already committed: the
    grade is authoritative and gets reported, and the derived plan carries the debt instead of
    the learner being told their answer failed. See ``services.assessment.answer_item``.
    """
    await session.execute(
        update(LessonPlan)
        .where(LessonPlan.learner_id == learner_id, LessonPlan.subject_id == subject_id)
        .values(revision_pending=True)
    )
    await session.commit()


async def get_lesson_plan(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> LessonPlan | None:
    """Read-only — no recompute, unless the plan is carrying an unpaid revision.

    ``revision_pending`` means a revision this plan was owed failed after its triggering
    answer had committed, so the plan is behind evidence the learner has already produced.
    Repairing it here is what lets it catch up without the learner having to answer anything
    else — and, like the revision that failed, it is best-effort: a stale plan is worth
    showing, a 500 is not.
    """
    plan = await _get_plan(session, learner_id, subject_id)
    if plan is None or not plan.revision_pending:
        return plan
    try:
        return await revise_plan(session, learner_id=learner_id, subject_id=subject_id) or plan
    except Exception:
        log.exception(
            "lesson_plan.pending_revision_repair_failed",
            learner_id=str(learner_id),
            subject_id=str(subject_id),
        )
        await session.rollback()
        return plan


async def get_active_step_context(
    session: AsyncSession, learner_id: uuid.UUID, *, subject_id: uuid.UUID | None = None
) -> PlanGroundingContext | None:
    """The active step of the learner's plan for ``subject_id``, for tutor-turn grounding and
    the session runner's practice item.

    If ``subject_id`` is given, this is an exact lookup — ``None`` if that subject has no plan
    yet (never falls back to a different subject's plan). If omitted (subject-less
    conversations), falls back to the learner's most-recently-updated plan across all
    subjects — the v1 heuristic from before conversations were subject-scoped, kept for
    conversations that still aren't.
    """
    if subject_id is not None:
        plan = await _get_plan(session, learner_id, subject_id)
    else:
        plan = await session.scalar(
            select(LessonPlan)
            .where(LessonPlan.learner_id == learner_id)
            .order_by(LessonPlan.updated_at.desc())
            .limit(1)
        )
    if plan is None:
        return None
    active = next((s for s in plan.steps if s["status"] == "active"), None)
    if active is None:
        return None
    kc_id = uuid.UUID(active["kc_id"])
    kc = await session.get(KC, kc_id)
    subject = await session.get(Subject, plan.subject_id)
    if kc is None or subject is None:
        return None
    return PlanGroundingContext(
        subject_name=subject.name,
        kc_id=kc_id,
        kc_name=kc.name,
        step_type=active["step_type"],
        target_difficulty=active["target_difficulty"],
        hint_density=active["hint_density"],
        preferred_item_type=active["preferred_item_type"],
        check_first=bool(active.get("check_first")),
        retention_check=bool(active.get("retention_check")),
        transfer_check=bool(active.get("transfer_check")),
        skill_note=await _skill_note(session, learner_id, kc),
    )


async def _skill_note(session: AsyncSession, learner_id: uuid.UUID, kc: KC) -> str:
    modality = parse_modality(kc.evidence)
    if modality is Modality.WRITTEN:
        return ""
    stakes = await mastery.stakes_by_kc(session, learner_id, [kc.id])
    return skills.teaching_note(
        modality, criteria_of(kc.name, kc.criteria), safety=stakes[kc.id] is Stakes.SAFETY
    )
