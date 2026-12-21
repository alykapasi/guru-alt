"""Conversation CRUD + the plain tutor turn.

Mutators here ``flush`` (so ids are assigned) but do not ``commit`` — ``create_conversation``
and ``run_tutor_turn`` own their own commit boundaries around streaming.
"""

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass

import structlog
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.tutor import TutorState, build_tutor_graph
from app.core.config import get_settings
from app.core.db import release_before_model_wait
from app.learning import declared_check, difficulty, feedback, mastery
from app.learning import prerequisites as prereq_index
from app.learning.conversation_evidence import TurnIntent
from app.learning.diagnosis import FailureKind
from app.learning.grading import GradeResult, InvalidResponse
from app.learning.turn_read import FULLY_CORRECT, INTENT, ReadContext
from app.llm.attribution import metered
from app.llm.meter import CallRefused
from app.llm.pricing import price_usd
from app.llm.registry import LLMClient
from app.llm.types import ChatMessage, ChatRole, ModelRole, Usage
from app.models.assessment import Item, ItemType
from app.models.chat import Conversation, ConversationPhase, ConversationSource, Message
from app.models.knowledge import KC
from app.models.learning import LearnerKCState
from app.rag.retrieval import retrieve
from app.rag.scope import resolve_scope
from app.schemas.assessment import AnswerSubmit, ItemCreate, ItemKCRef
from app.schemas.chat import CheckResultRead, Door
from app.services import assessment as assessment_svc
from app.services import check_criteria as check_criteria_svc
from app.services import decisions as decisions_svc
from app.services import knowledge as knowledge_svc
from app.services import learner_context
from app.services import probes as probes_svc
from app.services import session_runner as session_runner_svc
from app.services.assessment import item_to_read
from app.services.grounding import format_grounding
from app.services.lesson_plan import PlanGroundingContext
from app.services.reply_format import with_reply_format
from app.services.sourcing import teaching_note
from app.services.turn_common import (
    TurnEvent,
    add_message,
    build_check_result,
    extract_citations,
    refusal_ends_turn,
    to_chat_messages,
)

log = structlog.get_logger(__name__)

TUTOR_SYSTEM_PROMPT = with_reply_format(
    "You are Guru, a patient and encouraging tutor. Explain ideas clearly and "
    "concisely, check the learner's understanding with questions, and prefer worked "
    "examples over lecturing. Adapt to the learner's level."
)


@dataclass(frozen=True)
class CheckOutcome:
    """A conversational attempt that was graded.

    Carries what the tutor is told before it replies *and* what the learner is told after: the
    same grade serves both, and they must not be allowed to drift apart. ``priors`` is each
    component's ability before the update, read before grading, so the movement can be reported
    as a movement rather than as a number the learner has no baseline for.
    """

    item: Item
    result: GradeResult
    priors: Mapping[uuid.UUID, mastery.Estimate]
    # Where each component stood before this answer and stands after it (W9).
    before: Mapping[uuid.UUID, mastery.Stand]
    after: Mapping[uuid.UUID, mastery.Stand]
    states: Sequence[LearnerKCState]
    # How often each failure kind has already come up per component, read before this attempt
    # was recorded (S09). A slip and a settled wrong idea are the same shape on one attempt,
    # and the response they need is opposite.
    prior_kinds: Mapping[uuid.UUID, Mapping[FailureKind, int]]


def _check_note(item: Item) -> str:
    """Tell the tutor which question is actually on the table.

    Until now the tutor never knew. The practice item was resolved, handed to the client as a
    widget, and left out of the prompt entirely — so the tutor's prose routinely asked
    something else, and the learner saw two different questions at once with only one of them
    graded.
    """
    return (
        "You have already put this practice question to the learner and they have not answered "
        "it yet. Keep it in play: restate it in your own words if that helps, but do not swap "
        "in a different question, because their next answer is graded against this one.\n"
        f"Practice question: {item.stem}"
    )


def _check_result(outcome: CheckOutcome, kcs: Sequence[KC]) -> CheckResultRead:
    """The learner-facing report for a conversational check.

    Built by the same function guided practice uses (``turn_common.build_check_result``), from
    the same ``CheckOutcome`` the tutor's own instruction is built from — the reply the learner
    reads and the record they check it against must not be able to disagree.
    """
    return build_check_result(
        item_id=outcome.item.id,
        result=outcome.result,
        priors=outcome.priors,
        states=outcome.states,
        kcs=kcs,
        before=outcome.before,
        after=outcome.after,
        prior_kinds=outcome.prior_kinds,
    )


