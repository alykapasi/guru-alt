"""Propagation through the tracer (W3): inferred evidence moves prerequisites' combined estimate,
is recorded on an event, is capped, and never makes anything mastered."""

import random
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import evidence, mastery, propagation
from app.learning.diagnosis import FailureKind
from app.learning.mastery import INFERENCE_EVENT, Observation
from app.learning.rollup import KCStatus
from app.llm.registry import fake_llm_client
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.services import analytics as analytics_svc
from app.services import lesson_plan as plan_svc

T0 = datetime(2026, 6, 1, 12, tzinfo=UTC)


async def _graph(
    session: AsyncSession, names: Sequence[str], edges: Sequence[tuple[str, str]]
) -> tuple[Learner, Subject, dict[str, KC]]:
    """A learner, a subject with one topic, and its components joined ``(prereq, kc)``."""
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    session.add_all([learner, subject])
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = {name: KC(topic_id=topic.id, slug=name, name=name) for name in names}
    session.add_all(kcs.values())
    await session.flush()
    session.add_all(KCEdge(prereq_kc_id=kcs[p].id, kc_id=kcs[k].id) for p, k in edges)
    await session.flush()
    return learner, subject, kcs


async def _answer(
    session: AsyncSession,
    learner: Learner,
    kc: KC,
    score: float,
    *,
    at: datetime = T0,
    diagnosis: dict | None = None,
) -> None:
    await mastery.record_observation(
        session,
        Observation(
            learner_id=learner.id,
            kc_weights={kc.id: 1.0},
            score=score,
            kc_diagnoses={kc.id: diagnosis} if diagnosis is not None else None,
        ),
        now=at,
    )


async def _inferences(session: AsyncSession, kc: KC) -> list[LearningEvent]:
    rows = await session.scalars(
        select(LearningEvent)
        .where(LearningEvent.kc_id == kc.id, LearningEvent.event_type == INFERENCE_EVENT)
        .order_by(LearningEvent.created_at)
    )
    return list(rows.all())


async def _state(session: AsyncSession, learner: Learner, kc: KC) -> LearnerKCState | None:
    return await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner.id, LearnerKCState.kc_id == kc.id
        )
    )


async def _status(session: AsyncSession, learner: Learner, kc: KC) -> KCStatus:
    standing = (await mastery.kc_standings(session, learner.id, [kc.id], now=T0))[kc.id]
    return standing.status(bar=get_settings().mastery_conservative_bar)


async def test_a_pass_moves_the_prerequisite_combined_estimate_only(
    db_session: AsyncSession,
) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])

    await _answer(db_session, learner, kcs["a"], 1.0)

    state = await _state(db_session, learner, kcs["b"])
    assert state is not None
    # Measured estimate untouched: no answer here.
    assert (state.ability, state.uncertainty, state.last_seen_at) == (0.0, 1.0, None)
    assert state.combined_ability is not None and state.combined_ability > 0.0
    assert state.combined_uncertainty is not None and state.combined_uncertainty < 1.0
    assert state.inferred_weight == pytest.approx(propagation.SUCCESS_SHARE)
    assert state.inferred_at == T0
    assert await _status(db_session, learner, kcs["b"]) is KCStatus.INFERRED


async def test_the_inference_is_recorded_on_an_event(db_session: AsyncSession) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])

    await _answer(db_session, learner, kcs["a"], 1.0)

    (event,) = await _inferences(db_session, kcs["b"])
    payload = event.payload
    assert evidence.tier_of(event.event_type, payload) is evidence.Tier.INFERRED
    assert payload["source_kc_id"] == str(kcs["a"].id)
    assert payload["direction"] == "success"
    assert payload["depth"] == 1
    assert payload["named"] is False
    assert payload["weight"] == pytest.approx(propagation.SUCCESS_SHARE)
    assert payload["requested_weight"] == pytest.approx(propagation.SUCCESS_SHARE)
    assert payload["capped"] is False
    assert payload["prior_ability"] == 0.0
    assert payload["posterior_ability"] > 0.0
    # Not an attempt: the attempt it came from is in the payload, the column is empty.
    assert event.attempt_id is None
    source = await db_session.scalar(
        select(LearningEvent).where(
            LearningEvent.kc_id == kcs["a"].id, LearningEvent.event_type == "observation"
        )
    )
    assert source is not None
    assert payload["source_attempt_id"] == str(source.attempt_id)


