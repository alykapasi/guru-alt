"""Where to start a learner in a new subject (W7).

A short probe walks the prerequisite graph: a pass presumes a component and everything beneath
it known, a miss presumes it and everything built on it unknown, and each question is the one
that best splits what is still undecided. It decides where to *teach*, never what is mastered:
its answers are ordinary measured evidence, and what it passes over is recorded as placed.

The search is pure. The run is remembered as learning events, which no evidence reader counts.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.learning import LearningEvent

MAX_QUESTIONS = 5
MISSES_TO_SETTLE = 3
"""Misses with no pass before the probe stops. Three splits leave little of a chain undecided,
and a beginner should not have to fail five questions to be taught from the start."""


@dataclass(frozen=True)
class Answer:
    kc_id: uuid.UUID
    passed: bool
    """``False`` for a miss and for "I don't know this yet": both move the search down."""


@dataclass(frozen=True)
class Frontier:
    """What the answers so far suggest about the components that may be passed over."""

    known: frozenset[uuid.UUID]
    unknown: frozenset[uuid.UUID]
    undecided: tuple[uuid.UUID, ...]
    """In plan order."""


def _reach(start: uuid.UUID, step: Mapping[uuid.UUID, set[uuid.UUID]]) -> set[uuid.UUID]:
    seen: set[uuid.UUID] = set()
    queue = [start]
    while queue:
        kc_id = queue.pop()
        if kc_id not in seen:
            seen.add(kc_id)
            queue.extend(step.get(kc_id, ()))
    return seen


class Graph:
    """The goal's components in prerequisite order, with what each rests on and leads to."""

    def __init__(
        self, order: Sequence[uuid.UUID], edges: Iterable[tuple[uuid.UUID, uuid.UUID]]
    ) -> None:
        self.order = tuple(order)
        nodes = set(order)
        prereqs: dict[uuid.UUID, set[uuid.UUID]] = {}
        dependents: dict[uuid.UUID, set[uuid.UUID]] = {}
        for prereq, kc_id in edges:
            if prereq in nodes and kc_id in nodes:
                prereqs.setdefault(kc_id, set()).add(prereq)
                dependents.setdefault(prereq, set()).add(kc_id)
        self.beneath = {k: _reach(k, prereqs) for k in order}
        """Each component with all its prerequisites."""
        self.above = {k: _reach(k, dependents) for k in order}
        """Each component with everything that builds on it."""
        # Nothing here builds on the goal's end components: they are what the learner came for,
        # so the probe never asks about them and never passes over them.
        self.goals = frozenset(k for k in order if not dependents.get(k))


def frontier(
    graph: Graph, answers: Sequence[Answer], *, ready: Iterable[uuid.UUID] = ()
) -> Frontier:
    known: set[uuid.UUID] = set()
    unknown: set[uuid.UUID] = set()
    for kc_id in ready:
        known |= graph.beneath.get(kc_id, set())
    for answer in answers:
        if answer.passed:
            known |= graph.beneath.get(answer.kc_id, set())
        else:
            unknown |= graph.above.get(answer.kc_id, set())
    known -= unknown | graph.goals
    return Frontier(
        known=frozenset(known),
        unknown=frozenset(unknown),
        undecided=tuple(
            k for k in graph.order if k not in known and k not in unknown and k not in graph.goals
        ),
    )


