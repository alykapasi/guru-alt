"""Finding where to start a learner in a new subject, inside their first lesson (W7).

The questions are the lesson's opening messages, not a quiz screen: each is posed as an
assistant message, answered from the composer, and the lesson proper opens on whatever
component the answers point to. Nothing here calls the tutor; the paid calls are writing a
question the bank lacks and grading a written answer.

Every action is safe to repeat. The run lives in the event log (``app.learning.starting_point``),
so a reload, or a second session on the same subject, picks up the question that was left.
"""

import uuid
from dataclasses import dataclass, replace
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import mastery
from app.learning import starting_point as probe
from app.learning.modality import Modality
from app.llm import LLMClient
from app.llm.attribution import metered
from app.llm.types import ChatRole
from app.models.assessment import Item
from app.models.chat import Conversation, ConversationPhase
from app.models.lesson_plan import LessonPlan
from app.schemas.assessment import AnswerSubmit
from app.services import assessment as assessment_svc
from app.services import knowledge as knowledge_svc
from app.services import lesson_plan as lesson_plan_svc
from app.services import session_runner
from app.services.turn_common import add_message

Action = Literal["open", "answer", "unknown", "beginning"]

INTRO = (
    "Before we start, a few quick questions so your lesson begins in the right place. "
    "It's fine not to know something yet."
)
UNKNOWN = "I don't know this yet."
BEGINNING = "Start from the beginning."


@dataclass(frozen=True)
class Asked:
    """The question the learner is on. No ``item`` means there is nothing to ask: teach."""

    item: Item | None = None
    number: int = 0


@metered("starting_probe", learner="learner_id", conversation="conversation.id")
async def take_turn(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    conversation: Conversation,
    action: Action,
    text: str = "",
    attempt_id: uuid.UUID | None = None,
) -> Asked:
    """Apply what the learner did and pose the next question, or settle the starting point.

    ``open`` asks for the question without answering one. An answer whose ``attempt_id`` was
    already recorded, or that arrives with no question open, is treated the same way, so a
    retry after a lost response never answers the next question by accident.
    """
    subject_id = conversation.subject_id
    if subject_id is None or conversation.kind != "session":
        return Asked()
    if session.info.get("admin_actor_id"):
        return Asked()  # an admin's look leaves no learner history
    plan = await lesson_plan_svc.get_lesson_plan(session, learner_id, subject_id)
    if plan is None or await probe.result(session, learner_id, subject_id) is not None:
        return Asked()
    run = await probe.questions(session, learner_id, subject_id)
    waiting = run[-1] if run and run[-1].outcome is None else None

    if action == "beginning":
        await add_message(session, conversation.id, ChatRole.USER.value, BEGINNING)
        await _settle(session, learner_id, conversation, probe.Result(frozenset(), frozenset()))
        return Asked()

    repeated = attempt_id is not None and any(q.attempt_id == attempt_id for q in run)
    if action != "open" and waiting is not None and not repeated:
        said, outcome = UNKNOWN, "unknown"
        if action == "answer":
            said = text
            outcome = await _grade(
                session, llm, learner_id, subject_id, waiting, text=text, attempt_id=attempt_id
            )
            # Grading commits, and a failed plan revision after it rolls back and expires these.
            await session.refresh(conversation)
            await session.refresh(plan)
        answered = replace(waiting, outcome=outcome, attempt_id=attempt_id)
        probe.record_question(session, learner_id, answered)
        await add_message(session, conversation.id, ChatRole.USER.value, said)
        await session.commit()
        run, waiting = [*run[:-1], answered], None

    if waiting is not None:
        item = await assessment_svc.get_item_for(
            session, waiting.item_id, learner_id=learner_id, subject_id=subject_id
        )
        if item is not None:
            if conversation.active_item_id != item.id:  # picked up in another session
                await _pose(session, conversation, item, waiting.number)
            return Asked(item, waiting.number)
        run = [*run[:-1], replace(waiting, outcome="unknown")]  # its question was deleted
        probe.record_question(session, learner_id, run[-1])

    return await _next(session, llm, learner_id, conversation, plan, run)


async def _grade(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    question: probe.Question,
    *,
    text: str,
    attempt_id: uuid.UUID | None,
) -> probe.Outcome:
    """Grade through the ordinary answer path: a probe answer is measured evidence (W5's bar
    still decides mastery), and a miss does not count toward sending the learner on a detour."""
    item = await assessment_svc.get_item_for(
        session, question.item_id, learner_id=learner_id, subject_id=subject_id
    )
    if item is None:
        return "unknown"
    result, _ = await assessment_svc.answer_item(
        session,
        learner_id,
        item,
        AnswerSubmit(response={"text": text}, attempt_id=attempt_id),
        llm=llm,
        diagnostic=True,
    )
    score = (result.component_scores or {}).get(question.kc_id, result.score)
    return "passed" if score >= get_settings().detour_failure_threshold else "missed"