async def test_a_chain_reaches_two_levels(db_session: AsyncSession) -> None:
    learner, _, kcs = await _graph(
        db_session, ["a", "b", "c", "d"], [("a", "b"), ("b", "c"), ("c", "d")]
    )

    await _answer(db_session, learner, kcs["d"], 1.0)

    assert [e.payload["depth"] for e in await _inferences(db_session, kcs["c"])] == [1]
    assert [e.payload["depth"] for e in await _inferences(db_session, kcs["b"])] == [2]
    assert await _inferences(db_session, kcs["a"]) == []


async def test_a_failure_blames_the_named_prerequisite(db_session: AsyncSession) -> None:
    learner, _, kcs = await _graph(
        db_session, ["Vectors", "Matrices", "x"], [("Vectors", "x"), ("Matrices", "x")]
    )
    diagnosis = {"kind": FailureKind.PREREQUISITE.value, "prerequisite": "vectors"}

    await _answer(db_session, learner, kcs["x"], 0.0, diagnosis=diagnosis)

    (named,) = await _inferences(db_session, kcs["Vectors"])
    (other,) = await _inferences(db_session, kcs["Matrices"])
    assert named.payload["direction"] == "blame"
    assert named.payload["named"] is True
    assert named.payload["weight"] == pytest.approx(
        propagation.FAILURE_SHARE * propagation.NAMED_BLAME_SHARE
    )
    assert other.payload["weight"] == pytest.approx(
        propagation.FAILURE_SHARE * (1 - propagation.NAMED_BLAME_SHARE)
    )
    state = await _state(db_session, learner, kcs["Vectors"])
    assert state is not None and state.combined_ability is not None
    assert state.combined_ability < 0.0


async def test_a_component_the_answer_measured_is_not_also_inferred(
    db_session: AsyncSession,
) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])

    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id, kc_weights={kcs["a"].id: 1.0, kcs["b"].id: 1.0}, score=1.0
        ),
        now=T0,
    )

    assert await _inferences(db_session, kcs["b"]) == []


async def test_a_self_rating_passes_nothing_on(db_session: AsyncSession) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])

    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id,
            kc_weights={kcs["a"].id: 1.0},
            score=1.0,
            evidence_kind=mastery.EvidenceKind.SELF_REPORTED,
        ),
        now=T0,
    )

    assert await _inferences(db_session, kcs["b"]) == []


async def test_inferred_weight_is_capped_until_measured_evidence_grows(
    db_session: AsyncSession,
) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])

    for i in range(6):
        await _answer(db_session, learner, kcs["a"], 1.0, at=T0 + timedelta(days=i))

    state = await _state(db_session, learner, kcs["b"])
    assert state is not None
    assert state.inferred_weight == pytest.approx(propagation.INFERRED_WEIGHT_FLOOR)
    events = await _inferences(db_session, kcs["b"])
    assert len(events) == 3  # 1/3 + 1/3 + 1/3; the rest had no room
    assert [e.payload["capped"] for e in events] == [False, False, False]

    # Measured answers on b make room for more inference.
    for i in range(2):
        await _answer(db_session, learner, kcs["b"], 1.0, at=T0 + timedelta(days=10 + i))
    await _answer(db_session, learner, kcs["a"], 1.0, at=T0 + timedelta(days=12))
    await db_session.refresh(state)
    assert state.measured_weight == pytest.approx(2.0)
    assert state.inferred_weight == pytest.approx(1.0 + propagation.SUCCESS_SHARE)


async def test_a_measured_answer_also_moves_the_combined_estimate(
    db_session: AsyncSession,
) -> None:
    learner, _, kcs = await _graph(db_session, ["b", "a"], [("b", "a")])
    await _answer(db_session, learner, kcs["a"], 1.0)
    state = await _state(db_session, learner, kcs["b"])
    assert state is not None
    before = state.combined_ability
    assert before is not None

    await _answer(db_session, learner, kcs["b"], 0.0, at=T0 + timedelta(hours=1))

    await db_session.refresh(state)
    assert state.combined_ability is not None and state.combined_ability < before
    assert state.ability < 0.0
    assert await _status(db_session, learner, kcs["b"]) is KCStatus.IN_PROGRESS


