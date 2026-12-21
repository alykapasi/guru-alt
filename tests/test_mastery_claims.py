"""Mastery claims end to end: stakes, what may never earn one, reasons, and testing out (W5)."""

import json
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_llm_client
from app.core.config import get_settings
from app.learning import mastery, testing_out
from app.learning.mastery import Observation
from app.learning.mastery_policy import Stakes, mastery_policy
from app.learning.rollup import KCStatus
from app.learning.tracer import Estimate
from app.learning.understanding import LAPSED_REASON, State
from app.llm.registry import fake_llm_client
from app.main import app
from app.models.assessment import EvidenceKind, Item, ItemKC, ItemType
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.models.publication import CurriculumProposal
from app.services import analytics as analytics_svc
from app.services import lesson_plan as plan_svc
from app.services import publication as publication_svc
from app.services import stakes as stakes_svc

API = "/api/v1"
NOW = datetime.now(UTC)


async def _component(
    session: AsyncSession,
    learner: Learner | None = None,
    *,
    level: Stakes | None = None,
    curated: bool = False,
) -> tuple[Learner, Subject, KC]:
    tag = uuid.uuid4().hex[:8]
    if learner is None:
        learner = Learner(handle=f"m-{tag}")
        session.add(learner)
        await session.flush()
    subject = Subject(
        slug=f"s-{tag}",
        name=f"S {tag}",
        stakes=level,
        owner_learner_id=None if curated else learner.id,
    )
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug=f"t-{tag}", name="T")
    session.add(topic)
    await session.flush()
    kc = KC(topic_id=topic.id, slug=f"k-{tag}", name="K")
    session.add(kc)
    await session.flush()
    return learner, subject, kc


async def _answer(
    session: AsyncSession,
    learner: Learner,
    kc: KC,
    *,
    days_ago: float,
    score: float = 1.0,
    hints: int = 0,
    item: uuid.UUID | None = None,
    kind: EvidenceKind = EvidenceKind.DEMONSTRATED,
) -> None:
    await mastery.record_observation(
        session,
        Observation(
            learner_id=learner.id,
            kc_weights={kc.id: 1.0},
            score=score,
            correct=score >= 0.5,
            hints_used=hints,
            item_id=item or uuid.uuid4(),
            evidence_kind=kind,
        ),
        now=NOW - timedelta(days=days_ago),
    )


async def _run(
    session: AsyncSession, learner: Learner, kc: KC, count: int, *, first: float, last: float
) -> None:
    """``count`` right answers on different questions: all but one ``first`` days ago, minutes
    apart, and the final one ``last`` days ago."""
    for i in range(count - 1):
        await _answer(session, learner, kc, days_ago=first - i * 0.001)
    await _answer(session, learner, kc, days_ago=last)


async def _state(session: AsyncSession, learner: Learner, kc: KC) -> LearnerKCState:
    state = await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner.id, LearnerKCState.kc_id == kc.id
        )
    )
    assert state is not None
    return state


async def _read(session: AsyncSession, learner: Learner, subject: Subject):
    read = await analytics_svc.subject_mastery(session, learner.id, subject.id)
    return next(k for k in read.topics[0].kcs if k.kc_name == "K")


# --- one bar per level ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "answers", "first", "achieved"),
    [
        # Ten right answers clear 0.25 and not 0.5; twelve clear 0.5 and not 1.0.
        (Stakes.CURIOSITY, 10, 1.5, True),
        (Stakes.EXAM, 10, 1.5, False),
        (Stakes.EXAM, 13, 1.5, True),
        (None, 13, 1.5, True),
        (Stakes.SAFETY, 13, 8.0, False),
        (Stakes.SAFETY, 24, 8.0, True),
        (Stakes.SAFETY, 24, 3.0, False),  # at the bar, but not over a week
    ],
)
async def test_the_level_decides_when_mastery_is_achieved(
    db_session: AsyncSession, level: Stakes | None, answers: int, first: float, achieved: bool
) -> None:
    learner, subject, kc = await _component(db_session, level=level)
    await _run(db_session, learner, kc, answers, first=first, last=0.0)
    assert ((await _state(db_session, learner, kc)).achieved_at is not None) is achieved
    read = await _read(db_session, learner, subject)
    assert read.mastered is achieved
    assert (read.status_reason is None) is achieved
    assert read.stakes == (level or Stakes.EXAM)


