"""Finding where to start, end to end: the run, the plan it sets, and what it never claims (W7)."""

import itertools
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_llm_client
from app.learning import mastery
from app.learning.starting_point import MAX_QUESTIONS, MISSES_TO_SETTLE
from app.llm.providers.shaped import ShapedProvider
from app.llm.registry import LLMClient, ModelSpec
from app.llm.types import ModelRole
from app.main import app
from app.models.assessment import Item, ItemKC, ItemType
from app.models.chat import Conversation, ConversationPhase, Message
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.services import lesson_plan as lesson_plan_svc
from app.services import starting_point as svc
from app.services.placement import _ESTIMATE_BY_LEVEL

API = "/api/v1"
RIGHT = "It is the factor by which its eigenvector is scaled."  # graded on length
WRONG = "no"


def _llm() -> LLMClient:
    return LLMClient({"fake": ShapedProvider()}, {r: ModelSpec("fake", "f") for r in ModelRole})


async def _setup(
    session: AsyncSession, n: int = 8, *, learner: Learner | None = None
) -> tuple[Conversation, list[KC]]:
    """A chain of ``n`` components with a plan for all of it, and a session to start in."""
    if learner is None:
        learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
        session.add(learner)
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="Algebra")
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = [KC(topic_id=topic.id, slug=f"k{i:02}", name=f"Step {i}") for i in range(n)]
    session.add_all(kcs)
    await session.flush()
    session.add_all(KCEdge(kc_id=b.id, prereq_kc_id=a.id) for a, b in itertools.pairwise(kcs))
    conv = Conversation(learner_id=learner.id, subject_id=subject.id, kind="session")
    session.add(conv)
    await session.flush()
    await lesson_plan_svc.generate_lesson_plan(
        session, _llm(), learner_id=learner.id, subject_id=subject.id, goal=None
    )
    return conv, kcs


async def _go(session: AsyncSession, conv: Conversation, action: svc.Action, **kw) -> svc.Asked:
    return await svc.take_turn(
        session, _llm(), learner_id=conv.learner_id, conversation=conv, action=action, **kw
    )


async def _probe(session: AsyncSession, conv: Conversation, knows: set[uuid.UUID]) -> int:
    """Answer as someone who can do exactly ``knows``; returns how many questions it took."""
    asked, count = await _go(session, conv, "open"), 0
    while asked.item is not None:
        count += 1
        kc_id = asked.item.kc_links[0].kc_id
        asked = await _go(session, conv, "answer", text=RIGHT if kc_id in knows else WRONG)
    return count


async def _steps(session: AsyncSession, conv: Conversation) -> dict[uuid.UUID, dict]:
    assert conv.subject_id is not None
    plan = await lesson_plan_svc.get_lesson_plan(session, conv.learner_id, conv.subject_id)
    assert plan is not None
    return {uuid.UUID(s["kc_id"]): s for s in plan.steps if s["step_type"] == "new"}


async def _active(session: AsyncSession, conv: Conversation) -> uuid.UUID:
    return next(k for k, s in (await _steps(session, conv)).items() if s["status"] == "active")


async def _states(session: AsyncSession, conv: Conversation) -> list[LearnerKCState]:
    return list(
        await session.scalars(
            select(LearnerKCState)
            .where(LearnerKCState.learner_id == conv.learner_id)
            .execution_options(populate_existing=True)
        )
    )


async def test_a_learner_who_knows_nothing_starts_at_the_beginning(
    db_session: AsyncSession,
) -> None:
    conv, kcs = await _setup(db_session)
    assert await _probe(db_session, conv, set()) <= MISSES_TO_SETTLE
    assert await _active(db_session, conv) == kcs[0].id
    assert not any(s.get("passed_over") for s in (await _steps(db_session, conv)).values())


async def test_a_learner_who_knows_everything_starts_at_the_goal_with_a_test_out(
    db_session: AsyncSession,
) -> None:
    conv, kcs = await _setup(db_session)
    assert await _probe(db_session, conv, {k.id for k in kcs}) <= MAX_QUESTIONS
    steps = await _steps(db_session, conv)
    assert await _active(db_session, conv) == kcs[-1].id
    assert steps[kcs[-1].id]["offer_test_out"] is True
    assert {s["passed_over"] for k, s in steps.items() if k != kcs[-1].id} == {"placed"}