# --- inferred evidence never masters anything --------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_no_amount_of_inference_masters_a_prerequisite(
    db_session: AsyncSession, seed: int
) -> None:
    """A diamond under a long run of answers on the top component, mostly passes. Every
    prerequisite ends either inferred or, where it was measured once below the bar, still in
    progress on exactly that measurement — never mastered, never achieved."""
    rng = random.Random(seed)
    learner, _, kcs = await _graph(
        db_session, ["a", "b", "c", "d"], [("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")]
    )
    await _answer(db_session, learner, kcs["b"], 0.6, at=T0 - timedelta(days=1))
    measured_b = await _state(db_session, learner, kcs["b"])
    assert measured_b is not None
    b_estimate = (measured_b.ability, measured_b.uncertainty)

    for i in range(60):
        score = 1.0 if rng.random() < 0.9 else rng.random()
        await _answer(db_session, learner, kcs["d"], score, at=T0 + timedelta(days=i))

    later = T0 + timedelta(days=60)
    ids = [kcs[k].id for k in ("a", "b", "c")]
    assert await plan_svc.mastered_kc_ids(db_session, learner.id, ids) == set()
    bar = get_settings().mastery_conservative_bar
    standings = await mastery.kc_standings(db_session, learner.id, ids, now=later)
    assert standings[kcs["a"].id].status(bar=bar) is KCStatus.INFERRED
    assert standings[kcs["c"].id].status(bar=bar) is KCStatus.INFERRED
    assert standings[kcs["b"].id].status(bar=bar) is KCStatus.IN_PROGRESS
    assert all(s.achieved_at is None for s in standings.values())
    await db_session.refresh(measured_b)
    assert (measured_b.ability, measured_b.uncertainty) == b_estimate
    # ...while the combined estimates did move: the inference is there, just not counted.
    assert standings[kcs["a"].id].combined.ability > 0.0
    assert (
        standings[kcs["c"].id].combined.conservative > standings[kcs["c"].id].current.conservative
    )


# --- what the API reports ----------------------------------------------------


async def test_subject_mastery_reports_each_state_and_the_coverage(
    db_session: AsyncSession,
) -> None:
    learner, subject, kcs = await _graph(
        db_session, ["inferred", "measured", "untested"], [("inferred", "measured")]
    )
    await _answer(db_session, learner, kcs["measured"], 0.0)

    read = await analytics_svc.subject_mastery(db_session, learner.id, subject.id)

    by_name = {kc.kc_name: kc for kc in read.topics[0].kcs}
    assert by_name["untested"].status is KCStatus.UNTESTED
    assert by_name["untested"].combined_ability is None
    assert by_name["inferred"].status is KCStatus.INFERRED
    assert not by_name["inferred"].assessed
    assert by_name["inferred"].combined_ability is not None
    assert by_name["inferred"].combined_ability < 0.0
    assert by_name["inferred"].ability == 0.0  # the measured estimate: still the prior
    assert by_name["measured"].status is KCStatus.IN_PROGRESS
    topic = read.topics[0]
    assert topic.coverage == pytest.approx(1 / 3)
    assert topic.status_counts == {
        KCStatus.UNTESTED: 1,
        KCStatus.INFERRED: 1,
        KCStatus.IN_PROGRESS: 1,
        KCStatus.MASTERED: 0,
    }
    assert read.coverage == pytest.approx(1 / 3)
    assert read.status_counts == topic.status_counts


# --- the likeliest prerequisite ----------------------------------------------


async def test_a_detour_goes_to_the_least_certain_prerequisite_first(
    db_session: AsyncSession,
) -> None:
    """Before W3 a stuck learner was sent to the first prerequisite in edge order. Now it is
    the one that would take most of the blame: the least certain."""
    learner, subject, kcs = await _graph(
        db_session, ["pinned", "vague", "x"], [("pinned", "x"), ("vague", "x")]
    )
    now = datetime.now(UTC)
    for name in ("pinned", "vague"):
        db_session.add(
            LearnerKCState(
                learner_id=learner.id,
                kc_id=kcs[name].id,
                ability=2.0,
                uncertainty=0.2,
                last_seen_at=now,
            )
        )
    await db_session.flush()
    plan = await plan_svc.generate_lesson_plan(
        db_session, fake_llm_client(), learner_id=learner.id, subject_id=subject.id, goal=None
    )
    assert plan is not None
    assert next(s for s in plan.steps if s["status"] == "active")["kc_id"] == str(kcs["x"].id)

    # Both lapse below the bar; `pinned` is still well pinned down, `vague` is not.
    for name, uncertainty in (("pinned", 0.2), ("vague", 0.9)):
        state = await _state(db_session, learner, kcs[name])
        assert state is not None
        state.ability, state.uncertainty = -1.0, uncertainty
    await db_session.flush()
    for _ in range(2):
        await mastery.record_observation(
            db_session, Observation(learner_id=learner.id, kc_weights={kcs["x"].id: 1.0}, score=0.1)
        )

    revised = await plan_svc.revise_plan(db_session, learner_id=learner.id, subject_id=subject.id)

    assert revised is not None
    first = revised.steps[0]
    assert first["step_type"] == "detour"
    assert first["kc_id"] == str(kcs["vague"].id)
