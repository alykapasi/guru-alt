"""Shared helpers for streamed conversation turns (plain tutoring + the refinement gate).

Split out from ``chat.py`` so ``refinement.py`` can reuse them without the two service
modules importing each other.
"""

import functools
import re
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning.diagnosis import FailureKind
from app.learning.grading import GradeResult
from app.learning.lesson_blocks import LessonBlock
from app.learning.mastery import Estimate, Stand
from app.learning.photo_grading import criteria_in
from app.llm.meter import CallRefused
from app.llm.types import ChatMessage, ChatRole, Usage
from app.models.assessment import EvidenceKind
from app.models.chat import Message
from app.models.knowledge import KC
from app.models.learning import LearnerKCState
from app.rag.retrieval import RetrievalHit
from app.schemas.assessment import ItemRead
from app.schemas.chat import CheckComponentRead, CheckResultRead
from app.services.reply_format import over_limit

log = structlog.get_logger(__name__)

_CITATION_MARKER = re.compile(r"\[(\d+)\]")


async def add_message(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    role: str,
    content: str,
    model: str | None = None,
    citations: list[dict] | None = None,
    check_result: CheckResultRead | None = None,
    grounding_count: int | None = None,
    interrupted: str | None = None,
    turn_id: uuid.UUID | None = None,
    blocks: Sequence[LessonBlock] | None = None,
) -> Message:
    if role == ChatRole.ASSISTANT.value and not blocks and over_limit(content):
        # Shown to the learner in parts; counted so the prompt can be judged by what it gets.
        log.info("reply.over_limit", words=len(content.split()), model=model)
    actor = session.info.get("admin_actor_id")
    action = session.info.get("admin_action_id")
    message = Message(
        conversation_id=conversation_id,
        role=role,
        content=content,
        model=model,
        admin_actor_id=uuid.UUID(str(actor)) if actor is not None else None,
        admin_action_id=uuid.UUID(str(action)) if action is not None else None,
        citations=citations or [],
        # Dumped here rather than by each caller, so the two flows cannot store the same
        # report in two shapes.
        check_result=check_result.model_dump(mode="json") if check_result is not None else None,
        grounding_count=grounding_count,
        interrupted=interrupted,
        turn_id=turn_id,
        # An empty reading is stored as NULL: "not laid out in blocks" has one spelling.
        blocks=[b.model_dump(mode="json") for b in blocks] if blocks else None,
    )
    session.add(message)
    await session.flush()
    return message


def extract_citations(reply: str, hits: Sequence[RetrievalHit]) -> list[dict]:
    """Map every ``[N]`` marker actually present in ``reply`` to the hit it names.

    Only returns markers the model wrote — never invents a citation for a hit it didn't cite —
    and silently ignores out-of-range numbers (a hallucinated ``[7]`` with only 3 hits given).
    Deduplicates by marker (a repeated ``[1]`` yields one citation entry, not two).
    """
    seen: dict[int, dict] = {}
    for match in _CITATION_MARKER.finditer(reply):
        marker = int(match.group(1))
        if marker in seen or not (1 <= marker <= len(hits)):
            continue
        hit = hits[marker - 1]
        seen[marker] = {
            "marker": marker,
            "chunk_id": str(hit.chunk_id),
            "source_id": str(hit.source_id),
        }
    return [seen[m] for m in sorted(seen)]


def to_chat_messages(history: Sequence[Message]) -> list[ChatMessage]:
    """Convert persisted turns into provider-agnostic chat messages."""
    return [
        ChatMessage(role=ChatRole(m.role), content=m.content)
        for m in history
        if m.role in (ChatRole.USER, ChatRole.ASSISTANT)
    ]


@dataclass(frozen=True)
class TurnEvent:
    """A streamed step of a conversation turn. The router maps these to SSE frames."""

    type: Literal["token", "error", "done", "awaiting_reply", "committed", "tool_call"]
    text: str = ""
    detail: str = ""
    message_id: str | None = None
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None  # None = the model has no known price
    # The session runner's practice item for the plan's active step, if any — set on "done"
    # for subject-scoped conversations only. See app.services.session_runner.next_item.
    item: ItemRead | None = None
    # Citations grounding this turn's reply, if any — set on "done" for subject-scoped
    # conversations only. See extract_citations above.
    citations: list[dict] = field(default_factory=list)
    # What happened to an answer the learner gave in conversation, when this turn graded one
    # (S15). Set on "done". The tutor's reply already reflects the grade; this is the part the
    # learner can check it against, because a reply is not a record.
    check_result: CheckResultRead | None = None
    # The lesson this turn presented, read as blocks (``app.learning.lesson_blocks``). Set on
    # the "awaiting_reply" that ends a practice round's opening turn; empty otherwise.
    blocks: list[LessonBlock] = field(default_factory=list)
    # Set on an "error" a refusal produced (S47, S49): what refused, and — for a busy
    # provider — how long to wait before trying again.
    code: str | None = None
    retry_after: float | None = None


