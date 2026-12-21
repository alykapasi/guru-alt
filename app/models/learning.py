"""Per-learner learning state and the immutable event log.

These tables are defined now so the schema is stable; the mastery estimator (Phase 3)
populates ``LearnerKCState``, and ``LearningEvent`` is the KC-tagged, replayable log
that later feeds the tracer, the learner profile, and (eventually) DKT.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class LearnerKCState(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Continuous mastery estimate for one (learner, KC) pair."""

    __tablename__ = "learner_kc_state"
    __table_args__ = (UniqueConstraint("learner_id", "kc_id"),)

    learner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("learners.id", ondelete="CASCADE"), index=True
    )
    kc_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kcs.id", ondelete="CASCADE"), index=True)
    ability: Mapped[float] = mapped_column(default=0.0)
    uncertainty: Mapped[float] = mapped_column(default=1.0)
    # Real UTC instants — the tracer does elapsed-time math (decay, FSRS) on these.
    # ``last_seen_at`` means "when we last had *ability* evidence", which since S56 is no
    # longer the same as "when this KC was last practised": a self-rated flashcard review
    # advances ``due_at`` and ``fsrs_card`` and deliberately leaves this alone, so a learner
    # who reviewed yesterday can still carry a month-old ``last_seen_at``. That is what makes
    # it the honest input to the decay math and to analytics' ``assessed`` flag, and the
    # wrong column to ask "did they show up" — the event log answers that.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, index=True
    )
    # Opaque serialized FSRS card (stability/difficulty/state) — see app.learning.scheduler.
    fsrs_card: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # When this component first met the achievement bar: a conservative estimate at or above
    # the bar, with retention demonstrated. Set once by `record_observation` and never
    # cleared — later evidence can lower the current estimate, and that is what the estimate
    # is for, but it cannot unmake a demonstration that happened. NULL on every row predating
    # this column; see migration 0058 for why that is not backfilled.
    achieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # A head start carried over an accepted concept link (S24): the component it came from,
    # when, and when a run of unaided passes here confirmed it. A state with `transferred_at`
    # set and `transfer_confirmed_at` NULL is *provisional* — see `mastery.is_provisional`.
    transferred_from_kc_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("kcs.id", ondelete="SET NULL"), default=None
    )
    transferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    transfer_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Evidence milestones (S62). Which components *could* owe a retention or transfer check,
    # so the checks read evidence only for those instead of every event the learner has.
    # Each is recorded from `kc_evidence` when an answer lands; the checks still decide from
    # the event log. Not to be confused with `transferred_at` above, which is the cross-subject
    # head start (S24).
    unaided_last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    retention_shown_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    setting_transfer_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # NULL until the milestones were computed for this row (every row before 0077, and any row
    # cleared on purpose); the next due read computes and stores them.
    evidence_marked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Inferred evidence (W3): what answers on the components that depend on this one suggest
    # about it. It moves this *combined* estimate only — `ability`/`uncertainty` above stay
    # measured-only, and they are what mastery reads, so inferred credit cannot reach a mastery
    # bar however much of it there is. NULL until something has been inferred: the combined
    # estimate is then the measured one. Measured answers update both.
    combined_ability: Mapped[float | None] = mapped_column(default=None)
    combined_uncertainty: Mapped[float | None] = mapped_column(default=None)
    inferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Running totals of evidence weight, for the cap on inferred weight
    # (`app.learning.propagation.allowed`).
    measured_weight: Mapped[float] = mapped_column(default=0.0, server_default=text("0"))
    inferred_weight: Mapped[float] = mapped_column(default=0.0, server_default=text("0"))


class LearningEvent(UUIDPrimaryKeyMixin, Base):
    """An immutable, KC-tagged record of one learner interaction.

    Append-only — no ``updated_at``. The ``payload`` shape grows as later phases add
    richer signals (score, latency, hints, …).
    """

    __tablename__ = "learning_events"
    # An ``attempt_id`` supplied by a caller is an idempotency key: a retried submission must
    # update mastery once, not once per retry. Uniqueness is per (learner, attempt, KC) because
    # one attempt legitimately writes one row per tagged KC. Partial, since ``attempt_id`` is
    # NULL on pre-migration rows and on non-attempt events, which are not deduplicated.
    __table_args__ = (
        Index(
            "uq_learning_events_learner_attempt_kc",
            "learner_id",
            "attempt_id",
            "kc_id",
            unique=True,
            postgresql_where=text("attempt_id IS NOT NULL"),
        ),
        # "has this learner answered this item, and when" — asked once per candidate item
        # every time practice picks a question (S14). The item id lives in the payload rather
        # than a column, so without an expression index the lookup is a scan of every
        # observation the learner has ever produced. Partial, because only observations
        # carry an item.
        # Both event types, because a self-rated attempt answers the same question (S56).
        Index(
            "ix_learning_events_learner_item",
            "learner_id",
            text("(payload ->> 'item_id')"),
            # Trailing, so "when did they last answer it" is read from the index (S62). Without
            # it the planner chose a backward walk of created_at that, for an item the learner
            # never answered, covered their whole history: 113 ms at a power user's size.
            "created_at",
            postgresql_where=text("event_type IN ('observation', 'self_report')"),
        ),
        # Whether a question was part of a test-out, asked on every graded answer (W5).
        Index(
            "ix_learning_events_test_out",
            "learner_id",
            postgresql_where=text("event_type = 'test_out'"),
        ),
    )

    learner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("learners.id", ondelete="CASCADE"), index=True
    )
    kc_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("kcs.id", ondelete="SET NULL"), index=True, default=None
    )
    event_type: Mapped[str] = mapped_column(index=True)
    # One graded answer fans out into one row per tagged KC — same score, latency, hints and
    # item, differing only in ``payload["weight"]``. ``attempt_id`` ties that fan-out back
    # together so anything measuring the *learner's action* (activity volume, latency, hints,
    # format effectiveness) counts it once, while each KC keeps its own evidence row.
    # NULL on rows written before the column existed, and on non-attempt events like
    # ``placement_seed``; treat such a row as its own attempt.
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(index=True, default=None)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