def _feedback_note(outcome: CheckOutcome, kc_names: Mapping[uuid.UUID, str]) -> str:
    """The tutor's instruction after grading a conversational check.

    The evidence is read by ``app.learning.feedback``, shared with guided practice, so the two
    flows cannot reach different conclusions about the same mistake. Only the framing is local:
    a conversational check must not be followed by another question in the same turn.
    """
    return feedback.teaching_note(
        outcome.result,
        kc_names,
        prior_kinds=outcome.prior_kinds,
        opening="The learner has just attempted that question.",
        closing=(
            "Respond to what they actually wrote, then follow the guidance above. Do not pose "
            "another practice question this turn."
        ),
    )


async def create_conversation(
    session: AsyncSession,
    learner_id: uuid.UUID,
    title: str | None = None,
    kind: str = "chat",
    subject_id: uuid.UUID | None = None,
    source_ids: Sequence[uuid.UUID] = (),
) -> Conversation:
    if subject_id is not None:
        subject = await knowledge_svc.get_subject(session, subject_id)
        if subject is None or not knowledge_svc.is_visible_to(subject, learner_id):
            raise PermissionError("subject not found")
    conversation = Conversation(
        learner_id=learner_id, title=title, kind=kind, subject_id=subject_id
    )
    session.add(conversation)
    await session.flush()
    for source_id in source_ids:
        session.add(ConversationSource(conversation_id=conversation.id, source_id=source_id))
    await session.commit()
    await session.refresh(conversation, attribute_names=["conversation_sources"])
    return conversation


async def get_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, *, learner_id: uuid.UUID | None = None
) -> Conversation | None:
    # populate_existing=True: without it, session.get() silently ignores the eager-load option
    # whenever the object is already in the session's identity map (e.g. a caller fetched it
    # separately first) — conversation_sources would stay unloaded and .source_ids would try an
    # unsupported sync lazy-load outside of any awaited ORM operation.
    conversation = await session.get(
        Conversation,
        conversation_id,
        options=[selectinload(Conversation.conversation_sources)],
        populate_existing=True,
    )
    if conversation is None or learner_id is None:
        return conversation
    if conversation.learner_id != learner_id:
        return None
    if conversation.subject_id is not None:
        subject = await knowledge_svc.get_subject(session, conversation.subject_id)
        if subject is None or not knowledge_svc.is_visible_to(subject, learner_id):
            return None
    return conversation


async def update_conversation_title(
    session: AsyncSession, conversation: Conversation, title: str
) -> Conversation:
    conversation.title = title
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def list_conversations(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    archived: bool = False,
    limit: int,
    before: uuid.UUID | None = None,
) -> tuple[list[Conversation], bool]:
    """One page, newest first; archived conversations only when ``archived`` (S61, S62).

    Returns ``(conversations, has_more)``, keyed on ``(created_at, id)`` for the same reason as
    :func:`list_messages`: conversations made in one transaction share a timestamp. A stale or
    foreign cursor yields the first page.
    """
    stmt = select(Conversation).where(
        Conversation.learner_id == learner_id,
        Conversation.archived_at.is_not(None) if archived else Conversation.archived_at.is_(None),
    )
    if before is not None:
        anchor = await session.get(Conversation, before)
        if anchor is not None and anchor.learner_id == learner_id:
            stmt = stmt.where(
                tuple_(Conversation.created_at, Conversation.id) < (anchor.created_at, anchor.id)
            )
    rows = list(
        (
            await session.scalars(
                stmt.order_by(Conversation.created_at.desc(), Conversation.id.desc())
                .limit(limit + 1)
                .options(selectinload(Conversation.conversation_sources))
            )
        ).all()
    )
    return rows[:limit], len(rows) > limit


