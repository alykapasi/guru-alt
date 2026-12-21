"""Photos a learner sent as evidence of a hands-on component (W8).

Not a ``Source``: a source is study material, turned into text, searched and quoted. This is an
answer, seen only by the grader and by the learner who took it.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class AttemptPhoto(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One photo, re-encoded on arrival so it carries no location or camera details."""

    __tablename__ = "attempt_photos"
    __table_args__ = (UniqueConstraint("learner_id", "sha256"),)

    learner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("learners.id", ondelete="CASCADE"), index=True
    )
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("items.id", ondelete="SET NULL"), default=None, index=True
    )
    # Of the re-encoded bytes, so the same picture is the same photo whatever its metadata says.
    sha256: Mapped[str]
    # NULL once the learner removed it. The row stays so the same photo cannot count twice.
    blob_key: Mapped[str | None] = mapped_column(default=None, index=True)
    # The attempt it was marked in. A photo is evidence of one attempt only.
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
