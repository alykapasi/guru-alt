"""Dashboard analytics: on-demand mastery rollups + the activity (streak/momentum) summary.

Mirrors the ``lesson_plan.py``/``mastery.py`` split — ``app.learning.activity`` holds the
pure streak/momentum policy; this module is the I/O around it plus the mastery-rollup
plumbing over ``app.learning.mastery``'s already-tested tracer functions.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import mastery
from app.learning import rollup as rollups
from app.learning.activity import momentum_trend, streak_days
from app.learning.rollup import KCStatus
from app.learning.tracer import Estimate
from app.learning.understanding import State
from app.models.knowledge import KC, Topic
from app.models.learning import LearningEvent
from app.schemas.analytics import ActivityRead, KCMasteryRead, SubjectMasteryRead, TopicMasteryRead

_NO_EVIDENCE = mastery.KCEvidence(
    kc_id=uuid.UUID(int=0),
    attempts=0,
    distinct_items=0,
    unassisted_items=0,
    unassisted_attempts=0,
    unassisted_span_days=None,
    self_reported_attempts=0,
)


def _ev(evidence: dict[uuid.UUID, mastery.KCEvidence], kc_id: uuid.UUID) -> mastery.KCEvidence:
    """A KC nobody has attempted has no row, which is not the same as a zeroed one — but it
    reads the same here, and the caller already distinguishes the two through ``assessed``."""
    return evidence.get(kc_id, _NO_EVIDENCE)


async def subject_mastery(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> SubjectMasteryRead:
    """Subject → topic → KC mastery, drill-down shaped (TECHNICAL_DESIGN §7.4's target UX:
    "Calculus 62% (wide)" down into "Integrals 40%, integration-by-parts weakest")."""
    now = datetime.now(UTC)
    # Four queries for the whole drill-down, whatever its size (S62). It used to run one per
    # topic for its KCs and one per KC for the estimate, and then the topic rollup re-read
    # both — a subject of eight topics with eight components each cost 147 round trips to
    # produce a page whose content is three joins.
    rows = (
        await session.execute(
            select(Topic, KC)
            .join(KC, KC.topic_id == Topic.id)
            .where(Topic.subject_id == subject_id)
            .order_by(Topic.name, KC.name)
        )
    ).all()
    reads = await kc_reads(session, learner_id, [kc for _, kc in rows], now=now)

    by_topic: dict[uuid.UUID, tuple[Topic, list[KC]]] = {}
    for topic, kc in rows:
        by_topic.setdefault(topic.id, (topic, []))[1].append(kc)

    topic_reads: list[TopicMasteryRead] = []
    topic_rollups: list[rollups.Rollup] = []
    for topic, kcs in by_topic.values():
        found = [reads[kc.id] for kc in kcs]
        # The same aggregation mastery.rollup_topic performs (equal coverage weight per KC),
        # over standings already in hand rather than re-read one row at a time.
        topic_rollup = rollups.components(
            [(Estimate(ability=r.ability, uncertainty=r.uncertainty), r.status) for r in found]
        )
        topic_reads.append(
            TopicMasteryRead(
                topic_id=topic.id,
                topic_name=topic.name,
                ability=topic_rollup.estimate.ability,
                uncertainty=topic_rollup.estimate.uncertainty,
                # Every component, not the average: a strong one must not hide a gap (W5).
                mastered=topic_rollup.all_mastered,
                assessed_kcs=sum(1 for kc in found if kc.assessed),
                total_kcs=topic_rollup.total,
                coverage=topic_rollup.coverage,
                status_counts=topic_rollup.counts,
                kcs=found,
            )
        )
        topic_rollups.append(topic_rollup)

    subject_rollup = rollups.nodes(topic_rollups)
    return SubjectMasteryRead(
        subject_id=subject_id,
        ability=subject_rollup.estimate.ability,
        uncertainty=subject_rollup.estimate.uncertainty,
        mastered=subject_rollup.all_mastered,
        assessed_kcs=sum(t.assessed_kcs for t in topic_reads),
        total_kcs=subject_rollup.total,
        coverage=subject_rollup.coverage,
        status_counts=subject_rollup.counts,
        topics=topic_reads,
    )


async def kc_reads(
    session: AsyncSession, learner_id: uuid.UUID, kcs: Sequence[KC], *, now: datetime
) -> dict[uuid.UUID, KCMasteryRead]:
    """Where each component stands and what that rests on, in a fixed number of queries."""
    kc_ids = [kc.id for kc in kcs]
    # One query for every component's state row. Ability evidence, not merely a row: a
    # flashcard-only component has a state row so its FSRS card has somewhere to live, and
    # ``last_seen_at`` is exactly "when we last had ability evidence" (S56) — so it is the
    # honest test for whether to show a number at all.
    standings = await mastery.kc_standings(session, learner_id, kc_ids, now=now)
    # Grouped for the whole set rather than per KC: what the estimate rests on is read on
    # exactly the page that shows the estimate.
    evidence = await mastery.kc_evidence(session, learner_id, kc_ids)
    lapsed = await mastery.lapsed(session, learner_id, standings.values())
    min_days = get_settings().retention_min_days
    return {
        kc.id: _kc_read(
            kc,
            standings[kc.id],
            mastery.stand(standings[kc.id], evidence.get(kc.id), lapsed=kc.id in lapsed, now=now),
            _ev(evidence, kc.id),
            min_days,
        )
        for kc in kcs
    }


def _kc_read(
    kc: KC,
    standing: mastery.KCStanding,
    stand: mastery.Stand,
    found: mastery.KCEvidence,
    retention_min_days: float,
) -> KCMasteryRead:
    status = stand.status
    inferred = standing.inferred_at is not None
    return KCMasteryRead(
        kc_id=kc.id,
        kc_name=kc.name,
        ability=standing.current.ability,
        uncertainty=standing.current.uncertainty,
        mastered=status is KCStatus.MASTERED,
        assessed=standing.measured_at is not None,
        distinct_items=found.distinct_items,
        unassisted_items=found.unassisted_items,
        self_reported_attempts=found.self_reported_attempts,
        retention_shown=found.retention_shown(min_days=retention_min_days),
        transfer_shown=found.transfer_shown,
        transfer_setting=found.transfer_setting,
        status=status,
        status_reason=stand.reason,
        state=stand.reading.state,
        basis=stand.reading.basis,
        band_low=stand.reading.band_low,
        band_high=stand.reading.band_high,
        check_due=stand.reading.state is State.SOLID and not standing.ready,
        achieved_at=standing.achieved_at,
        stakes=standing.stakes,
        combined_ability=standing.combined.ability if inferred else None,
        combined_uncertainty=standing.combined.uncertainty if inferred else None,
        inferred_weight=standing.inferred_weight,
    )


async def get_activity(session: AsyncSession, learner_id: uuid.UUID) -> ActivityRead:
    """Streak (consecutive practice days) + momentum (7d-vs-prior-7d observation volume),
    both derived from the raw ``learning_events`` log — no new tables.

    ``LearningEvent.created_at`` is a naive ``TIMESTAMP`` (unlike ``LearnerKCState``'s explicit
    ``DateTime(timezone=True)`` fields) — the server writes it via Postgres's ``now()``, which is
    UTC in this deployment, so comparisons here strip tzinfo rather than attach it.
    """
    now = datetime.now(UTC)
    today = now.date()
    naive_now = now.replace(tzinfo=None)
    lookback_start = naive_now - timedelta(days=90)
    last_7d_start = naive_now - timedelta(days=7)
    prior_7d_start = naive_now - timedelta(days=14)
    # One answer fans out into a row per tagged KC. Count the attempt, not the evidence, or
    # momentum would reward broad KC tagging over learner effort. Rows written before
    # attempt_id existed have none and each stand alone. An attempt's rows share one
    # transaction's clock, so counting distinct attempts per day and summing is exact.
    #
    # Aggregated here rather than in Python (S62): one row per day of the 90-day window, not
    # one per event in it.
    attempt = func.coalesce(LearningEvent.attempt_id, LearningEvent.id)
    day = func.date_trunc("day", LearningEvent.created_at)
    rows = (
        await session.execute(
            select(
                day,
                func.count(distinct(attempt)).filter(LearningEvent.created_at >= last_7d_start),
                func.count(distinct(attempt)).filter(
                    LearningEvent.created_at >= prior_7d_start,
                    LearningEvent.created_at < last_7d_start,
                ),
            )
            .where(
                LearningEvent.learner_id == learner_id,
                # Both kinds: streak and momentum measure effort, not evidence.
                LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
                LearningEvent.created_at >= lookback_start,
            )
            .group_by(day)
        )
    ).all()
    active_days = {d.date() for d, _, _ in rows}
    observations_last_7d = sum(int(n or 0) for _, n, _ in rows)
    observations_prior_7d = sum(int(n or 0) for _, _, n in rows)

    return ActivityRead(
        streak_days=streak_days(active_days, today),
        observations_last_7d=observations_last_7d,
        observations_prior_7d=observations_prior_7d,
        momentum=momentum_trend(observations_last_7d, observations_prior_7d),
    )