async def test_safety_needs_different_questions(db_session: AsyncSession) -> None:
    learner, _subject, kc = await _component(db_session, level=Stakes.SAFETY)
    same = uuid.uuid4()
    for i in range(23):
        await _answer(db_session, learner, kc, days_ago=8.0 - i * 0.001, item=same)
    await _answer(db_session, learner, kc, days_ago=0.0, item=uuid.uuid4())
    state = await _state(db_session, learner, kc)
    bar = mastery_policy(Stakes.SAFETY).bar
    assert Estimate(ability=state.ability, uncertainty=state.uncertainty).conservative >= bar
    assert state.achieved_at is None


async def test_checks_keep_coming_until_the_levels_evidence_is_there(
    db_session: AsyncSession,
) -> None:
    """Two answers a day apart end an exam component's retention checks, not a safety one's."""
    due: dict[Stakes, bool] = {}
    for level in (Stakes.EXAM, Stakes.SAFETY):
        learner, _subject, kc = await _component(db_session, level=level)
        await _answer(db_session, learner, kc, days_ago=30.0)
        await _answer(db_session, learner, kc, days_ago=28.0)
        checks = await mastery.due_retention_checks(db_session, learner.id, now=NOW)
        due[level] = kc.id in {c.kc_id for c in checks}
    assert due == {Stakes.EXAM: False, Stakes.SAFETY: True}


# --- ready to move on is not a claim ----------------------------------------------------------


async def test_one_long_sitting_moves_the_plan_on_but_is_not_called_mastered(
    db_session: AsyncSession,
) -> None:
    learner, subject, kc = await _component(db_session)
    await _run(db_session, learner, kc, 13, first=0.02, last=0.0)
    assert await plan_svc.mastered_kc_ids(db_session, learner.id, [kc.id]) == {kc.id}
    read = await _read(db_session, learner, subject)
    assert (read.mastered, read.status) == (False, KCStatus.IN_PROGRESS)
    assert read.status_reason == "One more unaided check on this, a day or more from now."


async def test_an_achievement_outlives_misses_and_says_a_later_answer_went_wrong(
    db_session: AsyncSession,
) -> None:
    learner, subject, kc = await _component(db_session)
    await _run(db_session, learner, kc, 13, first=3.0, last=1.0)
    earned = (await _state(db_session, learner, kc)).achieved_at
    for i in range(6):
        await _answer(db_session, learner, kc, days_ago=0.5 - i * 0.01, score=0.0)
    read = await _read(db_session, learner, subject)
    assert (read.mastered, read.achieved_at) == (True, earned)
    # Kept as achieved, and no longer shown as solid (W10).
    assert read.state is not State.SOLID and read.status_reason == LAPSED_REASON
    assert await plan_svc.mastered_kc_ids(db_session, learner.id, [kc.id]) == set()


async def test_a_topic_is_not_mastered_past_a_weak_component(db_session: AsyncSession) -> None:
    learner, subject, kc = await _component(db_session)
    db_session.add(KC(topic_id=kc.topic_id, slug=f"w-{uuid.uuid4().hex[:6]}", name="Weak"))
    await db_session.flush()
    await _run(db_session, learner, kc, 13, first=3.0, last=0.0)
    read = await analytics_svc.subject_mastery(db_session, learner.id, subject.id)
    assert (read.topics[0].mastered, read.mastered) == (False, False)


# --- nothing but measured evidence ------------------------------------------------------------


async def _placed(session: AsyncSession, learner: Learner, kc: KC) -> None:
    await mastery.seed_prior(session, learner.id, kc.id, Estimate(ability=1.75, uncertainty=0.6))


async def _linked(session: AsyncSession, learner: Learner, kc: KC) -> None:
    """The strongest head start there is, already confirmed."""
    _, _, source = await _component(session, learner)
    session.add(
        LearnerKCState(
            learner_id=learner.id,
            kc_id=source.id,
            ability=3.0,
            uncertainty=0.1,
            last_seen_at=NOW - timedelta(days=30),
        )
    )
    await session.flush()
    await mastery.seed_transfer(
        session,
        learner.id,
        target_kc_id=kc.id,
        source_kc_id=source.id,
        link_id=uuid.uuid4(),
        now=NOW - timedelta(days=30),
    )
    (await _state(session, learner, kc)).transfer_confirmed_at = NOW
    await session.flush()


async def _self_rated(session: AsyncSession, learner: Learner, kc: KC) -> None:
    for day in range(30, 5, -1):
        await _answer(session, learner, kc, days_ago=float(day), kind=EvidenceKind.SELF_REPORTED)


