"""Chat endpoints: conversations + an SSE streaming tutor turn.

``send_message`` dispatches each turn to one of four LangGraph flows: a one-off agentic
tool-using action (``mode="agentic"``, checked first — it bypasses goal negotiation
entirely), the guided-practice workflow (``mode="workflow"``, or whenever one is already
paused mid-practice for this conversation — checked next, also bypassing goal negotiation;
a message to paused practice passes an intent gate first, and a side question is answered by
the tutor while practice is held — see ``_choose_flow``),
the interactive refinement gate (while the conversation has no committed ``goal`` yet), or
the plain tutor turn (once a goal is committed, or the gate was never entered). See
``app/services/refinement.py`` for the gate's persistence orchestration and its dispatch edge
cases (e.g. a lost in-memory checkpoint degrading gracefully to plain chat),
``app/services/agentic.py`` for the agentic turn, and ``app/services/workflow.py`` for the
workflow turn.
"""

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    BlobStoreDep,
    CurrentLearner,
    EngineDep,
    LLMClientDep,
    SessionDep,
    SettingsDep,
)
from app.core.config import get_settings
from app.learning.conversation_evidence import TurnIntent
from app.learning.rubric_grading import RubricGradingError
from app.learning.starting_point import MAX_QUESTIONS
from app.llm import LLMClient
from app.models.chat import Conversation, ConversationPhase, Message, Turn, TurnStatus
from app.models.source import Source
from app.schemas.chat import (
    ChatTurnRequest,
    ConversationCreate,
    ConversationRead,
    ConversationUpdate,
    MessageRead,
    PracticeActionSubmit,
    PracticeStateRead,
    StartingPointRead,
    StartingPointSubmit,
    TurnRead,
)
from app.schemas.source import RemovalImpactRead
from app.services import agentic as agentic_svc
from app.services import chat as svc
from app.services import knowledge as knowledge_svc
from app.services import practice as practice_svc
from app.services import refinement as refinement_svc
from app.services import removal, spend_guard, turn_control, turn_lock
from app.services import starting_point as starting_point_svc
from app.services import turn as turn_svc
from app.services import workflow as workflow_svc
from app.services.assessment import item_to_read
from app.services.turn_common import TurnEvent, add_message, error_frame
from app.services.turn_control import Interrupted
from app.storage.base import BlobStore

log = structlog.get_logger(__name__)

router = APIRouter(tags=["chat"])


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj)}\n\n"


@router.post("/conversations", response_model=ConversationRead, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    data: ConversationCreate, session: SessionDep, learner: CurrentLearner
):
    if data.subject_id is not None:
        subject = await knowledge_svc.get_subject(session, data.subject_id)
        if subject is None or not knowledge_svc.is_visible_to(subject, learner.id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "subject not found")
    if data.kind == "session" and data.subject_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "a session conversation requires a subject_id"
        )
    if data.source_ids:
        if data.subject_id is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "source_ids requires a subject_id to narrow within"
            )
        sources = (
            await session.scalars(select(Source).where(Source.id.in_(data.source_ids)))
        ).all()
        if len(sources) != len(set(data.source_ids)):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "one or more sources not found")
        for source in sources:
            if source.learner_id != learner.id or source.subject_id != data.subject_id:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "one or more sources don't belong to this learner/subject",
                )
    return await svc.create_conversation(
        session,
        learner.id,
        data.title,
        kind=data.kind,
        subject_id=data.subject_id,
        source_ids=data.source_ids,
    )


class ConversationPage(BaseModel):
    """One page of the learner's conversations, newest first (S62)."""

    conversations: list[ConversationRead]
    has_more: bool


@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    session: SessionDep,
    settings: SettingsDep,
    learner: CurrentLearner,
    archived: Annotated[bool, Query()] = False,
    limit: int | None = None,
    before: uuid.UUID | None = None,
):
    """A page of conversations; ``before`` walks back. Bounded by default, clamped not refused."""
    size = limit if limit is not None else settings.chat_conversation_page_size
    size = max(1, min(size, settings.chat_conversation_page_max))
    rows, has_more = await svc.list_conversations(
        session, learner.id, archived=archived, limit=size, before=before
    )
    return ConversationPage(
        conversations=[ConversationRead.model_validate(c) for c in rows], has_more=has_more
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationRead)
async def read_conversation(
    conversation_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    """One conversation, archived or not — what the chat page opens, whatever page it is on."""
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation


def _refuse_if_archived(conversation: Conversation) -> None:
    """An archived conversation is read-only until unarchived (S61)."""
    if conversation.archived_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "archived", "message": "Unarchive this conversation to continue it."},
        )


