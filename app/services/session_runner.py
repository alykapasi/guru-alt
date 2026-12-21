"""The session runner: turns the lesson plan's active step into something to actually do.

"Follows" the plan by resolving its active step into a concrete practice item (reusing the
bank, generating only if nothing exists yet for that KC); "updates" the plan by doing nothing
new at all — answering the item through the existing, unchanged ``/items/{id}/answer`` endpoint
already runs the tracer and auto-``revise_plan``, which is what actually advances the active
step. No parallel "the conversation seemed to cover this" advancement mechanism: the tracer is
the only thing that moves mastery.

Item selection is type-aware: the active step's ``preferred_item_type`` (profile-driven, from
``format_effectiveness``) is tried first, falling back to a flashcard default for ``"review"``
steps (spaced-repetition surfacing) when there's no explicit preference, and finally to
any-type reuse then generation of ``DEFAULT_GENERATED_TYPE`` — see ``item_for_kc``.

It is also difficulty-aware (S12): every path through here resolves a *practice* target from
the learner's own ability for that KC — the difficulty at which they would succeed
``settings.practice_target_success_rate`` of the time — and hands it to both selection and
generation. The plan step carries a ``target_difficulty`` of its own, from the
``optimal_challenge`` profile dimension, and this deliberately does not use it: that dimension
is one number for the whole learner, averaged over every component they have answered, while
the tracer holds a separate ability per KC. Per-KC mastery is the premise the whole engine
rests on; collapsing it to a single number to choose an item for one specific component throws
away exactly the distinction that made it worth keeping.

``due_review_items`` is the plan-independent counterpart: a learner clearing their FSRS review
queue doesn't need to be mid-lesson, so it resolves flashcards directly off
``mastery.due_reviews`` rather than a lesson plan's active step. It's the first read-only
endpoint in this codebase with a generation side effect (every other generation call site sits
behind a POST) — defensible on the same reuse-then-generate-forever economics as everywhere
else, bounded by ``reviews_due_item_limit`` so a large backlog can't trigger unbounded LLM
calls on one request.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import difficulty, item_generation, mastery, transfer
from app.learning.mastery import ReviewItem
from app.learning.modality import Modality, criteria_of, parse_modality
from app.learning.tracer import Estimate
from app.llm import LLMClient
from app.llm.attribution import metered
from app.models.assessment import Item, ItemType
from app.models.knowledge import KC
from app.schemas.assessment import ItemCreate, ItemKCRef
from app.services import assessment as assessment_svc
from app.services import lesson_plan as lesson_plan_svc
from app.services.lesson_plan import PlanGroundingContext

DEFAULT_GENERATED_TYPE = ItemType.SHORT
"""What gets generated when nothing has asked for a particular type (S09/S10).

This was MCQ, on the reasoning that a deterministic key is the safe thing to invent when you
have no instruction. That is true about *grading* and false about *teaching*: a multiple-choice
question has one outcome, so it yields no failure kind and no per-component split, and both of
those are now load-bearing — the teaching move, the repair, the learner-facing report and the
component breakdown all read fields an MCQ cannot populate. An open question is the only
generatable type that fills them, so it is what an unspecified default should produce.

