"""Notes: the durable, per-learner learning artifact (MASTERPLAN §4.9, Phase 8).

``Note.learner_authored_md`` is the exact learner-authored Markdown. Generated,
KC-tagged atoms remain independently in ``substrate`` with their provenance.
``authored_baseline`` records atom text already incorporated into a learner edit,
so later additions and conflicting generated rewrites stay surrounding content.
Every revision snapshots both sources; cached renders are disposable projections.
Distinct from shared ``ContentBlock`` and facts about the learner in ``Memory``.
"""

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

# Naive-UTC sentinel for "never distilled" — comparisons against the tz-naive
# LearningEvent/Message created_at columns must stay naive (see app/learning/activity.py).
WATERMARK_EPOCH = datetime(1970, 1, 1)


class Note(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One living note per (learner, topic).

    Catch-up distillation reads two independent activity streams (subject messages and KC
    outcome events), each with its own page limit, so each needs its **own** cursor. A single
    shared watermark advanced to the newest row across both streams, which silently skipped
    the tail of whichever stream its page had truncated.
    """

    __tablename__ = "notes"
    __table_args__ = (UniqueConstraint("learner_id", "topic_id"),)

    learner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("learners.id", ondelete="CASCADE"), index=True
    )
    topic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), index=True
    )
    learner_authored_md: Mapped[str | None] = mapped_column(Text, default=None)
    authored_baseline: Mapped[dict] = mapped_column(JSONB, default=dict)
    substrate: Mapped[list] = mapped_column(JSONB, default=list)
    messages_watermark: Mapped[datetime] = mapped_column(default=WATERMARK_EPOCH)
    events_watermark: Mapped[datetime] = mapped_column(default=WATERMARK_EPOCH)
    # Explicit learner format choice (outline|narrative|mnemonic|worked_examples);
    # NULL = auto (cascade: the learner's note_format setting (S02) -> learned note_format
    # dimension -> heuristic -> outline).
    format: Mapped[str | None] = mapped_column(default=None)
    revision_ordinal: Mapped[int] = mapped_column(default=0)


class NoteRevision(UUIDPrimaryKeyMixin, Base):
    """Append-only generated and authored snapshot. History is never rewritten."""

    __tablename__ = "note_revisions"
    __table_args__ = (UniqueConstraint("note_id", "ordinal"),)

    note_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notes.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column()
    learner_authored_md: Mapped[str | None] = mapped_column(Text, default=None)
    authored_baseline: Mapped[dict] = mapped_column(JSONB, default=dict)
    substrate: Mapped[list] = mapped_column(JSONB, default=list)
    cause: Mapped[str] = mapped_column()  # distill | learner_edit | restore
    # Exactly what the learner submitted, on a learner_edit revision. Absorb *reinterprets* an
    # edit into atoms through a model, so without this the words they actually typed were the
    # one version of their note that was never stored.
    learner_edit_md: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)


class NoteRender(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Cached projection of one revision into one format. Only current-revision renders kept.

    ``selection`` is which of the revision's atoms it was written from (W10): ``full``, or a
    fingerprint of the ones the focus view kept, so a view whose ideas moved is written again
    and one whose ideas did not is not.
    """

    __tablename__ = "note_renders"
    __table_args__ = (UniqueConstraint("note_id", "revision_ordinal", "format", "selection"),)

    note_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notes.id", ondelete="CASCADE"), index=True
    )
    revision_ordinal: Mapped[int] = mapped_column()
    format: Mapped[str] = mapped_column()
    selection: Mapped[str] = mapped_column(default="full", server_default="full")
    content_md: Mapped[str] = mapped_column(Text)
