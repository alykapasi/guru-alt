"""A subject's stakes level for one learner: what it is, why, and changing it (W5)."""

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import mastery
from app.learning.mastery_policy import STAKES_LABELS, Stakes, effective_stakes, parse_stakes
from app.models.knowledge import KC, Subject, Topic
from app.models.preference import LearnerPreference

Source = Literal["chosen", "inferred", "default"]


class StakesFloor(ValueError):
    """A safety-relevant subject cannot be set lower."""


@dataclass(frozen=True)
class SubjectStakes:
    level: Stakes
    source: Source
    locked: bool
    """Safety-relevant: no other level can be chosen."""

    @property
    def line(self) -> str:
        """The one line that confirms the level with the learner."""
        if self.locked:
            return (
                "This is safety-relevant, so Guru will ask for more proof before calling "
                "anything mastered."
            )
        return f"Guru is treating this as {STAKES_LABELS[self.level]}. You can change that."


async def read(session: AsyncSession, learner_id: uuid.UUID, subject: Subject) -> SubjectStakes:
    own = parse_stakes(subject.stakes)
    chosen = parse_stakes(
        await session.scalar(
            select(LearnerPreference.value).where(
                LearnerPreference.learner_id == learner_id,
                LearnerPreference.subject_id == subject.id,
                LearnerPreference.key == mastery.STAKES_KEY,
            )
        )
    )
    locked = own is Stakes.SAFETY
    source: Source = "default"
    if own is not None:
        source = "inferred"
    if chosen is not None and not locked:
        source = "chosen"
    return SubjectStakes(level=effective_stakes(own, chosen), source=source, locked=locked)


async def choose(
    session: AsyncSession, learner_id: uuid.UUID, subject: Subject, level: Stakes | None
) -> SubjectStakes:
    """Set the learner's own level for ``subject``, or clear it with ``None``, and re-read their
    components under the new rule. Achievements already recorded stay. Commits."""
    if (
        level is not None
        and level is not Stakes.SAFETY
        and parse_stakes(subject.stakes) is Stakes.SAFETY
    ):
        raise StakesFloor
    if level is None:
        await session.execute(
            delete(LearnerPreference).where(
                LearnerPreference.learner_id == learner_id,
                LearnerPreference.subject_id == subject.id,
                LearnerPreference.key == mastery.STAKES_KEY,
            )
        )
    else:
        await session.execute(
            pg_insert(LearnerPreference)
            .values(
                id=uuid.uuid4(),
                learner_id=learner_id,
                subject_id=subject.id,
                key=mastery.STAKES_KEY,
                value=level.value,
            )
            .on_conflict_do_update(
                index_elements=["learner_id", "subject_id", "key"],
                set_={"value": level.value, "updated_at": func.now()},
            )
        )
    kc_ids = (
        await session.scalars(
            select(KC.id).join(Topic, Topic.id == KC.topic_id).where(Topic.subject_id == subject.id)
        )
    ).all()
    await mastery.rejudge(session, learner_id, kc_ids)
    result = await read(session, learner_id, subject)
    await session.commit()
    return result