async def list_messages(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    limit: int,
    before: uuid.UUID | None = None,
) -> tuple[Sequence[Message], bool]:
    """One page of a conversation, oldest first, newest page by default (S62).

    Returns ``(messages, has_more)``. This used to return the entire transcript, which is a
    query whose cost grows with how much the learner has talked and has no ceiling at all —
    the turn window (S47) bounds what a *turn* forwards to a model, but the client's own read
    of the history was unbounded. A conversation big enough to matter is exactly the one a
    person is most invested in, so the failure arrives at the worst moment.

    ``has_more`` is computed by asking for one row past the page rather than by counting the
    transcript. A count is a second full scan of the thing being avoided, and the client only
    needs to know whether an "earlier" control should exist.

    ``before`` pages backwards, taking the page that ends just before that message. The cursor
    is keyed on ``(created_at, id)``, not ``created_at`` alone: ``created_at`` is
    transaction-start time, so messages written in one transaction share a timestamp, and a
    timestamp-only cursor would either skip them or repeat them forever.
    """
    stmt = select(Message).where(Message.conversation_id == conversation_id)
    if before is not None:
        anchor = await session.get(Message, before)
        # An unknown or foreign cursor yields the newest page rather than an error: the client
        # holding a stale id (a deleted message, a conversation switched underneath it) wants
        # a transcript, and refusing gives it a broken screen instead.
        if anchor is not None and anchor.conversation_id == conversation_id:
            stmt = stmt.where(
                tuple_(Message.created_at, Message.id) < (anchor.created_at, anchor.id)
            )
    result = await session.scalars(
        stmt.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit + 1)
    )
    rows = list(result.all())
    has_more = len(rows) > limit
    return list(reversed(rows[:limit])), has_more


async def recent_messages(
    session: AsyncSession, conversation_id: uuid.UUID, *, limit: int
) -> Sequence[Message]:
    """The last ``limit`` messages, oldest first — the history a *turn* carries.

    Distinct from :func:`list_messages`, which is what the client displays. A turn used to
    forward the entire conversation, so a long-running one grew its own cost and context
    without bound until a provider refused it. Durable facts outlive the window through
    ``app/memory/``; the raw transcript beyond it does not.
    """
    result = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    )
    return list(reversed(result.all()))