async def _inferred(session: AsyncSession, learner: Learner, kc: KC) -> None:
    """Many right answers on a component that depends on this one."""
    dependent = KC(topic_id=kc.topic_id, slug=f"d-{uuid.uuid4().hex[:6]}", name="Dependent")
    session.add(dependent)
    await session.flush()
    session.add(KCEdge(kc_id=dependent.id, prereq_kc_id=kc.id))
    await session.flush()
    for day in range(30, 5, -1):
        await _answer(session, learner, dependent, days_ago=float(day))


@pytest.mark.parametrize("head_start", [_placed, _linked, _self_rated, _inferred])
async def test_no_other_evidence_ever_earns_an_achievement(
    db_session: AsyncSession, head_start: Callable
) -> None:
    """Each kind on its own, and then with two right answers a day apart: exactly the retention
    evidence an achievement needs, on an estimate only the head start could have lifted over
    the bar. Before W5 the placed and the linked learner were called mastered here."""
    learner, subject, kc = await _component(db_session, level=Stakes.CURIOSITY)
    await head_start(db_session, learner, kc)
    alone = await _read(db_session, learner, subject)
    assert alone.mastered is False and alone.status_reason

    await _answer(db_session, learner, kc, days_ago=2.0)
    await _answer(db_session, learner, kc, days_ago=0.5)
    state = await _state(db_session, learner, kc)
    assert state.achieved_at is None

    # And the measured estimate is the one the same two answers give anybody.
    plain, _, other = await _component(db_session)
    await _answer(db_session, plain, other, days_ago=2.0)
    await _answer(db_session, plain, other, days_ago=0.5)
    bare = await _state(db_session, plain, other)
    assert (state.ability, state.uncertainty) == (bare.ability, bare.uncertainty)


async def test_a_placement_still_sets_where_teaching_starts(db_session: AsyncSession) -> None:
    learner, subject, kc = await _component(db_session)
    await _placed(db_session, learner, kc)
    standing = (await mastery.kc_standings(db_session, learner.id, [kc.id]))[kc.id]
    assert (standing.combined.ability, standing.current.ability) == (1.75, 0.0)
    level = await mastery.subject_level(db_session, learner.id, subject.id)
    assert level.ability == 1.75


# --- choosing a level -------------------------------------------------------------------------


async def test_raising_the_stakes_keeps_what_was_achieved(db_session: AsyncSession) -> None:
    learner, subject, kc = await _component(db_session)
    await _run(db_session, learner, kc, 13, first=3.0, last=0.0)
    earned = (await _state(db_session, learner, kc)).achieved_at
    assert earned is not None
    await stakes_svc.choose(db_session, learner.id, subject, Stakes.SAFETY)
    state = await _state(db_session, learner, kc)
    assert state.achieved_at == earned
    assert state.retention_shown_at is None  # and checks resume under the stricter rule
    assert await plan_svc.mastered_kc_ids(db_session, learner.id, [kc.id]) == set()


async def test_lowering_the_stakes_recognises_what_is_already_there(
    db_session: AsyncSession,
) -> None:
    learner, subject, kc = await _component(db_session)
    await _run(db_session, learner, kc, 10, first=3.0, last=0.0)
    assert (await _state(db_session, learner, kc)).achieved_at is None
    await stakes_svc.choose(db_session, learner.id, subject, Stakes.CURIOSITY)
    assert (await _state(db_session, learner, kc)).achieved_at is not None


async def test_a_curated_subject_is_chosen_for_one_learner_only(db_session: AsyncSession) -> None:
    learner, subject, kc = await _component(db_session, curated=True)
    other = Learner(handle=f"o-{uuid.uuid4().hex[:8]}")
    db_session.add(other)
    await db_session.flush()
    await stakes_svc.choose(db_session, learner.id, subject, Stakes.SAFETY)
    assert await mastery.stakes_by_kc(db_session, learner.id, [kc.id]) == {kc.id: Stakes.SAFETY}
    assert await mastery.stakes_by_kc(db_session, other.id, [kc.id]) == {kc.id: Stakes.EXAM}


async def test_the_stakes_routes(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession
) -> None:
    _, subject, _kc = await _component(db_session, api_learner, level=Stakes.CURIOSITY)
    url = f"{API}/subjects/{subject.id}/stakes"
    first = (await api_client.get(url)).json()
    assert (first["level"], first["source"], first["locked"]) == ("curiosity", "inferred", False)
    assert first["line"] == "Guru is treating this as for curiosity. You can change that."

    raised = (await api_client.put(url, json={"level": "exam"})).json()
    assert (raised["level"], raised["source"]) == ("exam", "chosen")
    cleared = (await api_client.put(url, json={"level": None})).json()
    assert (cleared["level"], cleared["source"]) == ("curiosity", "inferred")
    assert (await api_client.put(url, json={"level": "extreme"})).status_code == 422