async def test_the_first_lesson_target_comes_from_the_probe(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    await _probe(db_session, conv, {k.id for k in kcs[:4]})
    assert await _active(db_session, conv) == kcs[4].id
    assert (await _steps(db_session, conv))[kcs[4].id]["offer_test_out"] is False
    # Settled with the lesson still to open, so a reload opens it.
    assert (conv.phase, conv.active_item_id) == (ConversationPhase.FINDING_START, None)


async def test_a_probe_result_never_sets_achieved_at(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    await _probe(db_session, conv, {k.id for k in kcs})
    states = await _states(db_session, conv)
    assert any(s.last_seen_at is not None for s in states)  # it is measured evidence
    assert all(s.achieved_at is None for s in states)
    ids = [k.id for k in kcs]
    assert not await lesson_plan_svc.mastered_kc_ids(db_session, conv.learner_id, ids)
    # A placed component is skipped, which is not the "done" a mastered one gets.
    assert "done" not in {s["status"] for s in (await _steps(db_session, conv)).values()}


async def test_not_knowing_steers_without_becoming_evidence(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    first = await _go(db_session, conv, "open")
    second = await _go(db_session, conv, "unknown")
    assert first.item is not None and second.item is not None
    order = [k.id for k in kcs]
    assert order.index(second.item.kc_links[0].kc_id) < order.index(first.item.kc_links[0].kc_id)
    assert await _states(db_session, conv) == []
    observed = await db_session.scalars(
        select(LearningEvent.event_type).where(LearningEvent.learner_id == conv.learner_id)
    )
    assert "observation" not in set(observed)


async def test_a_missed_probe_question_does_not_count_toward_a_detour(
    db_session: AsyncSession,
) -> None:
    conv, _kcs = await _setup(db_session)
    asked = await _go(db_session, conv, "open")
    assert asked.item is not None
    await _go(db_session, conv, "answer", text=WRONG)
    struggle = await mastery.recent_struggle(
        db_session, conv.learner_id, asked.item.kc_links[0].kc_id, threshold=0.5
    )
    assert struggle.consecutive_failures == 0


async def test_a_retried_answer_is_not_taken_for_the_next_question(
    db_session: AsyncSession,
) -> None:
    conv, _ = await _setup(db_session)
    await _go(db_session, conv, "open")
    attempt = uuid.uuid4()
    after = await _go(db_session, conv, "answer", text=RIGHT, attempt_id=attempt)
    again = await _go(db_session, conv, "answer", text=RIGHT, attempt_id=attempt)
    assert after.item is not None and again.item is not None
    assert (again.item.id, again.number) == (after.item.id, after.number)


async def test_a_second_session_picks_up_the_question_that_was_left(
    db_session: AsyncSession,
) -> None:
    conv, _ = await _setup(db_session)
    first = await _go(db_session, conv, "open")
    other = Conversation(learner_id=conv.learner_id, subject_id=conv.subject_id, kind="session")
    db_session.add(other)
    await db_session.flush()
    resumed = await _go(db_session, other, "open")
    assert first.item is not None and resumed.item is not None
    assert resumed.item.id == first.item.id
    assert other.active_item_id == first.item.id


async def test_starting_from_the_beginning_ends_the_probe(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    await _go(db_session, conv, "open")
    assert (await _go(db_session, conv, "beginning")).item is None
    assert await _active(db_session, conv) == kcs[0].id
    assert (await _go(db_session, conv, "open")).item is None  # and it does not come back


async def test_a_placement_can_be_undone_from_the_plan(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    await _probe(db_session, conv, {k.id for k in kcs})
    assert conv.subject_id is not None
    await svc.start_from_beginning(
        db_session, learner_id=conv.learner_id, subject_id=conv.subject_id
    )
    assert await _active(db_session, conv) == kcs[0].id
    assert not any(s.get("passed_over") for s in (await _steps(db_session, conv)).values())


async def test_a_placement_survives_regenerating_the_plan(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    await _probe(db_session, conv, {k.id for k in kcs[:4]})
    assert conv.subject_id is not None
    await lesson_plan_svc.generate_lesson_plan(
        db_session, _llm(), learner_id=conv.learner_id, subject_id=conv.subject_id, goal=None
    )
    assert await _active(db_session, conv) == kcs[4].id


async def test_being_placed_past_the_plans_window_still_leaves_something_to_do(
    db_session: AsyncSession,
) -> None:
    """Every step of the first window can be passed over; the plan reaches further on its own."""
    conv, kcs = await _setup(db_session, n=30)
    await _probe(db_session, conv, {k.id for k in kcs})
    active = await _active(db_session, conv)
    assert [k.id for k in kcs].index(active) >= 20


async def test_a_subject_already_being_learned_is_not_probed(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session)
    db_session.add(
        LearnerKCState(learner_id=conv.learner_id, kc_id=kcs[0].id, last_seen_at=datetime.now(UTC))
    )
    await db_session.flush()
    assert (await _go(db_session, conv, "open")).item is None


async def test_what_they_said_they_know_moves_the_first_question_up(
    db_session: AsyncSession,
) -> None:
    plain, plain_kcs = await _setup(db_session)
    told, told_kcs = await _setup(db_session)
    await mastery.seed_prior(
        db_session, told.learner_id, told_kcs[3].id, _ESTIMATE_BY_LEVEL["strong"]
    )

    async def first(conv: Conversation, kcs: list[KC]) -> int:
        asked = await _go(db_session, conv, "open")
        assert asked.item is not None
        return [k.id for k in kcs].index(asked.item.kc_links[0].kc_id)

    assert await first(told, told_kcs) > await first(plain, plain_kcs)


# --- too easy ---------------------------------------------------------------------


async def _pass(
    session: AsyncSession, conv: Conversation, kc: KC, *, at: datetime, taught: bool = False
) -> None:
    item = Item(item_type=ItemType.SHORT, stem="q", owner_learner_id=conv.learner_id)
    session.add(item)
    await session.flush()
    session.add(ItemKC(item_id=item.id, kc_id=kc.id))
    await mastery.record_observation(
        session,
        mastery.Observation(
            learner_id=conv.learner_id,
            kc_weights={kc.id: 1.0},
            score=0.9,
            item_id=item.id,
            taught_first=taught,
        ),
        now=at,
    )
    await session.flush()


async def test_three_unaided_passes_move_the_plan_on_and_offer_a_test_out(
    db_session: AsyncSession,
) -> None:
    conv, kcs = await _setup(db_session, n=3)
    assert conv.subject_id is not None
    start = datetime.now(UTC) - timedelta(hours=1)

    async def revise() -> dict:
        assert conv.subject_id is not None
        await lesson_plan_svc.revise_plan(
            db_session, learner_id=conv.learner_id, subject_id=conv.subject_id
        )
        return (await _steps(db_session, conv))[kcs[0].id]

    # Answers straight after a worked example show the teaching landed, not that it was easy.
    for i in range(3):
        await _pass(db_session, conv, kcs[0], at=start + timedelta(minutes=i), taught=True)
    assert (await revise())["status"] == "active"
    for i in range(3):
        await _pass(db_session, conv, kcs[0], at=start + timedelta(minutes=10 + i))
    step = await revise()
    assert (step["status"], step["passed_over"]) == ("skipped", "easy")
    assert step["offer_test_out"] is True
    assert await _active(db_session, conv) == kcs[1].id


async def _fail(session: AsyncSession, conv: Conversation, kc: KC, *, at: datetime) -> None:
    await mastery.record_observation(
        session,
        mastery.Observation(learner_id=conv.learner_id, kc_weights={kc.id: 1.0}, score=0.1),
        now=at,
    )


async def test_a_later_miss_brings_an_easy_component_back(db_session: AsyncSession) -> None:
    conv, kcs = await _setup(db_session, n=3)
    assert conv.subject_id is not None
    start = datetime.now(UTC) - timedelta(hours=1)
    for i in range(3):
        await _pass(db_session, conv, kcs[0], at=start + timedelta(minutes=i))
    easy = {kcs[0].id}
    ids = [k.id for k in kcs]
    run: dict = {"threshold": 0.5, "passes": 3}
    assert await mastery.on_a_run(db_session, conv.learner_id, ids, **run) == easy

    async def step() -> dict:
        assert conv.subject_id is not None
        await lesson_plan_svc.revise_plan(
            db_session, learner_id=conv.learner_id, subject_id=conv.subject_id
        )
        return (await _steps(db_session, conv))[kcs[0].id]

    assert (await step())["passed_over"] == "easy"
    await _fail(db_session, conv, kcs[0], at=start + timedelta(minutes=5))
    assert await mastery.on_a_run(db_session, conv.learner_id, ids, **run) == set()
    back = await step()
    assert (back["status"], back["passed_over"], back["offer_test_out"]) == ("pending", None, False)


# --- HTTP -------------------------------------------------------------------------


@pytest.fixture
def shaped_llm() -> Iterator[None]:
    app.dependency_overrides[get_llm_client] = _llm
    yield
    app.dependency_overrides.pop(get_llm_client, None)


async def test_the_endpoint_asks_in_the_transcript_until_the_start_is_settled(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, shaped_llm: None
) -> None:
    conv, kcs = await _setup(db_session, learner=api_learner)
    url = f"{API}/conversations/{conv.id}/starting-point"
    body = (await api_client.post(url, json={"action": "open"})).json()
    assert (body["number"], body["max_questions"]) == (1, MAX_QUESTIONS)
    assert "answer_key" not in body["item"]
    asked = 0
    while body["item"] is not None:
        asked += 1
        r = await api_client.post(url, json={"action": "answer", "text": RIGHT})
        assert r.status_code == 200, r.text
        body = r.json()
    said = list(
        await db_session.scalars(select(Message.role).where(Message.conversation_id == conv.id))
    )
    assert (said.count("user"), said.count("assistant")) == (asked, asked + 1)

    plan = (await api_client.get(f"{API}/subjects/{conv.subject_id}/lesson-plan")).json()
    assert {s["passed_over"] for s in plan["steps"]} == {"placed", None}
    undone = await api_client.post(f"{API}/subjects/{conv.subject_id}/lesson-plan/from-beginning")
    active = next(s for s in undone.json()["steps"] if s["status"] == "active")
    assert active["kc_id"] == str(kcs[0].id)

    assert (await api_client.post(url, json={"action": "answer"})).status_code == 422


async def test_another_learners_session_is_not_found(
    api_client: AsyncClient, db_session: AsyncSession, shaped_llm: None
) -> None:
    conv, _ = await _setup(db_session)
    r = await api_client.post(
        f"{API}/conversations/{conv.id}/starting-point", json={"action": "open"}
    )
    assert r.status_code == 404