async def _resolve_check(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    conversation: Conversation,
    user_content: str,
    attempt_id: uuid.UUID | None = None,
) -> tuple[Item | None, CheckOutcome | None]:
    """What this message does about the check that is open: returns (still open, graded).

    Mastery used to be reachable from exactly one place — the guided-practice workflow calling
    ``answer_item`` — so a learner who answered a question in conversation had demonstrated
    nothing the system recorded. This is the second door, and it is deliberately narrow: only a
    message that an intent gate reads as a real attempt at a question the system itself posed
    becomes an observation (S15, :mod:`app.learning.conversation_evidence`).

    Every failure here leaves the check standing and records nothing. A grading call that
    errors must not consume the learner's answer, and must not be resolved by guessing a score.
    """
    if (
        conversation.phase != ConversationPhase.AWAITING_ANSWER
        or conversation.active_item_id is None
    ):
        return None, None
    item = await assessment_svc.get_item_for(
        session,
        conversation.active_item_id,
        learner_id=learner_id,
        subject_id=conversation.subject_id,
    )
    if item is None:
        # Belt and braces: ``active_item_id`` is ON DELETE SET NULL, so a deleted item clears
        # the pointer and the check above already caught it. This covers the read losing a race
        # with that delete — and grading is not the place to find out.
        return None, None

    # One Jev read for both decisions this reply can need (S81): what it does about the
    # question, and — if it is an attempt — whether it is fully correct. Nothing is asked when
    # both questions are off, and today's gate and grader decide unless a question is live.
    context = ReadContext(learner_id=learner_id, conversation_id=conversation.id, item_id=item.id)
    read = decisions_svc.start_turn_read(
        questions=[INTENT, FULLY_CORRECT],
        stem=item.stem,
        message=user_content,
        rubric_criteria=item.rubric.criteria if item.rubric is not None else None,
        context=context,
    )
    intent = await decisions_svc.decide_intent(
        llm, question=item.stem, message=user_content, context=context, read=read
    )

    if intent is TurnIntent.WITHDRAWAL:
        # Declining a question is not failing it. The check is dropped and nothing reaches the
        # tracer — a learner who would rather move on must be able to, without the refusal
        # itself being recorded as evidence they could not do it.
        log.info("chat.check_withdrawn", conversation_id=str(conversation.id))
        return None, None
    if intent is TurnIntent.DEFERRAL:
        # They engaged without answering, so the question stands — and the reply they are about
        # to get is help they will have had before attempting it.
        conversation.active_item_scaffolds += 1
        return item, None

    if item.rubric_id is None:
        # A check the tutor declared has no standard yet; write one now that it is being
        # answered, from the question alone (S56). Failing to is not a reason to lose the
        # answer — it is graded against the fallback, as before — but a refusal is: the turn
        # is over budget, so nothing is recorded and the question stays open.
        try:
            item = await check_criteria_svc.ensure_criteria(session, llm, learner_id, item)
        except CallRefused:
            return item, None
        except Exception as exc:
            log.warning(
                "check.criteria_unavailable",
                item_id=str(item.id),
                error=type(exc).__name__,
                exc_info=True,
            )

    # Read before grading: `answer_item` returns the posterior, and a posterior with nothing
    # to compare it against is not something a learner can act on.
    kc_ids = [link.kc_id for link in item.kc_links]
    priors = await mastery.estimate_kcs(session, learner_id, kc_ids)
    before = await mastery.where_it_stands(session, learner_id, kc_ids)
    # Read here too, and for the same reason: once this attempt is recorded the count would
    # include it, and "this is the third time" has to mean three counting this one.
    prior_kinds = await mastery.prior_failure_kinds(session, learner_id, kc_ids)
    try:
        result, states = await assessment_svc.answer_item(
            session,
            learner_id,
            item,
            AnswerSubmit(
                response={"text": user_content},
                # Server-counted, like every other assistance signal: it is the conversation's
                # own history that decides whether this was an independent demonstration.
                hints_used=conversation.active_item_scaffolds,
                attempt_id=attempt_id,
            ),
            llm=llm,
            read=read,
        )
    except InvalidResponse:
        # The response does not fit the item type at all. Only SHORT items are ever posed as
        # conversational checks (see below), so this means the conversation is holding an item
        # from elsewhere — leave it open rather than scoring an answer nobody could give.
        log.warning("chat.check_not_answerable", item_id=str(item.id))
        return item, None
    except Exception as exc:
        log.error("chat.check_grading_failed", item_id=str(item.id), error=str(exc), exc_info=True)
        return item, None
    return None, CheckOutcome(
        item=item,
        result=result,
        priors=priors,
        before=before,
        after=await mastery.where_it_stands(session, learner_id, kc_ids),
        states=states,
        prior_kinds=prior_kinds,
    )


async def _pose_check(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    plan_context: PlanGroundingContext,
) -> Item | None:
    """A question to leave with the learner for the plan's active step, or ``None``.

    SHORT only, and that is a correctness constraint rather than a preference: a conversational
    answer arrives as prose, and grading prose against an MCQ reads ``response["choice"]``,
    finds nothing, and scores every answer wrong (see ``short_answer_item_for_kc``). Structured
    item types stay on the session surface, where the client sends a structured answer.
    """
    kc = await session.get(KC, plan_context.kc_id)
    if kc is None or session_runner_svc.is_performed(kc):
        return None  # shown by doing it (W8); the reply points to practice instead
    return await session_runner_svc.short_answer_item_for_kc(
        session, llm, learner_id=learner_id, kc=kc
    )


async def _materialise_declared_check(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    declared: declared_check.DeclaredCheck,
) -> Item | None:
    """Turn a tutor's declaration into a real, gradable item — or ``None`` (S15).

    The component name is resolved against this subject's graph, and a name that resolves to
    nothing is dropped rather than guessed at. The tutor sees the conversation, not the graph,
    so it can name something true and irrelevant, or something that is not a component at all;
    the same rule the detour applies to a diagnosed prerequisite.

    The item is authored **to the learner** (S33) rather than added to the shared bank. A
    question the tutor improvised for one conversation is not something other learners should
    be assessed against — it has no reviewed rubric and no provenance beyond one exchange.
    Scoping it means it can still be reused for *this* learner, which is the right amount of
    permanence for it.

    No rubric yet: criteria and a rated difficulty are written on its first real attempt
    (``app.services.check_criteria``, S56), so a question nobody answers costs nothing.
    """
    # A component shown by doing it is not one a written question can check (W8).
    kcs = [
        kc
        for kc in await knowledge_svc.list_kcs_for_subject(session, subject_id)
        if not session_runner_svc.is_performed(kc)
    ]
    index, _ = prereq_index.index_by_name([(str(kc.id), kc.name) for kc in kcs])
    key = index.get(prereq_index.normalise(declared.component))
    if key is None:
        log.info("chat.declared_check_unresolved", component=declared.component)
        return None
    return await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.SHORT,
            stem=declared.question,
            kcs=[ItemKCRef(kc_id=uuid.UUID(key))],
        ),
        author_learner_id=learner_id,
    )


