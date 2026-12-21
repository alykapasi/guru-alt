"""Onboarding endpoints: goal-refinement gate and curriculum generation."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import CurrentLearner, LLMClientDep, SessionDep
from app.core.config import get_settings
from app.learning.curriculum_map import Branch
from app.learning.mastery_policy import Stakes
from app.models.publication import CurriculumProposal
from app.services import onboarding, onboarding_sessions, turn_control
from app.services.turn_common import error_frame
from app.services.turn_control import Interrupted

router = APIRouter(tags=["onboarding"])


def _sse(obj: dict[str, Any]) -> str:
    """Format a dict as an SSE data frame."""
    return f"data: {json.dumps(obj)}\n\n"


class GoalTurnRequest(BaseModel):
    session_id: str
    content: str
    satisfied: bool = False
    mode: Literal["start", "resume"] = "start"


class GoalSessionResponse(BaseModel):
    """A server-issued onboarding session, owned by the learner who asked for it."""

    session_id: str


class CurriculumRequest(BaseModel):
    goal: str
    source_ids: list[uuid.UUID] | None = None
    # What to do differently, in the learner's words (W6), and the proposal it is about.
    change: str | None = Field(default=None, max_length=500)
    proposal_id: uuid.UUID | None = None


class CurriculumResponse(BaseModel):
    subject_name: str
    subject_description: str
    topics: list[dict]  # Topic dicts with 'name', 'description', 'kcs'
    # The server's record of this generation (S25b D4). `/subjects/commit` requires it and
    # reads grounding from the row it names, so whether the curriculum was built from the
    # learner's own uploads is never something the request body gets to assert.
    proposal_id: uuid.UUID
    # What Guru took the goal to be for (W5), to confirm with the learner. Shown only: the
    # commit reads it from the proposal row, and `PUT /subjects/{id}/stakes` changes it.
    stakes: Stakes | None = None
    # A topic with no components is a branch not mapped yet (W6). What the map leaves out, or
    # null for a goal small enough to map whole.
    left_out: str | None = None


@router.post("/onboarding/goal-sessions", response_model=GoalSessionResponse)
async def start_goal_session(session: SessionDep, learner: CurrentLearner) -> GoalSessionResponse:
    """Mint the session id a goal-refinement negotiation runs under.

    The client used to invent this id, and the server keyed the negotiation's state on it with
    no learner attached — so knowing someone's id was enough to resume their onboarding.
    """
    record = await onboarding_sessions.issue(session, learner.id)
    return GoalSessionResponse(session_id=record.session_id)


@router.post("/onboarding/goal-turns")
async def goal_refinement_turn(
    request: GoalTurnRequest,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
) -> StreamingResponse:
    """Start or resume goal refinement, stream TurnEvent responses as SSE.

    Streams: token, awaiting_reply, committed, or error events.
    """

    try:
        await onboarding_sessions.require(session, request.session_id, learner.id)
    except onboarding_sessions.NotYourSession as exc:
        # The same answer whether it belongs to someone else or never existed, so this cannot
        # be used to find out which ids are real.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="onboarding session not found"
        ) from exc

    async def event_stream() -> AsyncIterator[str]:
        # The deadline only; onboarding has no Stop (S47).
        control = turn_control.TurnControl(
            uuid.uuid4(), deadline_s=get_settings().turn_deadline_seconds
        )
        try:
            async with control:
                async for event in control.run(
                    onboarding.run_goal_refinement_turn(
                        llm=llm,
                        session_id=request.session_id,
                        user_content=request.content,
                        satisfied=request.satisfied,
                        resume=request.mode == "resume",
                        learner_id=learner.id,
                    )
                ):
                    if isinstance(event, Interrupted):
                        yield _sse(
                            {
                                "type": "error",
                                "detail": turn_control.DEADLINE_DETAIL,
                                "code": "deadline",
                            }
                        )
                        break
                    if event.type == "token":
                        yield _sse({"type": "token", "text": event.text})
                    elif event.type == "awaiting_reply":
                        yield _sse(
                            {"type": "awaiting_reply", "text": event.text, "detail": event.detail}
                        )
                    elif event.type == "committed":
                        yield _sse(
                            {"type": "committed", "goal": event.text, "detail": event.detail}
                        )
                    elif event.type == "error":
                        if event.detail == onboarding.EXPIRED_DETAIL:
                            # Nothing left to resume, so nothing left to own (S17).
                            await onboarding_sessions.forget(session, request.session_id)
                        yield _sse(error_frame(event))
        except Exception as exc:
            yield _sse({"type": "error", "detail": str(exc)})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post("/onboarding/curriculum", response_model=CurriculumResponse)
async def generate_curriculum_endpoint(
    request: CurriculumRequest,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
) -> CurriculumResponse:
    """Generate a curriculum proposal from goal and optional source excerpts.

    Returns: CurriculumResponse or 400 on LLM failure.
    """
    earlier = None
    if request.change and request.proposal_id is not None:
        earlier = await session.get(CurriculumProposal, request.proposal_id)
        if earlier is None or earlier.learner_id != learner.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such proposal")
    made = await onboarding.generate_curriculum_for_onboarding(
        session=session,
        llm=llm,
        goal=request.goal,
        source_ids=request.source_ids,
        learner_id=learner.id,
        change=request.change,
        previous=[
            Branch(b["name"], b["scope"]) for b in (earlier.outline if earlier else None) or []
        ],
    )
    if made is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Curriculum generation failed. Please try again.",
        )

    proposal = made.curriculum
    # Convert CurriculumProposal to response format
    topics = []
    for topic in proposal.topics:
        topic_dict = {
            "name": topic.name,
            "description": topic.description,
            # `key` and `requires` travel with the proposal through the learner's review and
            # back on commit: they are what turns the breakdown into an ordered graph rather
            # than a flat list, and dropping them here is what used to leave every generated
            # subject with no prerequisite edges at all (S22).
            "kcs": [
                {
                    "name": kc.name,
                    "description": kc.description,
                    "key": kc.key,
                    "requires": list(kc.requires),
                    "evidence": kc.evidence,
                    "criteria": list(kc.criteria),
                }
                for kc in topic.kcs
            ],
        }
        topics.append(topic_dict)

    # Written before the response goes out, so the only proposal id a client can present at
    # commit is one this server issued and whose grounding it recorded itself.
    record = CurriculumProposal(
        learner_id=learner.id,
        grounded_in_sources=made.grounded,
        stakes=proposal.stakes,
        goal=made.goal,
        left_out=made.outline.left_out or None if made.outline else None,
        outline=[{"name": b.name, "scope": b.scope} for b in made.outline.branches]
        if made.outline
        else None,
    )
    session.add(record)
    await session.commit()

    return CurriculumResponse(
        subject_name=proposal.subject_name,
        subject_description=proposal.subject_description,
        topics=topics,
        proposal_id=record.id,
        stakes=proposal.stakes,
        left_out=record.left_out,
    )