def refusal_ends_turn[**P](
    turn: Callable[P, AsyncIterator[TurnEvent]],
) -> Callable[P, AsyncIterator[TurnEvent]]:
    """A paid call refused — by the spend guard (S47) or by a provider that is busy or down
    (S49) — ends the turn with the reason.

    Any model call in a turn can be refused — the intent check, grading, a retrieval embedding,
    the reply itself — and most happen before the turn's own ``try`` around generation, so the
    refusal is caught here, around the whole turn, and becomes the error event the learner
    reads instead of "generation failed".
    """

    @functools.wraps(turn)
    async def guarded(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[TurnEvent]:
        try:
            async for event in turn(*args, **kwargs):
                yield event
        except CallRefused as exc:
            yield TurnEvent(
                type="error", detail=exc.message, code=exc.code, retry_after=exc.retry_after
            )

    return guarded


def error_frame(ev: TurnEvent) -> dict[str, Any]:
    """The SSE frame for an ``error`` event; a refusal's code and wait ride along (S49)."""
    frame: dict[str, Any] = {"type": "error", "detail": ev.detail}
    if ev.code is not None:
        frame |= {"code": ev.code, "retry_after": ev.retry_after}
    return frame


def build_check_result(
    *,
    item_id: uuid.UUID,
    result: GradeResult,
    priors: Mapping[uuid.UUID, Estimate],
    states: Sequence[LearnerKCState],
    kcs: Sequence[KC],
    before: Mapping[uuid.UUID, Stand],
    after: Mapping[uuid.UUID, Stand],
    prior_kinds: Mapping[uuid.UUID, Mapping[FailureKind, int]] | None = None,
) -> CheckResultRead:
    """The grade, in the form the learner can read (S15).

    Shared by every flow that grades an answer, for the same reason the teaching instruction is
    (``app.learning.feedback``): one mistake must not be described two ways depending on which
    button the learner pressed.

    A component the grader could not score separately carries ``None`` rather than the item's
    aggregate — copying the aggregate down would present one verdict as several measurements,
    which is the exact error S10 exists to stop. ``none`` and ``incomplete`` carry no diagnosis,
    because "we could not tell" and "it was fine" are different things to say to somebody about
    their own work (S09), and the grader's confidence is not carried at all: a language model's
    self-reported confidence is not calibrated, and a number implies it is.
    """
    posterior = {state.kc_id: state for state in states}
    components: list[CheckComponentRead] = []
    for kc in kcs:
        prior = priors.get(kc.id)
        state = posterior.get(kc.id)
        diagnosis = result.diagnoses.get(kc.id)
        actionable = diagnosis is not None and diagnosis.actionable
        components.append(
            CheckComponentRead(
                kc_id=kc.id,
                kc_name=kc.name,
                score=result.component_scores.get(kc.id),
                prior_ability=prior.ability if prior is not None else 0.0,
                ability=state.ability if state is not None else 0.0,
                uncertainty=state.uncertainty if state is not None else 1.0,
                failure_kind=diagnosis.kind.value if actionable and diagnosis else None,
                failure_detail=(
                    diagnosis.evidence if actionable and diagnosis and diagnosis.evidence else None
                ),
                # Counted *before* this attempt was recorded, so it reads as "times before
                # this one" — the same number the teaching instruction branched on.
                recurrence=(
                    (prior_kinds or {}).get(kc.id, {}).get(diagnosis.kind, 0)
                    if actionable and diagnosis
                    else None
                ),
                status=after[kc.id].status if kc.id in after else None,
                status_reason=after[kc.id].reason if kc.id in after else None,
                prior_status=before[kc.id].status if kc.id in before else None,
                state=after[kc.id].reading.state if kc.id in after else None,
                basis=after[kc.id].reading.basis if kc.id in after else None,
                prior_state=before[kc.id].reading.state if kc.id in before else None,
                prior_basis=before[kc.id].reading.basis if kc.id in before else None,
                first_evidence=kc.id in before and not before[kc.id].measured,
            )
        )
    return CheckResultRead(
        item_id=item_id,
        score=result.score,
        correct=result.correct,
        components=components,
        criteria=criteria_in(result.detail),
        recorded=result.recorded,
        self_reported=result.evidence_kind is EvidenceKind.SELF_REPORTED,
    )