async def _next(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    conversation: Conversation,
    plan: LessonPlan,
    run: list[probe.Question],
) -> Asked:
    order = [uuid.UUID(kc_id) for kc_id in plan.objective_kc_ids]
    standings = await mastery.kc_standings(session, learner_id, order)
    if not run and any(s.measured_at is not None for s in standings.values()):
        return Asked()  # not a new subject: they have been answering here already
    edges = await lesson_plan_svc.local_edges(session, learner_id, plan.subject_id)
    graph = probe.Graph(order, [(e.prereq_kc_id, e.kc_id) for e in edges])
    answers = [probe.Answer(q.kc_id, q.outcome == "passed") for q in run]
    ready = [k for k, s in standings.items() if s.ready]
    # Shown by doing them (W8): never asked about, and never passed over on a written answer.
    skills = {k for k, s in standings.items() if s.modality is not Modality.WRITTEN}
    kc_id = probe.next_question(
        graph,
        answers,
        ready=ready,
        likely=[k for k, s in standings.items() if s.combined.conservative >= s.policy.bar],
        skills=skills,
    )
    if kc_id is None and not run:
        return Asked()  # nothing leads up to the goal, so there is nothing to find out
    kc = await knowledge_svc.get_kc(session, kc_id) if kc_id is not None else None
    if kc is not None:
        item = await session_runner.probe_item_for_kc(session, llm, learner_id=learner_id, kc=kc)
        if item is not None:
            question = probe.Question(plan.subject_id, kc.id, item.id, len(run) + 1)
            probe.record_question(session, learner_id, question)
            await _pose(session, conversation, item, question.number)
            return Asked(item, question.number)
        # No question could be written. The learner is not held up for it: settle on what is
        # known so far, and teach the rest.
    found = probe.frontier(graph, answers, ready=ready)
    # Everything leading up to the goal was answered, so the goal itself may be known too.
    all_known = bool(answers) and all(a.passed for a in answers) and not found.undecided
    await _settle(
        session,
        learner_id,
        conversation,
        probe.Result(
            placed=found.known - set(ready) - skills,
            test_out=graph.goals - skills if all_known else frozenset(),
        ),
    )
    return Asked()


async def _pose(session: AsyncSession, conversation: Conversation, item: Item, number: int) -> None:
    lead = f"{INTRO}\n\n" if number == 1 else ""
    await add_message(session, conversation.id, ChatRole.ASSISTANT.value, f"{lead}{item.stem}")
    conversation.phase = ConversationPhase.FINDING_START
    conversation.active_item_id = item.id
    await session.commit()
    # A committed item is expired; the caller serialises it with its components.
    await session.refresh(item, ["kc_links"])


async def _settle(
    session: AsyncSession,
    learner_id: uuid.UUID,
    conversation: Conversation,
    settled: probe.Result,
) -> None:
    """Record where the learner starts, move the plan there, and say so."""
    subject_id = conversation.subject_id
    assert subject_id is not None
    await probe.record_result(session, learner_id, subject_id, settled)
    plan = await lesson_plan_svc.revise_plan(
        session, learner_id=learner_id, subject_id=subject_id, choose_next=True
    )
    active = next((s for s in plan.steps if s["status"] == "active"), None) if plan else None
    kc = await knowledge_svc.get_kc(session, uuid.UUID(active["kc_id"])) if active else None
    name = f"**{kc.name}**" if kc is not None else "your first topic"
    if settled.test_out:
        said = (
            f"Thanks. You seem to know everything leading up to {name}, so we'll start there. "
            "If you know that too, you can test out of it from your lesson plan."
        )
    elif settled.placed:
        said = (
            f"Thanks. We'll start with {name}. I've passed over what you seem to know already; "
            "it's marked in your lesson plan if you want to go back to it."
        )
    else:
        said = f"Thanks. We'll start from the beginning, with {name}."
    await add_message(session, conversation.id, ChatRole.ASSISTANT.value, said)
    # Still FINDING_START, with no question: the lesson has yet to open. Its first turn moves the
    # phase on, so a reload in between opens the lesson rather than finding a finished session.
    conversation.phase = ConversationPhase.FINDING_START
    conversation.active_item_id = None
    await session.commit()


async def start_from_beginning(
    session: AsyncSession, *, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> LessonPlan | None:
    """Undo a placement: everything the probe passed over is back in the plan."""
    if await lesson_plan_svc.get_lesson_plan(session, learner_id, subject_id) is None:
        return None
    await probe.record_result(
        session, learner_id, subject_id, probe.Result(frozenset(), frozenset())
    )
    return await lesson_plan_svc.revise_plan(
        session, learner_id=learner_id, subject_id=subject_id, choose_next=True
    )
