"""DB-backed tracer service: persistence, decay, multi-KC apportioning, roll-up."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import mastery
from app.learning.mastery import Observation
from app.learning.rollup import KCStatus
from app.learning.tracer import DEFAULT_UNCERTAINTY, Estimate, GlickoEstimator
from app.models.knowledge import KC, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearningEvent


async def _seed(
    session: AsyncSession, *, kc_slugs: Sequence[str] = ("a",)
) -> tuple[Learner, Subject, Topic, list[KC]]:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    session.add_all([learner, subject])
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = [KC(topic_id=topic.id, slug=s, name=s) for s in kc_slugs]
    session.add_all(kcs)
    await session.flush()
    return learner, subject, topic, kcs


async def _events_for(session: AsyncSession, kc_id: uuid.UUID) -> Sequence[LearningEvent]:
    return (await session.scalars(select(LearningEvent).where(LearningEvent.kc_id == kc_id))).all()


async def test_record_creates_state_and_event(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (state,) = await mastery.record_observation(db_session, obs)

    assert state.ability > 0.0
    assert state.uncertainty < DEFAULT_UNCERTAINTY
    assert state.last_seen_at is not None

    (event,) = await _events_for(db_session, kc.id)
    assert event.event_type == "observation"
    assert event.payload["score"] == 1.0
    assert event.payload["weight"] == 1.0
    assert event.payload["estimator"] == "glicko"


async def test_repeated_correct_sharpens(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (first,) = await mastery.record_observation(db_session, obs)
    a1, u1 = first.ability, first.uncertainty
    (second,) = await mastery.record_observation(db_session, obs)

    assert second.ability > a1
    assert second.uncertainty < u1
    assert len(await _events_for(db_session, kc.id)) == 2


async def test_wrong_answer_lowers_ability(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=0.0)
    (state,) = await mastery.record_observation(db_session, obs)
    assert state.ability < 0.0


# --- seed_prior ---------------------------------------------------------


async def test_seed_prior_writes_when_absent(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    estimate = Estimate(ability=1.75, uncertainty=0.6)
    state = await mastery.seed_prior(db_session, learner.id, kc.id, estimate)

    assert state is not None
    # Where teaching starts, and nothing mastery reads (W5).
    assert (state.combined_ability, state.combined_uncertainty) == (1.75, 0.6)
    assert (state.ability, state.uncertainty) == (0.0, 1.0)
    (event,) = await _events_for(db_session, kc.id)
    assert event.event_type == "placement_seed"
    assert event.payload["source"] == "placement"


async def test_seed_prior_noops_when_state_exists(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (real,) = await mastery.record_observation(db_session, obs)

    result = await mastery.seed_prior(db_session, learner.id, kc.id, Estimate(ability=1.75))

    assert result is None
    # The real evidence is untouched.
    current = await db_session.scalar(
        select(mastery.LearnerKCState).where(mastery.LearnerKCState.id == real.id)
    )
    assert current is not None
    assert current.ability == real.ability


async def test_estimate_unseen_kc_is_prior(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    est = await mastery.estimate_kc(db_session, learner.id, kc.id)
    assert est.ability == 0.0
    assert est.uncertainty == DEFAULT_UNCERTAINTY


async def test_decay_widens_uncertainty_between_sessions(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    t0 = datetime.now(UTC)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (state,) = await mastery.record_observation(db_session, obs, now=t0)
    sharpened = state.uncertainty

    later = await mastery.estimate_kc(db_session, learner.id, kc.id, now=t0 + timedelta(days=90))
    assert later.uncertainty > sharpened
    assert later.ability == state.ability  # decay forgets certainty, not the estimate


async def test_multi_kc_apportions_credit_by_weight(db_session: AsyncSession) -> None:
    learner, _, _, (a, b) = await _seed(db_session, kc_slugs=("a", "b"))
    obs = Observation(learner_id=learner.id, kc_weights={a.id: 1.0, b.id: 1.0}, score=1.0)
    states = {s.kc_id: s for s in await mastery.record_observation(db_session, obs)}

    # Equal weights ⇒ symmetric, and each KC got exactly a weight-0.5 update.
    expected = GlickoEstimator().update(Estimate(), score=1.0, difficulty=0.0, weight=0.5)
    assert states[a.id].ability == states[b.id].ability == expected.ability
    # ...which is a smaller move than a full single-KC update would have been.
    full = GlickoEstimator().update(Estimate(), score=1.0, difficulty=0.0, weight=1.0)
    assert states[a.id].ability < full.ability


async def test_rollup_topic_widened_by_untested_kc(db_session: AsyncSession) -> None:
    learner, _, topic, (a, _b) = await _seed(db_session, kc_slugs=("a", "b"))
    # Master `a` with several correct answers; leave `b` untested.
    obs = Observation(learner_id=learner.id, kc_weights={a.id: 1.0}, score=1.0)
    for _ in range(5):
        await mastery.record_observation(db_session, obs)

    a_est = await mastery.estimate_kc(db_session, learner.id, a.id)
    rolled = await mastery.rollup_topic(db_session, learner.id, topic.id)
    topic_est = rolled.estimate

    assert topic_est.ability > 0.5  # dominated by what we measured on `a`
    assert a_est.uncertainty < topic_est.uncertainty < DEFAULT_UNCERTAINTY  # `b` widens it
    # ...and the roll-up says so: half the topic is measured, the other half untested (W3).
    assert rolled.coverage == 0.5
    assert rolled.counts[KCStatus.UNTESTED] == 1


async def test_rollup_empty_topic_is_prior(db_session: AsyncSession) -> None:
    learner, _, topic, _ = await _seed(db_session, kc_slugs=())
    rolled = await mastery.rollup_topic(db_session, learner.id, topic.id)
    assert rolled.estimate.ability == 0.0
    assert rolled.estimate.uncertainty == DEFAULT_UNCERTAINTY
    assert rolled.total == 0
    assert rolled.coverage == 0.0


async def test_rollup_subject_weights_topics_by_kc_count(db_session: AsyncSession) -> None:
    # One subject, two topics: a 1-KC topic (strong) and a 3-KC topic (weak). The subject
    # should be pulled toward the larger (more-KC) topic.
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    db_session.add_all([learner, subject])
    await db_session.flush()
    strong = Topic(subject_id=subject.id, slug="strong", name="strong")
    weak = Topic(subject_id=subject.id, slug="weak", name="weak")
    db_session.add_all([strong, weak])
    await db_session.flush()
    strong_kc = KC(topic_id=strong.id, slug="sk", name="sk")
    weak_kcs = [KC(topic_id=weak.id, slug=f"wk{i}", name=f"wk{i}") for i in range(3)]
    db_session.add_all([strong_kc, *weak_kcs])
    await db_session.flush()

    # Equal evidence per KC (same count, same difficulty) ⇒ equal uncertainty, so the
    # subject mean is driven purely by the KC-count weighting.
    for _ in range(4):
        await mastery.record_observation(
            db_session,
            Observation(learner_id=learner.id, kc_weights={strong_kc.id: 1.0}, score=1.0),
        )
        for wk in weak_kcs:
            await mastery.record_observation(
                db_session,
                Observation(learner_id=learner.id, kc_weights={wk.id: 1.0}, score=0.0),
            )

    strong_est = (await mastery.rollup_topic(db_session, learner.id, strong.id)).estimate
    weak_est = (await mastery.rollup_topic(db_session, learner.id, weak.id)).estimate
    subject_rollup = await mastery.rollup_subject(db_session, learner.id, subject.id)
    subject_est = subject_rollup.estimate
    assert subject_rollup.total == 4
    assert subject_rollup.coverage == 1.0

    assert weak_est.ability < subject_est.ability < strong_est.ability
    midpoint = (strong_est.ability + weak_est.ability) / 2
    assert subject_est.ability < midpoint  # 3 weak KCs outweigh 1 strong KC


# --- FSRS retention scheduling ----------------------------------------------


async def test_record_schedules_fsrs_review(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    t0 = datetime.now(UTC)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (state,) = await mastery.record_observation(db_session, obs, now=t0)
    assert state.fsrs_card is not None  # opaque card persisted
    assert state.due_at is not None and state.due_at > t0  # scheduled into the future


async def test_due_reviews_lists_only_past_due(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    t0 = datetime.now(UTC)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (state,) = await mastery.record_observation(db_session, obs, now=t0)

    assert await mastery.due_reviews(db_session, learner.id, now=t0) == []  # not due yet

    assert state.due_at is not None
    when_due = state.due_at + timedelta(seconds=1)
    due = await mastery.due_reviews(db_session, learner.id, now=when_due)
    assert [r.kc_id for r in due] == [kc.id]
    assert due[0].ability == state.ability


async def test_due_reviews_orders_soonest_first(db_session: AsyncSession) -> None:
    learner, _, _, (a, b) = await _seed(db_session, kc_slugs=("a", "b"))
    t0 = datetime.now(UTC)
    # `a` recalled perfectly (long interval); `b` forgotten (short interval) ⇒ b due first.
    await mastery.record_observation(
        db_session, Observation(learner_id=learner.id, kc_weights={a.id: 1.0}, score=1.0), now=t0
    )
    await mastery.record_observation(
        db_session, Observation(learner_id=learner.id, kc_weights={b.id: 1.0}, score=0.0), now=t0
    )
    due = await mastery.due_reviews(db_session, learner.id, now=t0 + timedelta(days=400))
    assert [r.kc_id for r in due] == [b.id, a.id]


# --- the KnowledgeTracer seam -----------------------------------------------


def test_default_tracer_satisfies_protocol() -> None:
    assert isinstance(mastery.DEFAULT_TRACER, mastery.KnowledgeTracer)


async def test_tracer_facade_update_estimate_and_due(db_session: AsyncSession) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    (state,) = await mastery.DEFAULT_TRACER.update(db_session, obs)
    assert state.due_at is not None

    est = await mastery.DEFAULT_TRACER.estimate(db_session, learner.id, kc.id)
    assert est.ability == state.ability


# --- S45: one graded answer is one attempt, however many KCs it is tagged to ---


async def test_multi_kc_observation_shares_one_attempt_id(db_session: AsyncSession) -> None:
    """The fan-out is per-KC *evidence*, not three separate learner actions."""
    learner, _subject, _topic, (a, b, c) = await _seed(db_session, kc_slugs=("a", "b", "c"))
    obs = Observation(
        learner_id=learner.id, kc_weights={a.id: 1.0, b.id: 1.0, c.id: 1.0}, score=1.0
    )

    states = await mastery.record_observation(db_session, obs)

    events = (
        await db_session.scalars(
            select(LearningEvent).where(LearningEvent.learner_id == learner.id)
        )
    ).all()
    assert len(states) == 3  # every component still gets its own state
    assert len(events) == 3  # and its own replayable evidence row
    attempt_ids = {e.attempt_id for e in events}
    assert len(attempt_ids) == 1 and None not in attempt_ids  # but one shared attempt


async def test_separate_observations_get_separate_attempt_ids(db_session: AsyncSession) -> None:
    learner, _subject, _topic, (kc,) = await _seed(db_session)
    obs = Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)

    await mastery.record_observation(db_session, obs)
    await mastery.record_observation(db_session, obs)

    events = (
        await db_session.scalars(
            select(LearningEvent).where(LearningEvent.learner_id == learner.id)
        )
    ).all()
    assert len({e.attempt_id for e in events}) == 2  # two real attempts


# --- S13: assistance and repeat exposure are not independent demonstrations ---


async def test_a_hinted_success_moves_mastery_less_than_an_unaided_one(
    db_session: AsyncSession,
) -> None:
    learner, _subject, _topic, (unaided_kc, hinted_kc) = await _seed(
        db_session, kc_slugs=("unaided", "hinted")
    )
    (unaided,) = await mastery.record_observation(
        db_session, Observation(learner_id=learner.id, kc_weights={unaided_kc.id: 1.0}, score=1.0)
    )
    (hinted,) = await mastery.record_observation(
        db_session,
        Observation(learner_id=learner.id, kc_weights={hinted_kc.id: 1.0}, score=1.0, hints_used=2),
    )

    assert 0.0 < hinted.ability < unaided.ability
    # And — the point of S13 — it buys less confidence, not just less credit.
    assert hinted.uncertainty > unaided.uncertainty


async def test_a_hinted_failure_is_also_weaker_evidence(db_session: AsyncSession) -> None:
    """The discount is symmetric: an assisted attempt measures unaided ability poorly either way."""
    learner, _subject, _topic, (unaided_kc, hinted_kc) = await _seed(
        db_session, kc_slugs=("unaided", "hinted")
    )
    (unaided,) = await mastery.record_observation(
        db_session, Observation(learner_id=learner.id, kc_weights={unaided_kc.id: 1.0}, score=0.0)
    )
    (hinted,) = await mastery.record_observation(
        db_session,
        Observation(learner_id=learner.id, kc_weights={hinted_kc.id: 1.0}, score=0.0, hints_used=2),
    )

    assert unaided.ability < hinted.ability < 0.0
    assert hinted.uncertainty > unaided.uncertainty


async def test_the_event_records_the_discount_it_applied(db_session: AsyncSession) -> None:
    learner, _subject, _topic, (kc,) = await _seed(db_session)
    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id,
            kc_weights={kc.id: 1.0},
            score=1.0,
            hints_used=1,
            prior_attempts=1,
        ),
    )

    event = await db_session.scalar(
        select(LearningEvent).where(LearningEvent.learner_id == learner.id)
    )
    assert event is not None
    assert event.payload["hints_used"] == 1
    assert event.payload["prior_attempts"] == 1
    assert event.payload["credit"] == pytest.approx(1 / 3)
    assert event.payload["weight"] == 1.0  # KC apportionment is a separate number


async def test_recent_attempts_counts_sittings_not_rows(db_session: AsyncSession) -> None:
    """One answer is one attempt however many KCs it tags, and old practice does not count."""
    learner, _subject, _topic, (a, b) = await _seed(db_session, kc_slugs=("a", "b"))
    item_id = uuid.uuid4()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    obs = Observation(
        learner_id=learner.id, kc_weights={a.id: 1.0, b.id: 1.0}, score=1.0, item_id=item_id
    )
    await mastery.record_observation(db_session, obs, now=now)

    # Two rows written, one attempt seen.
    assert await mastery.recent_attempts_at_item(db_session, learner.id, item_id) == 1
    # A different item is not this item.
    assert await mastery.recent_attempts_at_item(db_session, learner.id, uuid.uuid4()) == 0
    # Meeting the question again in a later sitting is an independent demonstration. "Later"
    # is measured on the database's clock: the event's created_at is Postgres's now(), and
    # comparing it with this process's clock made the assertion flip under a few ms of drift.
    db_now = await db_session.scalar(select(func.clock_timestamp()))
    assert (
        await mastery.recent_attempts_at_item(
            db_session, learner.id, item_id, within_minutes=0, now=db_now
        )
        == 0
    )


async def test_admin_practice_is_recorded_without_changing_learner_evidence(
    db_session: AsyncSession,
) -> None:
    learner, _, _, (kc,) = await _seed(db_session)
    admin_id, action_id = uuid.uuid4(), uuid.uuid4()
    db_session.info["admin_actor_id"] = str(admin_id)
    db_session.info["admin_action_id"] = str(action_id)
    (state,) = await mastery.record_observation(
        db_session, Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0)
    )
    assert state.ability == 0
    assert state.uncertainty == DEFAULT_UNCERTAINTY
    assert state.last_seen_at is None
    assert state.fsrs_card is None
    (event,) = await _events_for(db_session, kc.id)
    assert event.event_type == "admin_observation"
    assert event.payload["admin_actor_id"] == str(admin_id)
    assert event.payload["admin_action_id"] == str(action_id)


async def test_admin_attempt_creates_no_state_and_replays_its_actual_grade(
    db_session: AsyncSession,
) -> None:
    from app.models.learning import LearnerKCState
    from app.services.assessment import _recorded_grade

    learner, _, _, (kc,) = await _seed(db_session)
    attempt_id = uuid.uuid4()
    db_session.info.update(admin_actor_id=str(uuid.uuid4()), admin_action_id=str(uuid.uuid4()))
    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id,
            kc_weights={kc.id: 1.0},
            score=0.8,
            kc_scores={kc.id: 0.6},
            correct=False,
            detail={"feedback": "Actual admin grade"},
            attempt_id=attempt_id,
        ),
    )
    assert (
        await db_session.scalar(
            select(LearnerKCState).where(LearnerKCState.learner_id == learner.id)
        )
        is None
    )
    grade = await _recorded_grade(db_session, learner.id, attempt_id)
    assert grade is not None
    assert grade.score == 0.8
    assert grade.correct is False
    assert grade.detail == {"feedback": "Actual admin grade"}
    assert grade.component_scores == {kc.id: 0.6}
    db_session.info.clear()
    assert await _recorded_grade(db_session, learner.id, attempt_id) is None


# --- S34: components are locked and updated in a fixed order ---


async def test_components_are_updated_in_id_order(db_session: AsyncSession) -> None:
    """Two multi-component answers must take their row locks in the same order, or each can
    hold one row the other needs. Sorting by id is that order."""
    learner, _subject, _topic, kcs = await _seed(db_session, kc_slugs=("a", "b", "c"))
    ids = sorted(kc.id for kc in kcs)
    states = await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id, kc_weights={kc_id: 1.0 for kc_id in reversed(ids)}, score=1.0
        ),
    )
    assert [s.kc_id for s in states] == ids