async def _declared_check_note(
    session: AsyncSession, *, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> str:
    """The invitation to declare a check, aimed at this learner (S56).

    The component is not known until the tutor names it, so the aim is the practice target
    for the learner's estimate over the whole subject — the same target plan-driven items use.
    It steers; it is not recorded. What is recorded is the level the question is rated at when
    it is first answered (``app.services.check_criteria``).
    """
    estimate = await mastery.subject_level(session, learner_id, subject_id)
    return declared_check.instruction(
        difficulty.describe(session_runner_svc.practice_target(estimate))
    )


DOOR_NOTES: dict[Door, str] = {
    "problem": (
        "The learner has brought a problem of their own. Help them do it rather than doing it "
        "for them: find out how far they got, then give the next step only, and ask them to try "
        "it. Give the whole solution only if they ask for it outright."
    ),
    "explain": (
        "The learner has asked for something explained. Explain it. Do not quiz them on it; offer "
        "at most one next step, which they can ignore."
    ),
    "quiz": "The learner has asked to be quizzed. Ask one question now, and no explanation first.",
    "teach_back": (
        "The learner wants to teach an idea back to you. Invite them to explain it in their own "
        "words, and do not explain any of it yourself first."
    ),
}


async def _teach_back_check(
    session: AsyncSession, *, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> Item | None:
    """The learner's explanation of the idea they are on, as a question they can be graded on
    (W9): an ordinary written answer, with criteria written on its first attempt."""
    kc = await session.get(KC, kc_id)
    if kc is None or session_runner_svc.is_performed(kc):
        return None
    return await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.SHORT,
            stem=(
                f"Teach this back in your own words, as if to someone new to it: {kc.name}. Say "
                "what it means and why it works, with an example."
            ),
            kcs=[ItemKCRef(kc_id=kc.id)],
        ),
        author_learner_id=learner_id,
    )


PAUSED_PRACTICE_NOTE = (
    "The learner has paused a practice question to ask about something else. Answer what "
    "they asked. Do not pose a new question, and do not give away the answer to the paused "
    "one; they will return to it."
)


