"""Who the learner likes to take the lead, once Guru is fairly sure (W4, W9).

A belief, not a setting: it starts from what they said or chose in a first lesson and moves with
what they do. Until it settles nothing here changes how Guru behaves.
"""

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning.posterior import band
from app.models.profile import ProfileDimension

GURU_LEADS_MEAN = 0.7
LEARNER_LEADS_MEAN = 0.3
"""How far the belief must lean, once fairly sure, before Guru acts on it. Uncalibrated."""

Lead = Literal["guru", "learner"]

LEAD_INSTRUCTIONS: dict[Lead, str] = {
    "guru": (
        "This learner likes you to take the lead: say plainly what to do next rather than "
        "asking what they would like."
    ),
    "learner": (
        "This learner likes to take the lead: answer what they ask, and mention a next step at "
        "most once, as a suggestion they can ignore."
    ),
}


async def who_leads(session: AsyncSession, learner_id: uuid.UUID) -> Lead | None:
    """``None`` while the belief is unsettled, or settled in the middle."""
    row = await session.scalar(
        select(ProfileDimension).where(
            ProfileDimension.learner_id == learner_id, ProfileDimension.key == "steering"
        )
    )
    if row is None or band(row.uncertainty) != "fairly sure":
        return None
    if not isinstance(row.value, int | float):
        return None
    if row.value >= GURU_LEADS_MEAN:
        return "guru"
    return "learner" if row.value <= LEARNER_LEADS_MEAN else None