def next_question(
    graph: Graph,
    answers: Sequence[Answer],
    *,
    ready: Iterable[uuid.UUID] = (),
    likely: Iterable[uuid.UUID] = (),
    skills: Iterable[uuid.UUID] = (),
) -> uuid.UUID | None:
    """The component to ask about next, or ``None`` once the starting point is settled.

    The one whose pass and miss each decide the most, which on a chain is its middle.
    ``likely`` is what the learner said they already know: the search starts between there and
    the goal, and comes back to it only if that turns out to be too high. ``skills`` are shown by
    doing them (W8), so there is nothing to ask about them.
    """
    if len(answers) >= MAX_QUESTIONS:
        return None
    if len(answers) >= MISSES_TO_SETTLE and not any(a.passed for a in answers):
        return None
    doing = set(skills)
    undecided = [k for k in frontier(graph, answers, ready=ready).undecided if k not in doing]
    said: set[uuid.UUID] = set()
    for kc_id in likely:
        said |= graph.beneath.get(kc_id, set())
    pool = [k for k in undecided if k not in said] or list(undecided)
    if not pool:
        return None
    among = set(pool)
    middle = (len(pool) - 1) / 2

    def split(at: int) -> tuple[int, int, float]:
        down, up = len(graph.beneath[pool[at]] & among), len(graph.above[pool[at]] & among)
        return (-min(down, up), -(down + up), abs(at - middle))

    return pool[min(range(len(pool)), key=split)]


# --- The run, as events ---------------------------------------------------------

QUESTION_EVENT = "starting_probe"
RESULT_EVENT = "starting_point"

Outcome = Literal["passed", "missed", "unknown"]


@dataclass(frozen=True)
class Question:
    subject_id: uuid.UUID
    kc_id: uuid.UUID
    item_id: uuid.UUID
    number: int
    outcome: Outcome | None = None
    """``None`` while it is unanswered."""
    attempt_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Result:
    placed: frozenset[uuid.UUID]
    """Passed over as probably known. Not a claim of mastery."""
    test_out: frozenset[uuid.UUID]
    """Where every answer passed, so the learner is offered a test-out at the start itself."""


async def _events(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID, event_type: str
) -> list[LearningEvent]:
    return list(
        await session.scalars(
            select(LearningEvent).where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.event_type == event_type,
                LearningEvent.payload["subject_id"].astext == str(subject_id),
            )
        )
    )


async def questions(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> list[Question]:
    """The run so far, in order; an answered question is its later, answered record."""
    latest: dict[int, Question] = {}
    for event in await _events(session, learner_id, subject_id, QUESTION_EVENT):
        raw: dict[str, Any] = event.payload
        if event.kc_id is None:
            continue
        question = Question(
            subject_id=subject_id,
            kc_id=event.kc_id,
            item_id=uuid.UUID(raw["item_id"]),
            number=int(raw["number"]),
            outcome=raw["outcome"],
            attempt_id=uuid.UUID(raw["attempt_id"]) if raw.get("attempt_id") else None,
        )
        held = latest.get(question.number)
        if held is None or held.outcome is None:
            latest[question.number] = question
    return [latest[n] for n in sorted(latest)]


def record_question(session: AsyncSession, learner_id: uuid.UUID, question: Question) -> None:
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=question.kc_id,
            event_type=QUESTION_EVENT,
            payload={
                "subject_id": str(question.subject_id),
                "item_id": str(question.item_id),
                "number": question.number,
                "outcome": question.outcome,
                "attempt_id": str(question.attempt_id) if question.attempt_id else None,
            },
        )
    )


async def result(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> Result | None:
    """Where the learner was placed, or ``None`` if that was never settled."""
    events = await _events(session, learner_id, subject_id, RESULT_EVENT)
    if not events:
        return None
    # `version` and not `created_at`: the clock is the transaction's, and ties.
    raw = max(events, key=lambda e: int(e.payload["version"])).payload
    return Result(
        placed=frozenset(uuid.UUID(k) for k in raw["placed"]),
        test_out=frozenset(uuid.UUID(k) for k in raw["test_out"]),
    )


async def record_result(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID, settled: Result
) -> None:
    """Replaces any earlier result: a learner may choose to start from the beginning after all."""
    earlier = await _events(session, learner_id, subject_id, RESULT_EVENT)
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=None,
            event_type=RESULT_EVENT,
            payload={
                "subject_id": str(subject_id),
                "version": len(earlier) + 1,
                "placed": sorted(str(k) for k in settled.placed),
                "test_out": sorted(str(k) for k in settled.test_out),
            },
        )
    )