@metered("chat_turn", learner="learner_id", conversation="conversation.id")
@refusal_ends_turn
async def run_tutor_turn(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    conversation: Conversation,
    history: Sequence[Message],
    user_content: str,
    max_tokens: int,
    source_ids: Sequence[uuid.UUID] = (),
    persist_user: bool = True,
    practice_paused: bool = False,
    pose_check: bool = True,
    attempt_id: uuid.UUID | None = None,
    door: Door | None = None,
) -> AsyncIterator[TurnEvent]:
    """Persist the user turn, stream the tutor's reply through the graph, then persist it.

    The conversation's committed goal from the refinement gate (if any) is folded into the
    system prompt so generation stays grounded in it. The learner's active lesson-plan step (if
    any) is folded in the same way, so the plan actually drives the conversation rather than
    sitting beside it — see ``lesson_plan.get_active_step_context``.

    ``conversation.subject_id`` makes that lookup exact instead of the cross-subject heuristic,
    and scopes retrieval-grounded citations (Phase 7) together with ``source_ids``, the
    conversation's explicit narrowing if any — a "general" (subject-less) conversation retrieves
    nothing, cites nothing, and poses no check.

    Learner-global memory (facts/preferences/summaries from past conversations — see
    ``app.memory.retrieval``) is folded in on every turn, not gated behind a subject; this is
    what "wires memory into sessions" — write-back is a separate, on-demand step (see
    ``app.services.memory.write_back``). System-prompt order is pinned: base prompt -> goal ->
    plan-grounding -> check or feedback -> retrieval-grounding -> memory-note.

    **The check (S15).** A subject-scoped conversation leaves one practice question with the
    learner and keeps it there until they answer it, decline it, or the item disappears. While
    it stands, the tutor is told what it is, so its prose and the client's widget ask the same
    thing. When the learner attempts it, the attempt is graded through the same
    ``answer_item`` path guided practice uses — tracer, per-component evidence, diagnosis, plan
    revision — and the grade comes back into this turn's prompt as instructions about what to
    teach. A turn that resolves a check does not pose the next one: the feedback is the turn.

    ``persist_user`` is False when the caller has already written the learner's message
    and linked it to a durable turn record (S51); the content is still carried into this
    turn's model context, it is simply not appended to the transcript a second time.

    ``practice_paused`` (S52) is a side question asked while guided practice holds a question.
    The turn neither resolves nor poses a check and invites no declared one — the paused
    question is the only one in play, and it is not this turn's to grade or replace. The reply
    is counted as help (``practice_scaffolds``) against the learner's eventual attempt at it.

    ``pose_check=False`` suppresses any check this turn would otherwise open — the plan check,
    and a declared one (neither invited nor materialised) — for the turn that answers a learner
    who has just declined a practice question, where the next plan check is that same question
    and a declared one would be a fresh question they did not ask for.

    ``door`` (W9) is how the learner chose to begin. "quiz" and "teach_back" leave a graded
    question with them, "problem" and "explain" never do. Without one, a learner Guru is fairly
    sure likes to lead is not handed the plan's question unasked: how hard Guru steers starts
    from that belief.

    ``attempt_id`` (S34) is this turn's idempotency key for the answer it grades, if any — see
    ``turn_svc.attempt_id_for_turn``. A retried turn derives the same id, so a check this turn
    resolves is graded once even if the first try recorded the grade but failed afterwards.
    """
    conversation_id = conversation.id
    subject_id = conversation.subject_id
    messages = to_chat_messages(history)
    messages.append(ChatMessage(role=ChatRole.USER, content=user_content))
    if persist_user:
        await add_message(session, conversation_id, ChatRole.USER.value, user_content)
        await session.commit()

    context = await learner_context.gather(
        session, llm, learner_id=learner_id, conversation=conversation, query=user_content
    )

    open_check: Item | None = None
    outcome: CheckOutcome | None = None
    if not practice_paused:
        open_check, outcome = await _resolve_check(
            session,
            llm,
            learner_id=learner_id,
            conversation=conversation,
            user_content=user_content,
            attempt_id=attempt_id,
        )
    if door in ("problem", "explain"):
        pose_check = False
    notes: list[str] = []
    check_result: CheckResultRead | None = None
    if outcome is not None:
        kcs = await knowledge_svc.get_kcs(session, [link.kc_id for link in outcome.item.kc_links])
        notes.append(_feedback_note(outcome, {kc.id: kc.name for kc in kcs}))
        check_result = _check_result(outcome, kcs)
        check_result.probe = await probes_svc.offer_for_grade(
            session, learner_id, kc_ids=[kc.id for kc in kcs], result=outcome.result
        )
    elif practice_paused:
        notes.append(PAUSED_PRACTICE_NOTE)
    elif (
        (door == "quiz" or (door is None and context.lead != "learner"))
        and pose_check
        and open_check is None
        and context.plan is not None
        and subject_id is not None
    ):
        # Subject-scoped only, and the asymmetry with plan *grounding* is deliberate. A
        # subject-less conversation still gets grounding from whichever plan the learner was
        # last on, because a soft hint aimed at the wrong subject costs a slightly odd
        # paragraph. A check is not a hint: answering it writes a mastery observation, and
        # writing one against a KC picked by a cross-subject heuristic is evidence about a
        # skill the conversation may have had nothing to do with.
        open_check = await _pose_check(
            session, llm, learner_id=learner_id, plan_context=context.plan
        )
        conversation.active_item_scaffolds = 0
    elif (
        door == "teach_back"
        and open_check is None
        and context.plan is not None
        and subject_id is not None
    ):
        open_check = await _teach_back_check(
            session, learner_id=learner_id, kc_id=context.plan.kc_id
        )
        conversation.active_item_scaffolds = 0
    if door is not None:
        notes.append(DOOR_NOTES[door])
    if open_check is not None:
        notes.append(_check_note(open_check))
    elif subject_id is not None and not practice_paused and pose_check:
        # Only where an answer could be attributed: a subject-less conversation has no graph to
        # resolve a component against, so inviting a declaration there is inviting one that is
        # always dropped. Not on a withdrawal turn either: the learner just declined a
        # question, and a declared one would hand them a fresh check in its place.
        notes.append(
            await _declared_check_note(session, learner_id=learner_id, subject_id=subject_id)
        )

    hits = []
    grounding = None
    scope = await resolve_scope(
        session, learner_id=learner_id, subject_id=subject_id, source_ids=source_ids
    )
    if scope is not None:
        hits = await retrieve(
            session, llm, user_content, scope=scope, limit=get_settings().chat_grounding_limit
        )
        on_component = context.plan is not None and subject_id is not None
        note = (
            await teaching_note(
                session, learner_id, context.plan.kc_id, sources_only=scope.sources_only
            )
            if on_component and context.plan is not None
            else None
        )
        grounding = format_grounding(hits, sources_only=scope.sources_only, component=note)

    system = learner_context.compose(
        TUTOR_SYSTEM_PROMPT,
        context,
        extra=notes,
        grounding=grounding,
        # An open check is a fixed task: the tutor is told not to swap the question, so it must
        # not also be told what level to aim a new one at.
        task_fixed=open_check is not None,
    )

    spec = llm.spec(ModelRole.SMART)
    initial: TutorState = {
        "messages": messages,
        "system": system,
        "max_tokens": max_tokens,
        "reply": "",
        "usage": Usage(),
    }

    reply = ""
    usage = Usage()
    # A posed check or a help count written above is kept even if the learner stops the reply.
    await release_before_model_wait(session)
    try:
        async for mode, payload in build_tutor_graph(llm).astream(
            initial, stream_mode=["custom", "values"]
        ):
            if mode == "custom":
                yield TurnEvent(type="token", text=payload["token"])  # ty: ignore[invalid-argument-type]
            elif mode == "values":
                reply = payload["reply"]  # ty: ignore[invalid-argument-type]
                usage = payload["usage"]  # ty: ignore[invalid-argument-type]
    except CallRefused:
        raise  # the turn ends with its reason: refusal_ends_turn
    except Exception as exc:
        log.error("tutor.stream_failed", error=str(exc), model=spec.model, exc_info=True)
        yield TurnEvent(type="error", detail="generation failed")
        return

    # Stripped before anything else sees it: it is addressed to the system, and a learner
    # reading their own transcript should not find machinery in it.
    reply, declared = declared_check.extract(reply)
    if (
        declared is not None
        and open_check is None
        and subject_id is not None
        and not practice_paused
        and pose_check
    ):
        open_check = await _materialise_declared_check(
            session, learner_id=learner_id, subject_id=subject_id, declared=declared
        )
        if open_check is not None:
            conversation.active_item_scaffolds = 0

    citations = extract_citations(reply, hits)
    assistant = await add_message(
        session,
        conversation_id,
        ChatRole.ASSISTANT.value,
        reply,
        model=spec.model,
        citations=citations,
        check_result=check_result,
        grounding_count=len(hits) if scope is not None else None,
    )
    cost = price_usd(spec.provider, spec.model, usage)  # the client recorded each call (S48)
    if practice_paused:
        conversation.practice_scaffolds += 1
    await session.commit()
    yield TurnEvent(
        type="done",
        message_id=str(assistant.id),
        usage=usage,
        cost_usd=cost,
        item=item_to_read(open_check) if open_check is not None else None,
        # "check" is what tells the router this item is a question still awaiting an answer,
        # rather than one the turn merely mentioned — see ``_phase_after``.
        detail="check" if open_check is not None else "",
        citations=citations,
        check_result=check_result,
    )


async def record_phase(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    phase: ConversationPhase,
    *,
    active_item_id: uuid.UUID | None = None,
) -> None:
    """Persist what the conversation is waiting for, and which item if it is waiting on one.

    Best-effort: a turn that has already streamed its whole reply must not fail because the
    bookkeeping write did. A phase that fails to land degrades to the frontend's old
    behaviour for that one conversation, which is worse than correct but far better than a
    broken stream.
    """
    try:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None:
            return
        conversation.phase = phase
        conversation.active_item_id = active_item_id
        await session.commit()
    except Exception:
        log.warning("chat.phase_not_recorded", conversation_id=str(conversation_id), exc_info=True)
