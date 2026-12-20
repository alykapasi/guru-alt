"""Golden numbers for evidence weighting, captured before W2 moved it into one module.

W2 changed where every weight is computed and promised the numbers would not move at the
default settings. These values were recorded from the code as it stood on main before that
change (b4daef6); any later difference is a behaviour change, not a refactor. Exact equality on
purpose: a tolerance would hide the drift this file exists to catch.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import mastery
from app.learning.format_retention import Attempt, delayed_updates
from app.learning.mastery import Observation
from app.models.knowledge import KC, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent

T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

# (days after T0, kc weights by slug, score, per-slug scores, difficulty, hints, repeats, taught)
SEQUENCE: list[
    tuple[float, dict[str, float], float, dict[str, float] | None, float, int, int, bool]
] = [
    (0.0, {"a": 2.0, "b": 1.0}, 0.7, None, 0.0, 1, 0, False),
    (0.01, {"a": 1.0}, 1.0, None, 0.5, 0, 2, True),
    (1.5, {"a": 1.0, "b": 1.0}, 0.6, {"a": 1.0, "b": 0.2}, -0.3, 2, 1, False),
    (9.0, {"b": 1.0}, 0.0, None, 1.0, 0, 0, True),
    (30.0, {"a": 3.0, "b": 1.0}, 1.0, None, 0.2, 0, 0, False),
]

TRACER_GOLDEN: list[tuple[str, float, float, float, float]] = [
    ("a", 0.125, 0.25, 0.27468651745071954, 0.9179131016911921),
    ("a", 0.3333333333333333, 0.3333333333333333, 0.23580598482920812, 0.9273752587654543),
    ("a", 0.3333333333333333, 0.5, 0.06153846153846153, 0.9607689228305228),
    ("a", 0.75, 1.0, 0.5563782117921049, 0.8833478280582568),
    ("b", 0.125, 0.25, -0.012737770037645889, 0.9676331226969345),
    ("b", 0.16666666666666666, 0.5, 0.03199999999999999, 0.9797958971132712),
    ("b", 0.25, 1.0, -0.10378506703945206, 0.9030846338608891),
    ("b", 1.0, 1.0, -0.22717957079442416, 0.8971218180619684),
    ("state:a", 0.5563782117921049, 0.8833478280582568, 0.0, 0.0),
    ("state:b", -0.10378506703945206, 0.9030846338608891, 0.0, 0.0),
]

FORMAT_GOLDEN: list[tuple[str, float, float]] = [
    ("cloze", 1.0, 0.03428571428571429),
    ("fill_blank", 1.0, 0.011428571428571429),
    ("long", 0.9, 0.125),
    ("mcq", 1.0, 0.03428571428571429),
    ("short", 1.0, 0.03428571428571429),
    ("mcq", 0.10000000000000003, 1.0),
    ("cloze", 0.9, 0.11785714285714288),
    ("short", 0.9, 0.03928571428571429),
]


async def test_tracer_output_is_unchanged_at_the_default_settings(
    db_session: AsyncSession,
) -> None:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    db_session.add_all([learner, subject])
    await db_session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    db_session.add(topic)
    await db_session.flush()
    kcs = {slug: KC(topic_id=topic.id, slug=slug, name=slug) for slug in ("a", "b")}
    db_session.add_all(kcs.values())
    await db_session.flush()
    slug_of = {kc.id: slug for slug, kc in kcs.items()}

    for days, weights, score, kc_scores, difficulty, hints, repeats, taught in SEQUENCE:
        await mastery.record_observation(
            db_session,
            Observation(
                learner_id=learner.id,
                kc_weights={kcs[s].id: w for s, w in weights.items()},
                score=score,
                kc_scores={kcs[s].id: v for s, v in kc_scores.items()} if kc_scores else None,
                difficulty=difficulty,
                hints_used=hints,
                prior_attempts=repeats,
                taught_first=taught,
            ),
            now=T0 + timedelta(days=days),
        )

    events = (
        await db_session.scalars(
            select(LearningEvent)
            .where(LearningEvent.learner_id == learner.id)
            .order_by(LearningEvent.payload["observed_at"].astext, LearningEvent.kc_id)
        )
    ).all()
    observed = sorted(
        (
            slug_of[e.kc_id],
            e.payload["weight"] * e.payload["credit"],
            e.payload["credit"],
            e.payload["posterior_ability"],
            e.payload["posterior_uncertainty"],
        )
        for e in events
        if e.kc_id is not None
    )
    states = (
        await db_session.scalars(
            select(LearnerKCState).where(LearnerKCState.learner_id == learner.id)
        )
    ).all()
    observed += sorted(
        (f"state:{slug_of[s.kc_id]}", s.ability, s.uncertainty, 0.0, 0.0) for s in states
    )
    assert observed == TRACER_GOLDEN


def _attempt(kc: uuid.UUID, days: float, item_type: str, **kw: object) -> Attempt:
    fields: dict = {
        "attempt_id": uuid.uuid4(),
        "score": 0.8,
        "predicted": 0.5,
        "hints_used": 0,
        "prior_attempts": 0,
        "taught_first": False,
    }
    fields.update(kw)
    return Attempt(kc_id=kc, observed_at=T0 + timedelta(days=days), item_type=item_type, **fields)


def test_format_weights_are_unchanged_at_the_default_settings() -> None:
    kc, other = uuid.UUID(int=1), uuid.UUID(int=2)
    shared = uuid.UUID(int=99)
    attempts = [
        _attempt(kc, 0.0, "cloze", hints_used=1),
        _attempt(kc, 0.1, "mcq", prior_attempts=2),
        _attempt(kc, 0.2, "short", taught_first=True),
        _attempt(kc, 0.3, "fill_blank", hints_used=2, prior_attempts=1),
        _attempt(kc, 3.5, "mcq", score=1.0, predicted=0.4, attempt_id=shared),
        _attempt(other, 3.5, "mcq", score=1.0, predicted=0.6, attempt_id=shared),
        _attempt(other, 0.0, "long"),
        _attempt(kc, 12.0, "cloze", score=0.3, predicted=0.7),
        _attempt(kc, 12.5, "short", hints_used=1, taught_first=True),
        _attempt(kc, 13.6, "long", score=0.9, predicted=0.5),
    ]
    observed = [
        (u.item_type, u.outcome, u.weight)
        for u in delayed_updates(attempts, min_days=1.0, probe_days=7.0)
    ]
    assert observed == FORMAT_GOLDEN