It is not free, and that is the trade being made deliberately rather than by inheritance: a
SHORT answer costs a SMART-role rubric call to grade, where an MCQ costs nothing.
"""


def practice_target(estimate: Estimate) -> float:
    """The difficulty to ask for when the point is to teach, given what we believe about the
    learner. Assessment wants the opposite end of the same scale — see ``app.learning.difficulty``."""
    return difficulty.target_for(estimate, success_rate=get_settings().practice_target_success_rate)


async def practice_target_for_kc(
    session: AsyncSession, *, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> float:
    """``practice_target`` for one KC, reading the learner's combined estimate: what answers
    on the components that depend on it suggest is the best guess at where to start (W3)."""
    standings = await mastery.kc_standings(session, learner_id, [kc_id])
    return practice_target(standings[kc_id].combined)


async def item_for_kc(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    kc: KC,
    preferred_type: ItemType | None,
    target_difficulty: float | None = None,
    default_type: ItemType = DEFAULT_GENERATED_TYPE,
) -> Item | None:
    """Resolve something answerable for ``kc``, preferring ``preferred_type`` if given.

    Order: an *unseen* bank item of ``preferred_type`` → generate one (if a generator exists)
    → any bank item of that type, seen or not → any bank item for the KC → generate a
    ``default_type`` item. See ``_fresh_or_generate`` for why exhaustion triggers generation
    rather than only emptiness (S14).

    A component shown by doing (W8) has one kind of question, a task to do, whatever type was
    preferred: a written answer about it is not evidence of it.

    ``default_type`` is a parameter rather than a constant so the choice is made by whoever
    knows what the item is for; see ``DEFAULT_GENERATED_TYPE`` for why the default is open.
    """
    if is_performed(kc):
        return await performance_item_for_kc(session, learner_id=learner_id, kc=kc)
    if preferred_type is not None:
        item = await _fresh_or_generate(
            session,
            llm,
            kc,
            learner_id=learner_id,
            item_type=preferred_type,
            target_difficulty=target_difficulty,
        )
        if item is not None:
            return item

    item = await assessment_svc.find_item_for_kc(
        session, kc.id, learner_id=learner_id, target_difficulty=target_difficulty
    )
    if item is not None:
        return item
    generator = item_generation.GENERATORS.get(default_type)
    if generator is None:
        return None  # a type nothing can generate is not a default anything can fall back to
    return await _generate_owned(
        session,
        llm,
        kc,
        learner_id=learner_id,
        generator=generator,
        target_difficulty=target_difficulty,
    )


async def probe_item_for_kc(
    session: AsyncSession, llm: LLMClient, *, learner_id: uuid.UUID, kc: KC
) -> Item | None:
    """A written question for the starting probe (W7), at the difficulty that says most: one
    the learner is as likely to miss as to pass, where practice aims for one they will pass.
    None for a component shown by doing (W8): nobody poaches an egg to find out where to start."""
    if is_performed(kc):
        return None
    standing = (await mastery.kc_standings(session, learner_id, [kc.id]))[kc.id]
    return await _fresh_or_generate(
        session,
        llm,
        kc,
        learner_id=learner_id,
        item_type=ItemType.SHORT,
        target_difficulty=difficulty.target_for(
            standing.combined, success_rate=difficulty.INFORMATIVE_SUCCESS_RATE
        ),
    )


def is_performed(kc: KC) -> bool:
    """Whether the component is shown by doing it, not by answering (W8)."""
    return parse_modality(kc.evidence) is not Modality.WRITTEN


async def performance_item_for_kc(
    session: AsyncSession, *, learner_id: uuid.UUID, kc: KC, again: bool = False
) -> Item:
    """The task for a component shown by doing (W8): one waiting to be done, else a new one.

    Made from the component, with no model call, because what a good result looks like was
    settled when the component was. Each attempt gets its own item: doing it again is another
    demonstration, unlike being asked the same question. ``again`` is a later check that it
    stuck, which asks for it unaided and somewhere new where that is possible.
    """
    modality = parse_modality(kc.evidence)
    waiting = await assessment_svc.find_item_for_kc(
        session, kc.id, learner_id=learner_id, item_type=ItemType.PERFORMANCE, unseen_only=True
    )
    if waiting is not None:
        return waiting
    stem = f"Do this for real: **{kc.name}**"
    if kc.description:
        stem += f"\n\n{kc.description}"
    if again:
        stem += (
            "\n\nDo it without looking anything up, and somewhere new or with different "
            "equipment if you can."
        )
    return await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.PERFORMANCE,
            stem=stem,
            kcs=[ItemKCRef(kc_id=kc.id)],
            answer_key={
                "shown_by": modality.value,
                "criteria": criteria_of(kc.name, kc.criteria),
            },
        ),
        owner_learner_id=learner_id,
    )


async def check_item_for_kc(
    session: AsyncSession, llm: LLMClient, *, learner_id: uuid.UUID, kc: KC, again: bool = False
) -> Item | None:
    """What shows whether the learner can do ``kc``: the task itself for one shown by doing
    (W8), else a written question."""
    if is_performed(kc):
        return await performance_item_for_kc(session, learner_id=learner_id, kc=kc, again=again)
    return await short_answer_item_for_kc(session, llm, learner_id=learner_id, kc=kc)


async def short_answer_item_for_kc(
    session: AsyncSession, llm: LLMClient, *, learner_id: uuid.UUID, kc: KC
) -> Item | None:
    """A SHORT (open, rubric-graded) item for ``kc`` — reuse-then-generate only.

    Unlike ``item_for_kc``, this has no any-type/MCQ fallback: a ``{"text": ...}`` submission
    only grades against a SHORT item. MCQ grading reads ``response["choice"]`` and rejects the
    submission outright (``InvalidResponse``), so a prose answer to an MCQ is not a wrong
    answer — it is an ungradable one, and the learner's attempt is lost rather than scored.
    Returns ``None`` only if generation itself fails to parse.

    Resolves its own practice target rather than taking one: neither caller — the
    guided-practice workflow, and the conversational check in ``app.services.chat`` (S15) —
    has a reason to hold an opinion about difficulty, and leaving the parameter for them to
    pass would have meant both quietly opting out of S12.
    """
    target_difficulty = await practice_target_for_kc(session, learner_id=learner_id, kc_id=kc.id)
    return await _fresh_or_generate(
        session,
        llm,
        kc,
        learner_id=learner_id,
        item_type=ItemType.SHORT,
        target_difficulty=target_difficulty,
    )


async def _fresh_or_generate(
    session: AsyncSession,
    llm: LLMClient,
    kc: KC,
    *,
    learner_id: uuid.UUID,
    item_type: ItemType,
    target_difficulty: float | None,
) -> Item | None:
    """An item of ``item_type`` this learner has not answered before, generating one if the
    bank is used up (S14).

    Exposure-ordered reuse makes a revisit a different question only while there is a spare
    question to be different. A component with one item repeated it, which is the failure the
    ordering existed to stop: an answer recalled from the last time it was given measures
    memory of that exchange, not retention of the component — and it still moved the estimate
    upwards, so the thinnest banks produced the most confident numbers.

    Generation is therefore triggered by *exhaustion* rather than only by emptiness. The
    seen-item fallback stays as the last resort: a repeated question is worse evidence than a
    fresh one and far better than telling a learner there is nothing to practise, so a model
    that will not produce a parseable item does not end the session.
    """
    item = await assessment_svc.find_item_for_kc(
        session,
        kc.id,
        learner_id=learner_id,
        item_type=item_type,
        target_difficulty=target_difficulty,
        unseen_only=True,
    )
    if item is not None:
        return item
    generator = item_generation.GENERATORS.get(item_type)
    if generator is not None:
        generated = await _generate_owned(
            session,
            llm,
            kc,
            learner_id=learner_id,
            generator=generator,
            target_difficulty=target_difficulty,
        )
        if generated is not None:
            return generated
    return await assessment_svc.find_item_for_kc(
        session,
        kc.id,
        learner_id=learner_id,
        item_type=item_type,
        target_difficulty=target_difficulty,
    )


@metered("item_generation", learner="learner_id")
async def _generate_owned(
    session: AsyncSession,
    llm: LLMClient,
    kc: KC,
    *,
    learner_id: uuid.UUID,
    generator: item_generation.GeneratorFn,
    target_difficulty: float | None = None,
    setting: str | None = None,
) -> Item | None:
    item, _usage = await generator(
        session,
        llm,
        kc,
        owner_learner_id=learner_id,
        target_difficulty=target_difficulty,
        setting=setting,
    )
    return item


def _effective_item_type(context: PlanGroundingContext) -> ItemType | None:
    """The plan's steer on item type: an explicit profile preference wins; otherwise review
    steps default to a flashcard (spaced-repetition surfacing); new steps have no preference."""
    if context.retention_check or context.transfer_check:
        # A self-rating can never be the unaided demonstration a retention check exists to get.
        return ItemType.SHORT
    if context.preferred_item_type is not None:
        try:
            return ItemType(context.preferred_item_type)
        except ValueError:
            return None  # profile stored a format string with no matching ItemType — degrade
    if context.step_type == "review":
        return ItemType.FLASHCARD
    return None


async def next_item(
    session: AsyncSession, llm: LLMClient, *, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> Item | None:
    """The plan's active step for ``subject_id``, turned into a practice item — or ``None`` if
    there's no plan yet, or the plan is fully done (no active step)."""
    context = await lesson_plan_svc.get_active_step_context(
        session, learner_id, subject_id=subject_id
    )
    if context is None:
        return None
    kc = await session.get(KC, context.kc_id)
    if kc is None:
        return None
    if is_performed(kc):
        return await performance_item_for_kc(
            session, learner_id=learner_id, kc=kc, again=context.retention_check
        )
    if context.transfer_check:
        return await transfer_item_for_kc(session, llm, learner_id=learner_id, kc=kc)
    return await item_for_kc(
        session,
        llm,
        learner_id=learner_id,
        kc=kc,
        preferred_type=_effective_item_type(context),
        target_difficulty=await practice_target_for_kc(session, learner_id=learner_id, kc_id=kc.id),
    )


