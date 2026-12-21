"""The tracer's use of evidence weights (W2): what events record, and the factors that need
the database (the sitting cap and a new setting)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import evidence, mastery
from app.learning.mastery import Observation
from app.models.assessment import EvidenceKind, Item
from app.models.knowledge import KC, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent

T0 = datetime(2026, 5, 4, 10, 0, tzinfo=UTC)


async def _seed(session: AsyncSession, slugs: tuple[str, ...] = ("a",)) -> tuple[Learner, list[KC]]:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    session.add_all([learner, subject])
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = [KC(topic_id=topic.id, slug=s, name=s) for s in slugs]
    session.add_all(kcs)
    await session.flush()
    return learner, kcs


async def _item(session: AsyncSession, setting: str | None = None) -> Item:
    item = Item(item_type="short", stem="?", setting=setting)
    session.add(item)
    await session.flush()
    return item


async def _events(session: AsyncSession, learner: Learner) -> list[LearningEvent]:
    return list(
        (
            await session.scalars(
                select(LearningEvent)
                .where(LearningEvent.learner_id == learner.id)
                .order_by(LearningEvent.payload["observed_at"].astext)
            )
        ).all()
    )


async def test_an_observation_records_its_tier_and_the_factors_behind_its_credit(
    db_session: AsyncSession,
) -> None:
    learner, (kc,) = await _seed(db_session)
    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id,
            kc_weights={kc.id: 1.0},
            score=0.75,
            hints_used=1,
            item_type="mcq",
        ),
        now=T0,
    )
    (event,) = await _events(db_session, learner)
    assert event.payload["schema_version"] == 7
    recorded = event.payload["evidence"]
    assert recorded["tier"] == "measured"
    assert recorded["outcome"] == 0.75
    assert recorded["factors"] == {
        "production": 1.0,
        "assistance": 0.5,
        "delay": 1.0,
        "transfer": 1.0,
        "grader": 1.0,
        "independence": 1.0,
        "session_cap": 1.0,
    }
    assert event.payload["credit"] == 0.5


async def test_self_reported_and_seeded_evidence_carry_their_tier(
    db_session: AsyncSession,
) -> None:
    learner, (rated, placed, measured, linked) = await _seed(db_session, ("r", "p", "m", "l"))
    await mastery.record_observation(
        db_session,
        Observation(
            learner_id=learner.id,
            kc_weights={rated.id: 1.0},
            score=0.8,
            evidence_kind=EvidenceKind.SELF_REPORTED,
        ),
        now=T0,
    )
    await mastery.seed_prior(db_session, learner.id, placed.id, mastery.Estimate(ability=0.5))
    await mastery.record_observation(
        db_session,
        Observation(learner_id=learner.id, kc_weights={measured.id: 1.0}, score=1.0),
        now=T0,
    )
    await mastery.seed_transfer(
        db_session,
        learner.id,
        target_kc_id=linked.id,
        source_kc_id=measured.id,
        link_id=uuid.uuid4(),
        now=T0,
    )
    tiers = {
        (e.kc_id, e.event_type): evidence.tier_of(e.event_type, e.payload)
        for e in await _events(db_session, learner)
    }
    recorded = {
        (e.kc_id, e.event_type): e.payload["evidence"]["tier"]
        for e in await _events(db_session, learner)
    }
    assert recorded == {
        (rated.id, "self_report"): "self_reported",
        (placed.id, "placement_seed"): "self_reported",
        (measured.id, "observation"): "measured",
        (linked.id, "transfer_seed"): "inferred",
    }
    assert set(tiers.values()) == {
        evidence.Tier.SELF_REPORTED,
        evidence.Tier.MEASURED,
        evidence.Tier.INFERRED,
    }


async def test_the_sitting_cap_stops_cramming_from_buying_confidence(
    db_session: AsyncSession,
) -> None:
    """Three unaided answers in ten minutes: the third finds the cap spent and moves nothing."""
    learner, (kc,) = await _seed(db_session)
    rules = evidence.Rules(session_cap=2.0)
    states: list[LearnerKCState] = []
    for minutes in (0, 5, 10):
        (state,) = await mastery.record_observation(
            db_session,
            Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0),
            now=T0 + timedelta(minutes=minutes),
            rules=rules,
        )
        states.append(state)
    credits = [e.payload["credit"] for e in await _events(db_session, learner)]
    assert credits == [1.0, 1.0, 0.0]
    caps = [
        e.payload["evidence"]["factors"]["session_cap"] for e in await _events(db_session, learner)
    ]
    assert caps == [1.0, 1.0, 0.0]


async def test_the_cap_refills_in_a_new_sitting(db_session: AsyncSession) -> None:
    learner, (kc,) = await _seed(db_session)
    rules = evidence.Rules(session_cap=1.0)
    for at in (T0, T0 + timedelta(minutes=5), T0 + timedelta(hours=3)):
        await mastery.record_observation(
            db_session,
            Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0),
            now=at,
            rules=rules,
        )
    credits = [e.payload["credit"] for e in await _events(db_session, learner)]
    assert credits == [1.0, 0.0, 1.0]


async def test_the_cap_is_per_component(db_session: AsyncSession) -> None:
    learner, (a, b) = await _seed(db_session, ("a", "b"))
    rules = evidence.Rules(session_cap=1.0)
    for kc, minutes in ((a, 0), (b, 1)):
        await mastery.record_observation(
            db_session,
            Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0),
            now=T0 + timedelta(minutes=minutes),
            rules=rules,
        )
    assert [e.payload["credit"] for e in await _events(db_session, learner)] == [1.0, 1.0]


async def test_a_new_setting_counts_more_only_after_another_was_practised(
    db_session: AsyncSession,
) -> None:
    learner, (kc,) = await _seed(db_session)
    rules = evidence.Rules(new_setting_weight=1.5)
    abstract, money, money_again = (
        await _item(db_session),
        await _item(db_session, "money"),
        await _item(db_session, "money"),
    )
    for minutes, item in ((0, abstract), (60, money), (120, money_again)):
        await mastery.record_observation(
            db_session,
            Observation(
                learner_id=learner.id,
                kc_weights={kc.id: 1.0},
                score=1.0,
                item_id=item.id,
                setting=item.setting,
            ),
            now=T0 + timedelta(minutes=minutes),
            rules=rules,
        )
    factors = [
        e.payload["evidence"]["factors"]["transfer"] for e in await _events(db_session, learner)
    ]
    assert factors == [1.0, 1.5, 1.0]


async def test_a_guess_floor_changes_the_update_not_the_recorded_score(
    db_session: AsyncSession,
) -> None:
    learner, (kc,) = await _seed(db_session)
    await mastery.record_observation(
        db_session,
        Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=0.25, item_type="mcq"),
        now=T0,
        rules=evidence.Rules(guess_floor=0.25),
    )
    (event,) = await _events(db_session, learner)
    assert event.payload["score"] == 0.25
    assert event.payload["evidence"]["outcome"] == 0.0
    assert event.payload["posterior_ability"] < 0.0


async def test_the_delay_factor_reads_the_gap_since_the_last_measurement(
    db_session: AsyncSession,
) -> None:
    learner, (kc,) = await _seed(db_session)
    rules = evidence.Rules(delay_floor=0.0)
    for days in (0.0, 3.5):
        await mastery.record_observation(
            db_session,
            Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=1.0),
            now=T0 + timedelta(days=days),
            rules=rules,
        )
    delays = [e.payload["evidence"]["factors"]["delay"] for e in await _events(db_session, learner)]
    assert delays == [1.0, pytest.approx(0.5)]