async def test_a_safety_subject_cannot_be_lowered(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession
) -> None:
    _, subject, _kc = await _component(db_session, api_learner, level=Stakes.SAFETY)
    url = f"{API}/subjects/{subject.id}/stakes"
    read = (await api_client.get(url)).json()
    assert (read["locked"], read["options"]) == (True, ["safety"])
    refused = await api_client.put(url, json={"level": "curiosity"})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "stakes_floor"
    assert (await api_client.get(url)).json()["level"] == "safety"


async def test_the_commit_takes_the_level_from_the_server_not_the_body(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession
) -> None:
    record = CurriculumProposal(
        learner_id=api_learner.id, grounded_in_sources=False, stakes=Stakes.SAFETY
    )
    db_session.add(record)
    await db_session.commit()
    created = await api_client.post(
        f"{API}/subjects/commit",
        json={
            "subject_name": "Scuba",
            "topics": [{"name": "T", "description": "", "kcs": [{"name": "K"}]}],
            "proposal_id": str(record.id),
            "stakes": "curiosity",
        },
    )
    assert created.status_code == 201, created.text
    read = (await api_client.get(f"{API}/subjects/{created.json()['id']}/stakes")).json()
    assert read["level"] == "safety"


async def test_a_published_copy_carries_the_level(db_session: AsyncSession) -> None:
    learner, subject, _kc = await _component(db_session, level=Stakes.SAFETY)
    publication = await publication_svc.request_publication(db_session, subject, learner, "")
    assert publication.snapshot["subject"]["stakes"] == "safety"


# --- testing out ------------------------------------------------------------------------------


@pytest.fixture
def no_generator() -> Iterator[None]:
    """A model whose replies are not questions, so the bank below is what gets served."""
    app.dependency_overrides[get_llm_client] = lambda: fake_llm_client("not a question")
    yield
    app.dependency_overrides.pop(get_llm_client, None)


async def _bank(session: AsyncSession, learner: Learner, kc: KC, n: int = 5) -> None:
    for i in range(n):
        session.add(
            Item(
                item_type=ItemType.MCQ,
                stem=f"Q{i}",
                answer_key={"choices": ["right", "wrong"], "correct": 0},
                owner_learner_id=learner.id,
                author_learner_id=learner.id,
                kc_links=[ItemKC(kc_id=kc.id, weight=1.0)],
            )
        )
    await session.commit()


async def _ask(client: AsyncClient, kc_id: uuid.UUID) -> dict:
    r = await client.post(f"{API}/kcs/{kc_id}/test-out")
    assert r.status_code == 200, r.text
    return r.json()