async def review_item_type(
    session: AsyncSession, *, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> ItemType:
    """Whether this due review is still worth self-rating, or needs diagnosing (S09/S10).

    A component that has failed its last few reviews is served an open question instead.
    A self-rating is the right instrument for ordinary spaced repetition and the wrong one
    here: it records whether the memory came back and nothing about *why* it did not, and
    "why" is what decides whether the answer is a notation slip, a missing prerequisite, or a
    genuine misconception. An open question is the one format the grader can diagnose and
    split by component — and asking the learner to produce the answer rather than rate their
    recall of it is also the stronger retention measure (S14).

    Reads the same run of attempts the detour rule reads (``mastery.recent_struggle``) and the
    same definition of "failed", deliberately — see ``review_diagnose_min_failures``.
    """
    settings = get_settings()
    struggle = await mastery.recent_struggle(
        session, learner_id, kc_id, threshold=settings.detour_failure_threshold
    )
    if struggle.consecutive_failures >= settings.review_diagnose_min_failures:
        return ItemType.SHORT
    return ItemType.FLASHCARD


async def due_review_items(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    item_limit: int,
    now: datetime | None = None,
) -> list[tuple[ReviewItem, Item | None]]:
    """Every due review, paired with a resolved item for the first ``item_limit`` (the
    due list is soonest-due-first, so this caps the *nearest* reviews, not an arbitrary slice).
    Entries past the cap carry ``None`` — still due, just not eagerly resolved this call.

    Usually a flashcard; an open question where the component has been failing (see
    ``review_item_type``). The struggle read is per resolved review, so it is bounded by
    ``item_limit`` along with everything else this loop does.
    """
    retention, transfer_due = await mastery.due_checks(session, learner_id, now=now)
    reviews = _with_checks(
        await mastery.DEFAULT_TRACER.due_reviews(session, learner_id),
        retention=retention,
        transfer=transfer_due,
    )
    # The setting each transfer check found, so resolving its item reads no evidence (S62).
    transfer_settings = {c.kc_id: c.setting for c in transfer_due}
    # One query for the whole queue (S62): checked per review, a long backlog cost a
    # statement per due component before anything was resolved.
    allowed = await assessment_svc.authorized_kc_ids(
        session, [r.kc_id for r in reviews], learner_id
    )
    results: list[tuple[ReviewItem, Item | None]] = []
    # Sequential, not gathered: item_for_kc can call session.commit() on this one shared
    # AsyncSession, and concurrent operations on a single session are unsafe.
    for review in reviews:
        if review.kc_id not in allowed:
            continue
        i = len(results)
        item = None
        if i < item_limit:
            kc = await session.get(KC, review.kc_id)
            if kc is not None:
                # The estimate is already in hand: ReviewItem carries the learner's ability
                # for this KC, and decay only widens uncertainty, so the undecayed row is the
                # same ability estimate_kc would return — no second query to target.
                if review.kind == "transfer_check":
                    item = await transfer_item_for_kc(
                        session,
                        llm,
                        learner_id=learner_id,
                        kc=kc,
                        setting=transfer_settings.get(kc.id),
                    )
                elif review.kind == "retention_check":
                    # An unseen written question: a self-rating can never be the unaided
                    # demonstration a retention check exists to get (S14).
                    item = await check_item_for_kc(
                        session, llm, learner_id=learner_id, kc=kc, again=True
                    )
                else:
                    item = await item_for_kc(
                        session,
                        llm,
                        learner_id=learner_id,
                        kc=kc,
                        preferred_type=await review_item_type(
                            session, learner_id=learner_id, kc_id=kc.id
                        ),
                        target_difficulty=practice_target(
                            Estimate(ability=review.ability, uncertainty=review.uncertainty)
                        ),
                    )
        results.append((review, item))
    return results


def _with_checks(
    reviews: Sequence[ReviewItem],
    *,
    retention: Sequence[mastery.RetentionCheck],
    transfer: Sequence[mastery.TransferCheck],
) -> list[ReviewItem]:
    """FSRS reviews and retention and transfer checks as one queue, soonest first (S14). A
    component due several ways is one entry at its earliest date; a retention check wins over a
    transfer check, which wins over a plain review."""
    merged: dict[uuid.UUID, ReviewItem] = {r.kc_id: r for r in reviews}
    checks: list[
        tuple[
            mastery.RetentionCheck | mastery.TransferCheck,
            Literal["retention_check", "transfer_check"],
        ]
    ] = [
        *((c, "transfer_check") for c in transfer),
        *((c, "retention_check") for c in retention),
    ]
    for check, kind in checks:
        existing = merged.get(check.kc_id)
        due_at = mastery.naive_utc(check.due_at)
        if existing is not None:
            due_at = min(due_at, mastery.naive_utc(existing.due_at))
        merged[check.kc_id] = ReviewItem(
            kc_id=check.kc_id,
            due_at=due_at.replace(tzinfo=UTC),
            ability=check.ability,
            uncertainty=check.uncertainty,
            kind=kind,
        )
    return sorted(merged.values(), key=lambda r: mastery.naive_utc(r.due_at))


async def transfer_item_for_kc(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    kc: KC,
    setting: str | None = None,
) -> Item | None:
    """A written question for ``kc`` in the next setting it was never practised in (S14).

    An unseen one already set there, else one generated there. ``None`` when every setting has
    been practised, or generation fails — the step then waits, like a review without an item.
    """
    # A caller that already found the setting (the review queue) passes it; otherwise it is
    # read from the component's evidence here.
    if setting is None:
        evidence = (await mastery.kc_evidence(session, learner_id, [kc.id])).get(kc.id)
        setting = transfer.next_setting(evidence.practised_settings if evidence else ())
    if setting is None:
        return None
    target_difficulty = await practice_target_for_kc(session, learner_id=learner_id, kc_id=kc.id)
    item = await assessment_svc.find_item_for_kc(
        session,
        kc.id,
        learner_id=learner_id,
        item_type=ItemType.SHORT,
        target_difficulty=target_difficulty,
        unseen_only=True,
        setting=setting,
    )
    if item is not None:
        return item
    return await _generate_owned(
        session,
        llm,
        kc,
        learner_id=learner_id,
        generator=item_generation.generate_short_item,
        target_difficulty=target_difficulty,
        setting=setting,
    )
