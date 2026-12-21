"""The guided-practice workflow as a LangGraph HITL subgraph.

Loop: ``present`` (LLM presents a worked example + practice problem, streaming tokens) ->
``await_response`` (pauses via ``interrupt()`` until the learner attempts it) -> ``grade``
(grades the attempt through the existing answer->tracer->plan-revise transaction) -> ``respond``
(LLM gives feedback, streaming tokens) -> conditional: correct or out of rounds -> ``END``, else
back to ``await_response``. One round can grade nothing: a self-rated flashcard answered without
a rating goes straight back to ``await_response`` to be asked again, rather than being scored on
a rating nobody gave.

Unlike the plain tutor graph, this one is compiled **with a checkpointer** — the pause/resume
across HTTP requests requires LangGraph to persist state between the interrupt and its resume
(same mechanism and the same Postgres-backed saver as ``app/agent/refinement.py`` — see
``app/agent/checkpointing.py``). Unlike refinement, ``grade`` also writes
to the DB mid-graph — it closes over ``session``/``learner_id`` (passed into
``build_workflow_graph``, never stored in state, which must stay checkpoint-serializable). The
dispatcher (``app/services/workflow.py``) rebuilds the graph fresh each request with that
request's own ``session``/``llm``, exactly like ``build_refinement_graph(llm)`` already is.
"""

import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import checkpointing
from app.agent.state import WorkflowState
from app.core.db import release_before_model_wait
from app.learning import feedback, lesson_blocks, mastery, photo_grading, skills
from app.llm.registry import LLMClient
from app.llm.types import ChatMessage, ChatRole, ModelRole, Usage
from app.models.assessment import SELF_GRADABLE, EvidenceKind, ItemType
from app.schemas.assessment import AnswerSubmit
from app.services import assessment as assessment_svc
from app.services import knowledge as knowledge_svc
from app.services import probes as probes_svc
from app.services.turn_common import build_check_result
from app.storage.base import BlobStore

__all__ = ["WorkflowState", "build_workflow_graph", "workflow_config"]


WORKFLOW_GRAPH_VERSION = 2
"""Bump when this graph's nodes, edges or state keys change (S17). Every checkpoint is stamped
with it and one stamped otherwise is dropped on resume; ``tests/test_graph_versions.py`` pins
the shape so a change without a bump fails."""


def _over(state: WorkflowState) -> bool:
    return bool(state["correct"] or state.get("reported") or state["rounds"] >= state["max_rounds"])


def workflow_config(thread_id: str) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread_id},
        "metadata": {"graph_version": WORKFLOW_GRAPH_VERSION},
    }