@router.post("/conversations/{conversation_id}/archive", response_model=ConversationRead)
async def archive_conversation(
    conversation_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    """Out of the list and read-only, reversibly (S61); its memories stay current."""
    conversation = await removal.set_conversation_archived(
        session, learner.id, conversation_id, archived=True
    )
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation


@router.post("/conversations/{conversation_id}/unarchive", response_model=ConversationRead)
async def unarchive_conversation(
    conversation_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    conversation = await removal.set_conversation_archived(
        session, learner.id, conversation_id, archived=False
    )
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
async def update_conversation(
    conversation_id: uuid.UUID,
    data: ConversationUpdate,
    session: SessionDep,
    learner: CurrentLearner,
):
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return await svc.update_conversation_title(session, conversation, data.title)


@router.get("/conversations/{conversation_id}/removal", response_model=RemovalImpactRead)
async def conversation_removal(
    conversation_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    """What deleting this conversation would keep, and what forgetting would also remove."""
    impact = await removal.conversation_impact(session, learner.id, conversation_id)
    if impact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return asdict(impact)


@router.delete("/conversations/{conversation_id}", response_model=RemovalImpactRead)
async def delete_conversation(
    conversation_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
    forget: Annotated[bool, Query()] = False,
):
    """Delete a conversation now (S61). With ``forget``, the memories it taught go too (V11)."""
    impact = await removal.delete_conversation(session, learner.id, conversation_id, forget=forget)
    if impact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return asdict(impact)


class MessagePage(BaseModel):
    """One page of a transcript, oldest first, plus whether older messages exist (S62)."""

    messages: list[MessageRead]
    has_more: bool


@router.get("/conversations/{conversation_id}/messages", response_model=MessagePage)
async def list_messages(
    conversation_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    learner: CurrentLearner,
    limit: int | None = None,
    before: uuid.UUID | None = None,
):
    """A page of this conversation, newest page by default; ``before`` walks backwards.

    The page is bounded rather than optional. An unbounded transcript read is a query whose
    cost grows with how much the learner has said, and the conversation big enough to break it
    is the one they care most about.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    size = limit if limit is not None else settings.chat_transcript_page_size
    # Clamped, not rejected. A client asking for more than the ceiling wants as much
    # transcript as it can have, and a 422 there would be a worse answer than the ceiling.
    size = max(1, min(size, settings.chat_transcript_page_max))
    messages, has_more = await svc.list_messages(
        session, conversation_id, limit=size, before=before
    )
    return MessagePage(
        messages=[MessageRead.model_validate(m) for m in messages], has_more=has_more
    )


class TurnFlow(StrEnum):
    """Which of the four flows a turn was routed to."""

    REFINEMENT = "refinement"
    TUTOR = "tutor"
    AGENTIC = "agentic"
    WORKFLOW = "workflow"


@dataclass(frozen=True)
class FlowChoice:
    """Which of the four flows a turn belongs to, and the state the choice was made against."""

    flow: TurnFlow
    workflow_paused: bool
    resume: bool  # only meaningful for the workflow and refinement graphs
    # A tutor turn answering a side question while guided practice is paused (S52): the
    # workflow's question stays open but untouched, and this is the item it is holding.
    practice_paused: bool = False
    paused_item_id: uuid.UUID | None = None
    # False on the turn right after the learner declined a practice question: posing a plan
    # check there would put the question they just declined straight back in front of them.
    pose_check: bool = True


def _paused_tutor(item_id: uuid.UUID) -> FlowChoice:
    return FlowChoice(
        TurnFlow.TUTOR,
        workflow_paused=True,
        resume=False,
        practice_paused=True,
        paused_item_id=item_id,
    )


def _open_check_id(event: TurnEvent) -> uuid.UUID | None:
    """The item a ``done`` event leaves awaiting an answer, if any.

    Only a tutor turn's own check qualifies, and it says so by marking the item ``check``
    (S15). Every other item on a done event is informational rather than pending: the
    guided-practice workflow reports the item it has just *finished* grading, so recording
    that one as active would leave the conversation waiting for an answer to a question the
    learner already answered — and hand their next message to the grader for it.
    """
    if event.detail != "check" or event.item is None:
        return None
    return event.item.id


def _phase_after(
    flow: TurnFlow,
    *,
    awaiting_reply: bool,
    workflow_paused: bool,
    check_open: bool,
    practice_paused: bool = False,
) -> ConversationPhase:
    """What the conversation is waiting for now the turn has ended.

    Three signals, and all three are needed. ``awaiting_reply`` says the turn ended by asking
    the learner for something rather than answering them — but the gate and the workflow both
    emit it, for entirely different things, so the flow says *what* is being asked for. A tutor
    or agentic reply asks for nothing, which is exactly the case the frontend's old inference
    got wrong: it read "no goal, assistant spoke last" as a goal proposal.

    ``check_open`` is the tutor flow's version of the same claim (S15): a plain-chat turn that
    left a practice question with the learner *is* waiting on an answer, and saying so is what
    makes the next message reach the grader instead of being read as more conversation.

    A committing gate turn emits ``committed`` and never ``awaiting_reply`` (see
    ``app/services/refinement.py``), so commitment needs no separate flag here.

    ``workflow_paused`` covers the one case where this turn's own events are not the whole
    story: ``mode="agentic"`` is checked before a paused workflow, so an agentic interjection
    steps *around* a practice item without answering it. The item is still in play afterwards,
    and the next message resumes it — so reporting CHATTING would be a phase that disagrees
    with what the very next turn does.

    ``practice_paused`` outranks all of them (S52): a tutor turn that answered a side question
    during a pause leaves the pause standing, so the learner's next message is conversation too
    until they explicitly go back to the question.
    """
    if practice_paused:
        return ConversationPhase.PRACTICE_PAUSED
    if awaiting_reply:
        if flow is TurnFlow.WORKFLOW:
            return ConversationPhase.AWAITING_ANSWER
        if flow is TurnFlow.REFINEMENT:
            return ConversationPhase.GOAL_PROPOSED
    if workflow_paused and flow is not TurnFlow.WORKFLOW:
        return ConversationPhase.AWAITING_ANSWER
    if check_open:
        return ConversationPhase.AWAITING_ANSWER
    return ConversationPhase.CHATTING


async def _choose_flow(
    llm: LLMClient,
    *,
    conversation: Conversation,
    data: ChatTurnRequest,
    history: Sequence[Message],
    learner_id: uuid.UUID,
    session: AsyncSession,
) -> FlowChoice:
    """Pick the flow this turn belongs to, before the turn is opened or anything is generated.

    Separate from building the stream because the turn record (S51) has to be opened — and
    committed — between the two: the flow is part of what an interrupted turn should say about
    itself, and opening the turn is what writes the learner's message.

    Not side-effect free. Choosing can call the FAST intent gate (a logged model call) and
    commit practice state: releasing a stale pause, pausing on a deferral, and — on a
    withdrawal — performing the skip itself. Those commits land before the turn is opened, so
    they stand even if opening or streaming the turn later fails.

    **While guided practice waits (S52).** A message sent to a paused workflow is no longer
    assumed to be an answer. While the phase is ``PRACTICE_PAUSED`` every message goes to the
    tutor, ungated and ungraded — the question is held, not resumed. Otherwise the message
    passes the intent gate first: a deferral pauses practice and is answered by the tutor, a
    withdrawal skips the question (no evidence), and only an attempt resumes the graph to be
    graded. A rating or photos skip the gate: they can only be an answer. A pause whose
    checkpoint has gone (stale or lost) is released, and the turn is ordinary chat.
    """
    paused_item = await workflow_svc.paused_item_id(
        llm, session, conversation.id, learner_id=learner_id
    )
    workflow_awaiting = paused_item is not None
    if conversation.phase == ConversationPhase.PRACTICE_PAUSED and not workflow_awaiting:
        # The pause outlived the practice it was holding (it went stale or was lost).
        conversation.phase = ConversationPhase.CHATTING
        conversation.active_item_id = None
        conversation.practice_scaffolds = 0
        await session.commit()
    if data.mode == "agentic":
        # An interjection steps around practice, paused or not: a pause stays a pause (only the
        # explicit control resumes), and an open question stays open.
        held = paused_item is not None and conversation.phase == ConversationPhase.PRACTICE_PAUSED
        return FlowChoice(
            TurnFlow.AGENTIC,
            workflow_paused=workflow_awaiting,
            resume=False,
            practice_paused=held,
            paused_item_id=paused_item if held else None,
        )
    if paused_item is not None:
        # Before anything that resumes the graph: a paused practice still has a live
        # checkpoint, and only the explicit practice control may resume it.
        if conversation.phase == ConversationPhase.PRACTICE_PAUSED:
            # This includes a request carrying a rating: while paused a rating is not an answer.
            return _paused_tutor(paused_item)
        if data.rating is None and not data.photo_ids:
            intent = await practice_svc.classify_paused_message(
                session,
                llm,
                learner_id=learner_id,
                conversation=conversation,
                item_id=paused_item,
                content=data.content,
            )
            if intent is TurnIntent.DEFERRAL or (
                intent is TurnIntent.ATTEMPT
                # A task to do (W8) is answered with a photo or a rating, never in words.
                and await practice_svc.is_performance(session, paused_item)
            ):
                conversation.phase = ConversationPhase.PRACTICE_PAUSED
                conversation.active_item_id = paused_item
                await session.commit()
                return _paused_tutor(paused_item)
            if intent is TurnIntent.WITHDRAWAL:
                if conversation.phase not in (
                    ConversationPhase.AWAITING_ANSWER,
                    ConversationPhase.PRACTICE_PAUSED,
                ):
                    # The live checkpoint is the truth; a phase that disagrees with it (e.g. a
                    # failed best-effort phase write) must not turn a decline into a conflict.
                    conversation.phase = ConversationPhase.AWAITING_ANSWER
                await practice_svc.skip(
                    session, llm, learner_id=learner_id, conversation=conversation
                )
                return FlowChoice(
                    TurnFlow.TUTOR, workflow_paused=False, resume=False, pose_check=False
                )
        return FlowChoice(TurnFlow.WORKFLOW, workflow_paused=True, resume=True)
    if data.mode == "workflow":
        return FlowChoice(TurnFlow.WORKFLOW, workflow_paused=False, resume=False)
    if conversation.goal is not None or data.door is not None:
        return FlowChoice(TurnFlow.TUTOR, workflow_paused=False, resume=False)
    if await refinement_svc.is_awaiting_reply(llm, conversation.id):
        return FlowChoice(TurnFlow.REFINEMENT, workflow_paused=False, resume=True)
    if not history:
        return FlowChoice(TurnFlow.REFINEMENT, workflow_paused=False, resume=False)
    # Goal never committed, gate not mid-flight, but the conversation already has history —
    # the gate's in-memory checkpoint was lost (e.g. a restart) or this conversation predates
    # the gate. Degrade to plain chat rather than re-asking "what do you want to learn?"
    # mid-conversation.
    log.warning("refinement.gate_state_lost", conversation_id=str(conversation.id))
    return FlowChoice(TurnFlow.TUTOR, workflow_paused=False, resume=False)


def _build_stream(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    conversation: Conversation,
    data: ChatTurnRequest,
    choice: FlowChoice,
    history: Sequence[Message],
    blobs: BlobStore,
) -> AsyncIterator[Any]:
    """The chosen flow's (not yet started) stream.

    Every flow is told ``persist_user=False``: the learner's message was already written when
    the turn was opened, so writing it again here would duplicate it on a retry.
    """
    settings = get_settings()
    # Computed once and threaded into both flows that can grade an answer this turn, so a
    # retried turn (same client_turn_id) replays that grade instead of recording it twice
    # (S34) — see turn_svc.attempt_id_for_turn.
    attempt_id = turn_svc.attempt_id_for_turn(data.client_turn_id)
    if choice.flow is TurnFlow.AGENTIC:
        return agentic_svc.run_agentic_turn(
            session,
            llm,
            learner_id=learner_id,
            conversation=conversation,
            history=history,
            user_content=data.content,
            max_tokens=settings.chat_max_tokens,
            source_ids=conversation.source_ids,
            persist_user=False,
        )
    if choice.flow is TurnFlow.WORKFLOW:
        return workflow_svc.run_workflow_turn(
            session,
            llm,
            learner_id=learner_id,
            conversation=conversation,
            user_content=data.content,
            rating=data.rating,
            photo_ids=data.photo_ids,
            blobs=blobs,
            max_tokens=settings.chat_max_tokens,
            max_rounds=settings.workflow_max_rounds,
            resume=choice.resume,
            source_ids=conversation.source_ids,
            persist_user=False,
            attempt_id=attempt_id,
        )
    if choice.flow is TurnFlow.REFINEMENT:
        return refinement_svc.run_refinement_turn(
            session,
            llm,
            learner_id=learner_id,
            conversation=conversation,
            user_content=data.content,
            satisfied=data.satisfied,
            max_tokens=settings.chat_max_tokens,
            max_rounds=settings.refinement_max_rounds,
            resume=choice.resume,
            persist_user=False,
        )
    return svc.run_tutor_turn(
        session,
        llm,
        learner_id=learner_id,
        conversation=conversation,
        history=history,
        user_content=data.content,
        max_tokens=settings.chat_max_tokens,
        source_ids=conversation.source_ids,
        persist_user=False,
        practice_paused=choice.practice_paused,
        pose_check=choice.pose_check,
        door=data.door,
        attempt_id=attempt_id,
    )


@router.get("/conversations/{conversation_id}/turns", response_model=list[TurnRead])
async def list_turns(
    conversation_id: uuid.UUID, session: SessionDep, learner: CurrentLearner, limit: int = 5
):
    """The conversation's most recent turns, newest first — how an interruption becomes visible.

    Reading this also reaps turns abandoned by a disconnect or a restart, so a stranded
    ``pending`` row is reported as ``cancelled`` rather than as work still in progress.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return await turn_svc.recent_turns(session, conversation_id, limit=max(1, min(limit, 50)))


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
)
async def stop_turn(
    conversation_id: uuid.UUID,
    turn_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
    db_engine: EngineDep,
) -> dict[str, str]:
    """Ask a running turn to stop (S47). Its text so far is kept as the reply.

    409 when the turn is not running — it finished first, or the process running it is gone —
    which a client racing a finishing turn can ignore: its ``done`` has arrived or will.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    turn = await session.get(Turn, turn_id)
    if turn is None or turn.conversation_id != conversation_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "turn not found")
    if turn.status != TurnStatus.PENDING or not await turn_lock.is_active(session, conversation_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "this turn is not running")
    await turn_control.request_stop(db_engine, turn_id)
    return {"status": "stopping"}


@router.post("/conversations/{conversation_id}/practice", response_model=PracticeStateRead)
async def practice_action(
    conversation_id: uuid.UUID,
    data: PracticeActionSubmit,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
    db_engine: EngineDep,
):
    """Pause, resume, or skip guided practice explicitly (S52) — the frontend's own controls,
    as opposed to the intent gate that infers a pause/skip from an ordinary chat message.

    One turn at a time here too: held under the same conversation-wide claim ``messages`` uses,
    so an explicit control cannot race a turn already in flight for this conversation.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    _refuse_if_archived(conversation)
    claim = await turn_lock.claim(db_engine, conversation_id)
    if claim is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "a turn is already in progress for this conversation"
        )
    try:
        action = {
            "pause": practice_svc.pause,
            "resume": practice_svc.resume,
            "skip": practice_svc.skip,
        }
        state = await action[data.action](
            session, llm, learner_id=learner.id, conversation=conversation
        )
    except practice_svc.PracticeConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    finally:
        await claim.release()
    return PracticeStateRead(
        phase=state.phase.value,
        item=item_to_read(state.item) if state.item is not None else None,
        prompt=state.prompt,
        ended=state.ended,
    )


@router.post("/conversations/{conversation_id}/starting-point", response_model=StartingPointRead)
async def find_starting_point(
    conversation_id: uuid.UUID,
    data: StartingPointSubmit,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
    db_engine: EngineDep,
):
    """Find where to start in a new subject, one question at a time (W7).

    Called when a session opens, and for each thing the learner does until no ``item`` comes
    back; the lesson then opens with an ordinary message. Held under the same claim as a turn.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    _refuse_if_archived(conversation)
    claim = await turn_lock.claim(db_engine, conversation_id)
    if claim is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "a turn is already in progress for this conversation"
        )
    try:
        asked = await starting_point_svc.take_turn(
            session,
            llm,
            learner_id=learner.id,
            conversation=conversation,
            action=data.action,
            text=data.text,
            attempt_id=data.attempt_id,
        )
    except RubricGradingError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "automatic grading failed; please retry"
        ) from exc
    finally:
        await claim.release()
    return StartingPointRead(
        item=item_to_read(asked.item) if asked.item is not None else None,
        number=asked.number,
        max_questions=MAX_QUESTIONS,
    )


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: uuid.UUID,
    data: ChatTurnRequest,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
    db_engine: EngineDep,
    blobstore: BlobStoreDep,
) -> StreamingResponse:
    """Persist the user turn, then stream the tutor's reply as Server-Sent Events.

    One turn at a time per conversation: an overlapping request is refused rather than
    allowed to interleave messages or resume the same paused graph twice (see
    ``app.services.turn_lock``). The claim is held until the stream ends, however it ends.

    The turn is recorded before generation and closed on every path out of it (S51). A client
    that supplies ``client_turn_id`` gets retry for free: repeating a failed turn regenerates
    from the same learner message, and repeating a completed one is refused rather than
    answered twice.
    """
    conversation = await svc.get_conversation(session, conversation_id, learner_id=learner.id)
    if conversation is None or conversation.learner_id != learner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    _refuse_if_archived(conversation)

    # An early refusal before a turn is claimed (S47; 429 via the app's handler). Every call in
    # the turn is admitted too.
    await spend_guard.check(session, learner.id)

    # Before the claim, not after: reaping reads the claim as its liveness signal, so our own
    # would make this conversation's abandoned turns look alive.
    await turn_svc.reap_stale(session, conversation_id)

    claim = await turn_lock.claim(db_engine, conversation_id)
    if claim is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "a turn is already in progress for this conversation"
        )
    try:
        existing = await turn_svc.resolve_client_turn(session, conversation_id, data.client_turn_id)
        settings = get_settings()
        # The window a turn carries, not the whole transcript — see svc.recent_messages. On a
        # retry it already contains this turn's own message, which ``history_without`` removes:
        # the flow re-appends the content itself, and the "is this conversation empty?" test
        # that routes a first turn to the gate has to answer the same way it did the first time.
        history = turn_svc.history_without(
            await svc.recent_messages(
                session, conversation_id, limit=settings.chat_history_max_messages
            ),
            existing,
        )
        choice = await _choose_flow(
            llm,
            conversation=conversation,
            data=data,
            history=history,
            learner_id=learner.id,
            session=session,
        )
        turn = await turn_svc.open_turn(
            session,
            conversation_id=conversation_id,
            flow=choice.flow.value,
            content=data.content,
            client_turn_id=data.client_turn_id,
            existing=existing,
        )
        stream = _build_stream(
            session,
            llm,
            learner_id=learner.id,
            conversation=conversation,
            data=data,
            choice=choice,
            history=history,
            blobs=blobstore,
        )
        # A plain id, not ``turn.id`` read later: a Stop rolls the session back, which expires
        # every loaded object, and reading one afterwards is a lazy load outside async context.
        turn_id = turn.id
        control = turn_control.TurnControl(turn_id, deadline_s=settings.turn_deadline_seconds)
    except turn_svc.TurnAlreadyCompleted as exc:
        await claim.release()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "this turn has already been answered"
        ) from exc
    except Exception:
        await claim.release()
        raise

    async def event_stream() -> AsyncIterator[str]:
        awaiting_reply = False
        check_open = False
        active_item: uuid.UUID | None = None
        # None until a terminal event arrives. A stream that ends without one did not finish —
        # the client's old reading of EOF as success is exactly what this records against.
        outcome: TurnStatus | None = None
        assistant_message_id: uuid.UUID | None = None
        error: str | None = None
        streamed: list[str] = []
        async with control:
            await control.listen(claim)
            # First, so the client can address a Stop to this turn.
            yield _sse({"type": "turn", "turn_id": str(turn_id)})
            async for ev in control.run(stream):
                if isinstance(ev, Interrupted):
                    # The flow was cancelled at an await; anything it had not committed rolls
                    # back, exactly as for a disconnect. What the learner saw is kept (S47).
                    await session.rollback()
                    text_so_far = "".join(streamed)
                    if text_so_far:
                        message = await add_message(
                            session,
                            conversation_id,
                            "assistant",
                            text_so_far,
                            interrupted=ev.value,
                            turn_id=turn_id,
                        )
                        assistant_message_id = message.id
                    if ev is Interrupted.STOPPED:
                        outcome = TurnStatus.STOPPED
                        stopped_id = str(assistant_message_id) if assistant_message_id else None
                        yield _sse({"type": "stopped", "message_id": stopped_id})
                    else:
                        outcome, error = TurnStatus.FAILED, "deadline"
                        yield _sse(
                            {
                                "type": "error",
                                "detail": turn_control.DEADLINE_DETAIL,
                                "code": "deadline",
                            }
                        )
                    break
                if ev.type == "token":
                    streamed.append(ev.text)
                    yield _sse({"type": "token", "text": ev.text})
                elif ev.type == "error":
                    outcome, error = TurnStatus.FAILED, ev.code or ev.detail
                    yield _sse(error_frame(ev))
                elif ev.type == "done":
                    outcome = TurnStatus.COMPLETED
                    assistant_message_id = uuid.UUID(ev.message_id) if ev.message_id else None
                    posed = _open_check_id(ev)
                    if posed is not None:
                        check_open, active_item = True, posed
                    yield _sse(
                        {
                            "type": "done",
                            "message_id": ev.message_id,
                            "usage": {
                                "input_tokens": ev.usage.input_tokens,
                                "output_tokens": ev.usage.output_tokens,
                            },
                            "cost_usd": ev.cost_usd,
                            "item": ev.item.model_dump(mode="json") if ev.item else None,
                            "detail": ev.detail,
                            "citations": ev.citations,
                            # Present only on a turn that graded an answer the learner gave in
                            # conversation (S15) — null on every other turn, which is most of them.
                            "check_result": (
                                ev.check_result.model_dump(mode="json") if ev.check_result else None
                            ),
                        }
                    )
                elif ev.type == "awaiting_reply":
                    awaiting_reply = True
                    outcome = TurnStatus.COMPLETED
                    active_item = ev.item.id if ev.item else None
                    yield _sse(
                        {
                            "type": "awaiting_reply",
                            "text": ev.text,
                            "detail": ev.detail,
                            "item": ev.item.model_dump(mode="json") if ev.item else None,
                            "citations": ev.citations,
                            # Guided practice reports the attempt it just graded here, mid-round,
                            # where the learner is about to answer the same question again (S15).
                            "check_result": (
                                ev.check_result.model_dump(mode="json") if ev.check_result else None
                            ),
                            # The opening turn's lesson, read as blocks; the client swaps its
                            # own streaming reading for this one (app.learning.lesson_blocks).
                            "blocks": [b.model_dump(mode="json") for b in ev.blocks],
                        }
                    )
                elif ev.type == "committed":
                    outcome = TurnStatus.COMPLETED
                    yield _sse({"type": "committed", "goal": ev.text, "detail": ev.detail})
                elif ev.type == "tool_call":
                    yield _sse({"type": "tool_call", "detail": ev.detail})

        # Only a completed turn decides what the conversation waits for. A failed, stopped or
        # cut-off one leaves the previous phase standing: an open check stays open, so the
        # learner's retried answer is still graded.
        if outcome is TurnStatus.COMPLETED:
            await svc.record_phase(
                session,
                conversation_id,
                _phase_after(
                    choice.flow,
                    awaiting_reply=awaiting_reply,
                    workflow_paused=choice.workflow_paused,
                    check_open=check_open,
                    practice_paused=choice.practice_paused,
                ),
                active_item_id=choice.paused_item_id if choice.practice_paused else active_item,
            )
        await turn_svc.close_turn(
            session,
            turn_id,
            outcome or TurnStatus.CANCELLED,
            assistant_message_id=assistant_message_id,
            error=error if outcome else "the stream ended without a terminal event",
        )

    async def guarded_stream() -> AsyncIterator[str]:
        # A client that disconnects mid-stream never reaches event_stream's closing writes, so
        # the turn stays `pending` and is reaped as `cancelled` on the next read. Recording it
        # here instead is not an option: the request task is already being cancelled, so any
        # await in this finally is cancelled with it.
        try:
            async for chunk in event_stream():
                yield chunk
        finally:
            await claim.release()

    return StreamingResponse(guarded_stream(), media_type="text/event-stream")
