"""The interactive onboarding gate: orchestration for goal refinement + curriculum generation.

Mirrors ``app/services/refinement.py``'s shape but discards transcript after commit —
no Conversation created, in-memory checkpointer holds state for the negotiation's lifetime.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.refinement import (
    REFINEMENT_GRAPH_VERSION,
    RefinementState,
    build_refinement_graph,
    refinement_config,
)
from app.learning import prerequisites
from app.learning.curriculum import (
    CurriculumProposal,
    KCProposal,
    TopicProposal,
    generate_curriculum,
)
from app.learning.curriculum_map import Branch, Outline, expand_branch, outline_goal
from app.llm.attribution import metered
from app.llm.meter import CallRefused
from app.llm.registry import LLMClient
from app.llm.types import ChatMessage, ChatRole, Usage
from app.rag import retrieval
from app.rag.scope import SourceScope
from app.services import checkpoints, onboarding_sessions
from app.services.turn_common import TurnEvent, refusal_ends_turn

log = structlog.get_logger(__name__)

EXPIRED_DETAIL = "this goal session has expired; start a new one"

ONBOARDING_SYSTEM_PROMPT = (
    "You are Guru, helping a learner turn a rough idea into a clear, scoped learning goal "
    "before a lesson begins. Read what they've said, including any feedback so far, then "
    "propose a single refined, specific version of their goal in a sentence or two, and ask "
    "whether it's right or what they'd change. Keep it short and conversational."
)


@metered("onboarding", learner="learner_id")
@refusal_ends_turn
async def run_goal_refinement_turn(
    llm: LLMClient,
    session_id: str,
    user_content: str,
    satisfied: bool,
    resume: bool,
    learner_id: uuid.UUID,
) -> AsyncIterator[TurnEvent]:
    """Start or resume the goal-refinement gate, stream the proposal, then return agreed goal.

    Args:
        llm: LLM client
        session_id: A server-issued id, owned by ``learner_id`` (see
            ``app.services.onboarding_sessions``). It is namespaced by learner before it
            reaches the checkpointer, so it cannot address anyone else's negotiation.
        user_content: User's initial goal or feedback on a proposal
        satisfied: True if user has accepted the proposal
        resume: True to resume from existing state; False to start fresh
        learner_id: Whose negotiation this is. Keys the checkpoint thread, and is who the
            gate's model calls are billed to — it is a real, repeated call, up to
            `max_rounds` of them, and discarding the transcript was never a reason to
            discard the cost.

    Yields:
        TurnEvent (token, awaiting_reply, committed, error)
    """
    from langgraph.types import Command

    graph = build_refinement_graph(llm)
    config = refinement_config(onboarding_sessions.thread_key(session_id, learner_id))

    run_input: RefinementState | Command
    if resume:
        # A thread can still genuinely be gone — this learner may be presenting an id that
        # was never theirs, or one whose negotiation was already committed — and a restart is
        # no longer one of the ways (S17), but a deploy that changed the graph is (its state is
        # dropped rather than resumed). Either way the graph would fail deep inside with a bare
        # KeyError; say what happened instead.
        if (
            await checkpoints.paused_state(
                graph, config, graph_name="refinement", version=REFINEMENT_GRAPH_VERSION
            )
            is None
        ):
            yield TurnEvent(type="error", detail=EXPIRED_DETAIL)
            return
        run_input = Command(resume={"satisfied": satisfied, "feedback": user_content})
    else:
        run_input = {
            "messages": [ChatMessage(role=ChatRole.USER, content=user_content)],
            "system": ONBOARDING_SYSTEM_PROMPT,
            "max_tokens": 500,
            "max_rounds": 5,
            "proposal": "",
            "usage": Usage(),
            "rounds": 0,
            "satisfied": False,
            "auto_committed": False,
            "agreed_goal": "",
        }

    proposal = ""
    try:
        async for mode, payload in graph.astream(
            run_input, config, stream_mode=["custom", "values"]
        ):
            if mode == "custom":
                yield TurnEvent(type="token", text=payload["token"])  # ty: ignore[invalid-argument-type]
            elif mode == "values":
                proposal = payload["proposal"]  # ty: ignore[invalid-argument-type]
    except CallRefused:
        raise  # the turn ends with its reason: refusal_ends_turn
    except Exception as exc:
        log.error("onboarding.refinement_failed", error=str(exc), exc_info=True)
        yield TurnEvent(type="error", detail="generation failed")
        return

    snapshot = await graph.aget_state(config)

    if snapshot.next:
        # `propose` ran this call and paused awaiting the learner's reply — a new proposal to
        # yield.
        round_no = snapshot.values["rounds"] + 1
        yield TurnEvent(type="awaiting_reply", text=proposal, detail=f"round {round_no}")
        return

    agreed_goal = snapshot.values["agreed_goal"]
    auto_committed = snapshot.values["auto_committed"]
    yield TurnEvent(
        type="committed", text=agreed_goal, detail="auto" if auto_committed else "accepted"
    )


@dataclass(frozen=True)
class Proposed:
    """A curriculum, and what the server records about how it was made."""

    curriculum: CurriculumProposal
    grounded: bool
    """Source text actually reached the model. Reported rather than inferred by the caller,
    because this is the only place that knows (S25b D4). Asking for sources that retrieved
    nothing is not grounding, and flagging it would make an honest subject unpublishable."""
    goal: str
    outline: Outline | None = None
    """The coarse map, when the goal was too broad for one pass (W6)."""


@metered("curriculum", learner="learner_id")
async def generate_curriculum_for_onboarding(
    session: AsyncSession,
    llm: LLMClient,
    goal: str,
    source_ids: list[uuid.UUID] | None,
    learner_id: uuid.UUID,
    change: str | None = None,
    previous: Sequence[Branch] = (),
) -> Proposed | None:
    """A curriculum for ``goal`` in at most two model calls, or ``None`` when neither gave one.

    A broad goal becomes a map of branches with only the first one filled in (W6). A narrow one
    is designed in one pass, as is one built from the learner's own files, which bound it
    already. ``change`` is what the learner asked to be different, in their words, and
    ``previous`` the branches it applies to.
    """
    materials = None
    if source_ids:
        excerpts = []
        for source_id in source_ids:
            hits = await retrieval.retrieve(
                session,
                llm,
                goal,
                scope=SourceScope(learner_id=learner_id, source_ids=(source_id,)),
                limit=3,
            )
            excerpts.extend(hit.text for hit in hits)
        materials = excerpts[:10] or None

    outline = None
    if materials is None:
        outline = await outline_goal(llm, goal, previous=previous, change=change)
    if outline is not None and outline.broad:
        curriculum = await _mapped(llm, goal, outline)
        return Proposed(curriculum, False, goal, outline) if curriculum else None
    asked = f"{goal}\n\nThe learner also asked: {change}" if change else goal
    curriculum, _usage = await generate_curriculum(llm, asked, materials)
    return Proposed(curriculum, materials is not None, goal) if curriculum else None


async def _mapped(llm: LLMClient, goal: str, outline: Outline) -> CurriculumProposal | None:
    """The coarse map as a proposal: every branch a topic, the starting one with components."""
    start = outline.branches[outline.start]
    kcs = await expand_branch(
        llm, goal=goal, branches=outline.branches, branch=start, left_out=outline.left_out
    )
    if kcs is None:
        return None
    keys = [f"b{outline.start}k{i}" for i in range(len(kcs))]
    index, _ = prerequisites.index_by_name([(k, kc.name) for k, kc in zip(keys, kcs, strict=True)])
    edges = [
        (prereq, key)
        for key, kc in zip(keys, kcs, strict=True)
        for prereq in prerequisites.resolve(key, kc.requires, index)[0]
    ]
    kept, _dropped = prerequisites.acyclic(edges)
    filled = tuple(
        KCProposal(
            name=kc.name,
            description=kc.description,
            key=key,
            requires=tuple(prereq for prereq, dependent in kept if dependent == key),
            evidence=kc.evidence,
            criteria=kc.criteria,
        )
        for key, kc in zip(keys, kcs, strict=True)
    )
    return CurriculumProposal(
        subject_name=outline.subject_name,
        subject_description=outline.subject_description,
        topics=tuple(
            TopicProposal(b.name, b.scope, filled if i == outline.start else ())
            for i, b in enumerate(outline.branches)
        ),
        stakes=outline.stakes,
    )
