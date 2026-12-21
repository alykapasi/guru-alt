"""The agentic turn: a bounded tool-calling action, mirroring run_tutor_turn's persistence
shape (app/services/chat.py) but running app/agent/agentic.py's graph instead.
"""

import uuid
from collections.abc import AsyncIterator, Sequence

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.agentic import AgenticState, build_agentic_graph
from app.agent.tools import CitationAccumulator, build_tools
from app.core.config import get_settings
from app.core.db import release_before_model_wait
from app.llm.attribution import metered
from app.llm.meter import CallRefused
from app.llm.pricing import price_usd
from app.llm.registry import LLMClient
from app.llm.types import ChatMessage, ChatRole, ModelRole, ToolCall, Usage
from app.models.chat import Conversation, Message
from app.rag.scope import resolve_scope
from app.services import learner_context
from app.services.grounding import policy_note
from app.services.reply_format import with_reply_format
from app.services.turn_common import (
    TurnEvent,
    add_message,
    extract_citations,
    refusal_ends_turn,
    to_chat_messages,
)

log = structlog.get_logger(__name__)

AGENTIC_SYSTEM_PROMPT = with_reply_format(
    "You are Guru, acting on a specific request. Use the available tools when they would "
    "help answer accurately, then give a clear, concise final answer."
)


@metered("chat_turn", learner="learner_id", conversation="conversation.id")
@refusal_ends_turn
async def run_agentic_turn(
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
) -> AsyncIterator[TurnEvent]:
    """Persist the user turn, run the bounded tool-calling graph, then persist the reply.

    Intra-loop tool-call/tool-result exchanges are not persisted as ``Message`` rows this
    slice — only the user message and the final assistant reply are, exactly like
    ``run_tutor_turn``. ``tool_call`` events stream in-process for the SSE frame only.

    Citations (Phase 7) come only from ``search_materials`` calls actually made this turn —
    unlike ``run_tutor_turn``, there's no upfront retrieval; the model decides if/when to
    search, and the ``CitationAccumulator`` collects whatever it found across every call. That
    is the one piece of context this flow does *not* share with the others, and deliberately:
    it has a search tool, so retrieving into the prompt as well would pay for the same passages
    twice and pre-empt the decision the tool exists to let the model make.

    Everything else about the learner — the conversation's goal, the plan's active step, what
    is remembered about them — is the same context plain chat and guided practice get, assembled
    by ``app.services.learner_context`` (S16). Before that, this flow had none of it: the same
    conversation forgot who it was talking to whenever the learner switched to this mode.

    ``persist_user`` is False when the caller has already written the learner's message
    and linked it to a durable turn record (S51); the content is still carried into this
    turn's model context, it is simply not appended to the transcript a second time.
    """
    conversation_id = conversation.id
    messages = to_chat_messages(history)
    messages.append(ChatMessage(role=ChatRole.USER, content=user_content))
    if persist_user:
        await add_message(session, conversation_id, ChatRole.USER.value, user_content)
        await session.commit()

    context = await learner_context.gather(
        session, llm, learner_id=learner_id, conversation=conversation, query=user_content
    )
    citation_acc = CitationAccumulator()
    scope = await resolve_scope(
        session,
        learner_id=learner_id,
        subject_id=conversation.subject_id,
        source_ids=source_ids,
    )
    tools = build_tools(session, llm, scope=scope, citations=citation_acc)
    spec = llm.spec(ModelRole.SMART)
    initial: AgenticState = {
        "messages": messages,
        # The same grounding rule chat gets (S28), stated up front because this flow's
        # passages arrive later, in search results, rather than in the prompt itself.
        "system": learner_context.compose(
            AGENTIC_SYSTEM_PROMPT,
            context,
            extra=[policy_note(sources_only=scope.sources_only)] if scope is not None else [],
        ),
        "max_tokens": max_tokens,
        "max_iterations": get_settings().agentic_max_iterations,
        "iterations": 0,
        "reply": "",
        "usage": Usage(),
        "pending_tool_calls": [],
        "tool_events": [],
    }

    reply = ""
    usage = Usage()
    pending_tool_calls: list[ToolCall] = []
    await release_before_model_wait(session)
    try:
        async for mode, payload in build_agentic_graph(llm, tools).astream(
            initial, stream_mode=["custom", "values"]
        ):
            if mode == "custom":
                if "token" in payload:
                    yield TurnEvent(type="token", text=payload["token"])  # ty: ignore[invalid-argument-type]
                elif "tool_call" in payload:
                    yield TurnEvent(type="tool_call", detail=payload["tool_call"])  # ty: ignore[invalid-argument-type]
            elif mode == "values":
                reply = payload["reply"]  # ty: ignore[invalid-argument-type]
                usage = payload["usage"]  # ty: ignore[invalid-argument-type]
                pending_tool_calls = payload["pending_tool_calls"]  # ty: ignore[invalid-argument-type]
    except CallRefused:
        raise  # the turn ends with its reason: refusal_ends_turn
    except Exception as exc:
        log.error("agentic.stream_failed", error=str(exc), model=spec.model, exc_info=True)
        yield TurnEvent(type="error", detail="generation failed")
        return

    if pending_tool_calls:
        # Hit max_iterations with the model still mid tool-call — degrade gracefully rather
        # than error, matching the refinement gate's auto-commit-at-max_rounds precedent.
        log.warning("agentic.iteration_cap_hit", conversation_id=str(conversation_id))

    citations = extract_citations(reply, citation_acc.hits)
    assistant = await add_message(
        session,
        conversation_id,
        ChatRole.ASSISTANT.value,
        reply,
        model=spec.model,
        citations=citations,
        # Everything the searches offered this turn (0 if it never searched); None in a General
        # conversation, which has no library to have searched (S28).
        grounding_count=len(citation_acc.hits) if scope is not None else None,
    )
    cost = price_usd(spec.provider, spec.model, usage)  # the client recorded each call (S48)
    await session.commit()
    yield TurnEvent(
        type="done",
        message_id=str(assistant.id),
        usage=usage,
        cost_usd=cost,
        detail="capped" if pending_tool_calls else "",
        citations=citations,
    )