def build_workflow_graph(
    llm: LLMClient,
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID | None = None,
    blobs: BlobStore | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    async def _stream(messages: list[ChatMessage], system: str, max_tokens: int) -> dict[str, Any]:
        """Shared body for ``present``/``respond`` — one SMART call, streamed.

        Both follow database work (the turn's setup; grading and its reads), so the
        transaction ends here rather than staying open, holding a connection, for the reply.
        """
        await release_before_model_wait(session)
        writer = get_stream_writer()
        parts: list[str] = []
        usage = Usage()
        async for chunk in llm.stream(
            ModelRole.SMART, messages, system=system, max_tokens=max_tokens
        ):
            if chunk.text:
                parts.append(chunk.text)
                writer({"token": chunk.text})
            if chunk.usage is not None:
                usage = chunk.usage
        text = "".join(parts)
        new_messages = [*messages, ChatMessage(role=ChatRole.ASSISTANT, content=text)]
        return {"messages": new_messages, "last_message": text, "usage": usage}

    async def present(state: WorkflowState) -> dict[str, Any]:
        # The block layout is asked for here and not kept in ``state["system"]``: `respond`
        # builds on that prompt, and its feedback is prose, not another lesson.
        system = f"{state['system']}\n\n{lesson_blocks.BLOCK_FORMAT_SYSTEM_PROMPT}"
        return await _stream(state["messages"], system, state["max_tokens"])

    async def await_response(state: WorkflowState) -> dict[str, Any]:
        reply = interrupt({"prompt": state["last_message"], "round": state["rounds"] + 1})
        response_text = reply.get("response_text", "")
        messages = [*state["messages"], ChatMessage(role=ChatRole.USER, content=response_text)]
        return {
            "messages": messages,
            "response_text": response_text,
            "rating": reply.get("rating"),
            "photo_ids": reply.get("photo_ids"),
            # Help given while this same question was paused for a side discussion (S52) —
            # see `grade` below.
            "scaffolds": int(reply.get("scaffolds", 0)),
            # A fresh reply supersedes any pending re-ask, so `grade` decides this round on its
            # own merits rather than inheriting the last one's verdict.
            "awaiting_rating": False,
            # This turn's answer id (S34), carried on the resume payload — see `grade` below.
            "attempt_id": reply.get("attempt_id"),
        }

    async def grade(state: WorkflowState) -> dict[str, Any]:
        item = await assessment_svc.get_item_for(
            session, uuid.UUID(state["item_id"]), learner_id=learner_id, subject_id=subject_id
        )
        if item is None:
            return {"score": 0.0, "correct": False, "rounds": state["rounds"] + 1}
        kc_ids = [link.kc_id for link in item.kc_links]
        # Read before grading: a posterior on its own gives the learner no baseline, and the
        # report they see is a movement (S15).
        priors = await mastery.estimate_kcs(session, learner_id, kc_ids)
        before = await mastery.where_it_stands(session, learner_id, kc_ids)
        # Counted before the attempt is recorded, so the number means "times before this one".
        prior_kinds = await mastery.prior_failure_kinds(session, learner_id, kc_ids)
        # A flashcard is graded by the learner's own rating, so it needs the rating — not the
        # prose the other item types are graded from. This is the only node that knows the
        # item's type, which is why the branch lives here rather than in the service.
        doing = ItemType(item.item_type) is ItemType.PERFORMANCE
        if doing and state.get("photo_ids"):
            response = {"photo_ids": state["photo_ids"]}
        elif doing or ItemType(item.item_type) in SELF_GRADABLE:
            if state.get("rating") is None:
                # No rating means the learner replied in prose to a card that asks for one.
                # Re-ask rather than guess: inventing a rating would write self-reported
                # evidence the learner never gave. The round is not consumed, and the usage
                # carried on the checkpoint is cleared: this round calls no model, and the
                # dispatcher bills whatever `usage` it is handed.
                return {"rounds": state["rounds"], "awaiting_rating": True, "usage": Usage()}
            response = {"rating": state["rating"]}
        else:
            response = {"text": state["response_text"]}
        result, states = await assessment_svc.answer_item(
            session,
            learner_id,
            item,
            # Every round past the first followed a hint on this same problem (see `respond`),
            # so the round count *is* the help given. Reporting it stops three scaffolded
            # rounds from reading as three independent demonstrations (app.learning.evidence).
            AnswerSubmit(
                response=response,
                # A paused side discussion (S52) is the same kind of help as another round on
                # the same problem — both are given before this attempt, so both discount it.
                hints_used=state["rounds"] + state.get("scaffolds", 0),
                # This round's idempotency key (S34), carried in from the resume payload: a
                # retried turn resumes with the same one, so this replays the first grade
                # instead of recording the answer twice.
                attempt_id=uuid.UUID(raw) if (raw := state.get("attempt_id")) else None,
            ),
            llm=llm,
            blobs=blobs,
            # Guided practice usually shows a worked example before posing the problem, so even
            # a first-round answer came straight after being taught — except a check-first step
            # (S24), which poses the problem cold to confirm a provisional component rather than
            # teach it. Either way the answer counts as evidence as before; a taught-first one
            # just cannot disprove a prerequisite detour (S11).
            taught_first=state.get("taught_first", True),
        )
        kcs = await knowledge_svc.get_kcs(session, kc_ids)
        report = build_check_result(
            item_id=item.id,
            result=result,
            priors=priors,
            states=states,
            kcs=kcs,
            before=before,
            after=await mastery.where_it_stands(session, learner_id, kc_ids),
            prior_kinds=prior_kinds,
        )
        # After the report is built: the offer is committed on its own (W3).
        report.probe = await probes_svc.offer_for_grade(
            session, learner_id, kc_ids=kc_ids, result=result
        )
        reported = doing and result.evidence_kind is EvidenceKind.SELF_REPORTED
        return {
            "reported": reported,
            "score": result.score,
            "correct": result.correct,
            # Dumped to plain JSON: this rides the checkpointer (S17), same
            # serializable-primitives rule as ``item_id``.
            "check_result": report.model_dump(mode="json"),
            # The diagnosis picks the teaching move here exactly as it does in plain chat,
            # through the same module (S09). Guided practice is where most attempts happen, and
            # it was told only a number — so the surface the learner spends most of their time
            # on made the least of the evidence the grader produced.
            "diagnosis_note": skills.SELF_REPORT_NOTE
            if reported
            else skills.feedback_note(
                photo_grading.criteria_in(result.detail), recorded=result.recorded
            )
            if doing
            else feedback.teaching_note(
                result,
                {kc.id: kc.name for kc in kcs},
                opening="The learner has just attempted that practice question.",
                closing="",
                prior_kinds=prior_kinds,
            ).strip(),
            # A photo that could not be marked was not an attempt (W8), so it uses up no round.
            "rounds": state["rounds"] + int(result.recorded),
        }

    async def respond(state: WorkflowState) -> dict[str, Any]:
        outcome = "correct" if state["correct"] else "incorrect"
        # The graded note now carries the per-component split and the repair the failure kind
        # calls for, built by the same module plain chat uses. The bare-score line remains the
        # fallback for a round that graded nothing (a deleted item) and for checkpoints
        # written before this field existed.
        note = state.get("diagnosis_note") or (
            f"The learner's last attempt scored {state['score']:.2f} ({outcome})."
        )
        continuing = not _over(state)
        instruction = (
            "Give brief, encouraging feedback on the attempt above, referencing what they got "
            "right or wrong."
        )
        if continuing:
            instruction += (
                " Then remind them of the same practice problem and offer a hint — do not pose "
                "a different question, since their next answer is graded against this same one."
            )
        else:
            instruction += " Then wrap up warmly."
        if state.get("check_result", {}).get("recorded") is False:
            # Not an attempt to give feedback on: the note above says what to ask for (W8).
            instruction = "Keep it to two or three sentences."
        system = f"{state['system']}\n\n{note} {instruction}"
        return await _stream(state["messages"], system, state["max_tokens"])

    def route_after_grade(state: WorkflowState) -> str:
        # Nothing was graded this round, so there is no attempt for `respond` to give feedback
        # on: go straight back to the card and ask for the rating again.
        if state.get("awaiting_rating"):
            return "await_response"
        return "respond"

    def route_after_respond(state: WorkflowState) -> str:
        if _over(state):
            return "end"
        return "await_response"

    graph = StateGraph(WorkflowState)  # ty: ignore[invalid-argument-type]
    graph.add_node("present", present)
    graph.add_node("await_response", await_response)
    graph.add_node("grade", grade)
    graph.add_node("respond", respond)
    graph.add_edge(START, "present")
    graph.add_edge("present", "await_response")
    graph.add_edge("await_response", "grade")
    graph.add_conditional_edges(
        "grade", route_after_grade, {"respond": "respond", "await_response": "await_response"}
    )
    graph.add_conditional_edges(
        "respond", route_after_respond, {"end": END, "await_response": "await_response"}
    )
    return graph.compile(checkpointer=checkpointing.checkpointer())