async def _reply(client: AsyncClient, question: dict, right: bool, **extra) -> dict:
    r = await client.post(
        f"{API}/items/{question['item']['id']}/answer",
        json={"response": {"choice": 0 if right else 1}, **extra},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_testing_out_passes_after_three_unaided_answers(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    kc_id, learner_id = kc.id, api_learner.id
    await _bank(db_session, api_learner, kc)
    seen, outcomes, runs = set(), [], set()
    for _ in range(testing_out.STEPS):
        question = await _ask(api_client, kc_id)
        seen.add(question["item"]["id"])
        runs.add(question["run_id"])
        outcomes.append((await _reply(api_client, question, True))["test_out"]["outcome"])
    assert outcomes == ["continue", "continue", "passed"]
    assert (len(seen), len(runs)) == (3, 1)
    # It is ordinary measured evidence.
    evidence = await mastery.kc_evidence(db_session, learner_id, [kc_id])
    assert evidence[kc_id].unassisted_items == 3
    assert (await _ask(api_client, kc_id))["run_id"] not in runs  # a finished run is over


async def test_a_miss_corrects_the_estimate_and_nothing_else(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    await _run(db_session, api_learner, kc, 13, first=3.0, last=1.0)
    before = await _state(db_session, api_learner, kc)
    ability, earned = before.ability, before.achieved_at
    assert earned is not None
    await _bank(db_session, api_learner, kc)
    kc_id, learner_id = kc.id, api_learner.id

    for _ in range(get_settings().detour_min_failures):
        graded = await _reply(api_client, await _ask(api_client, kc_id), False)
        assert graded["test_out"]["outcome"] == "corrected"

    db_session.expire_all()
    after = await db_session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id == kc_id
        )
    )
    assert after is not None
    assert after.ability < ability
    assert after.achieved_at == earned
    # Enough misses to send anyone on a detour, had they been ordinary answers.
    struggle = await mastery.recent_struggle(
        db_session, learner_id, kc_id, threshold=get_settings().detour_failure_threshold
    )
    assert struggle.consecutive_failures == 0


async def test_a_missed_test_out_offers_no_prerequisite_probe(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    prereq = KC(topic_id=kc.topic_id, slug="prereq", name="Prereq")
    db_session.add(prereq)
    await db_session.flush()
    db_session.add(KCEdge(prereq_kc_id=prereq.id, kc_id=kc.id))
    await _bank(db_session, api_learner, kc)
    question = await _ask(api_client, kc.id)
    missed = await _reply(api_client, question, False)
    assert missed["test_out"]["outcome"] == "corrected"
    assert missed["probe"] is None
    # The same question missed again in ordinary practice does get the offer.
    again = await _reply(api_client, question, False)
    assert again["test_out"] is None
    assert again["probe"]["kc_name"] == "Prereq"


async def test_an_ordinary_miss_still_counts_as_struggle(db_session: AsyncSession) -> None:
    learner, _subject, kc = await _component(db_session)
    await _answer(db_session, learner, kc, days_ago=1.0, score=0.0)
    struggle = await mastery.recent_struggle(db_session, learner.id, kc.id, threshold=0.5)
    assert struggle.consecutive_failures == 1


async def test_help_does_not_advance_a_run_and_an_open_question_comes_back(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    kc_id = kc.id
    await _bank(db_session, api_learner, kc)
    question = await _ask(api_client, kc_id)
    assert (await _ask(api_client, kc_id))["item"]["id"] == question["item"]["id"]
    helped = (await _reply(api_client, question, True, hints_used=1))["test_out"]
    assert (helped["outcome"], helped["passes"]) == ("continue", 0)
    assert (await _ask(api_client, kc_id))["run_id"] == question["run_id"]


async def test_a_retry_reports_the_same_and_later_practice_reports_nothing(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    learner_id = api_learner.id
    await _bank(db_session, api_learner, kc)
    question = await _ask(api_client, kc.id)
    attempt = str(uuid.uuid4())
    first = await _reply(api_client, question, True, attempt_id=attempt)
    again = await _reply(api_client, question, True, attempt_id=attempt)
    assert first["test_out"] == again["test_out"] is not None
    recorded = await db_session.scalar(
        select(func.count())
        .select_from(LearningEvent)
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type == testing_out.TEST_OUT_EVENT,
        )
    )
    assert recorded == 2  # served and answered, once each
    assert (await _reply(api_client, question, True))["test_out"] is None


async def test_an_abandoned_run_is_not_resumed(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    kc_id = kc.id
    await _bank(db_session, api_learner, kc)
    first = await _ask(api_client, kc_id)
    event = await db_session.scalar(
        select(LearningEvent).where(LearningEvent.event_type == testing_out.TEST_OUT_EVENT)
    )
    assert event is not None
    old = (NOW - testing_out.OPEN_FOR - timedelta(minutes=5)).isoformat()
    await db_session.execute(
        update(LearningEvent)
        .where(LearningEvent.id == event.id)
        .values(payload={**event.payload, "at": old})
    )
    db_session.expire_all()
    assert (await _ask(api_client, kc_id))["run_id"] != first["run_id"]


async def test_a_component_with_nothing_to_ask_says_so(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession, no_generator: None
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    r = await api_client.post(f"{API}/kcs/{kc.id}/test-out")
    assert r.status_code == 502


async def test_the_question_is_written_and_aimed_above_the_learner(
    api_client: AsyncClient, api_learner: Learner, db_session: AsyncSession
) -> None:
    _, _subject, kc = await _component(db_session, api_learner)
    await _placed(db_session, api_learner, kc)
    app.dependency_overrides[get_llm_client] = lambda: fake_llm_client(
        json.dumps({"stem": "Explain it."})
    )
    try:
        question = await _ask(api_client, kc.id)
    finally:
        app.dependency_overrides.pop(get_llm_client, None)
    assert question["item"]["item_type"] == "short"
    assert question["item"]["difficulty"] == pytest.approx(2.75)
