"""Serving a test-out: "test me on this" for one component (W5).

Asking again is how a run moves on: an unanswered question comes back, a passed one is followed
by the next, and a finished run is followed by a new one. The answers go through
``assessment.answer_item``, which records how each moved the run.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import difficulty, mastery, testing_out
from app.learning.testing_out import Step
from app.llm import LLMClient
from app.models.assessment import SELF_GRADABLE, Item, ItemType
from app.models.knowledge import KC
from app.services import assessment as assessment_svc
from app.services import session_runner

STRETCH = 1.0
"""How far above the learner's estimated level a test-out question aims, in logits. One is a
difficulty band: a pass there is worth more than a pass at practice level."""


class NothingToAsk(Exception):
    """No gradable question exists for the component and none could be made."""


class NotTestable(Exception):
    """The component is shown by doing it (W8), so there is no question that could test it."""


async def next_question(
    session: AsyncSession, llm: LLMClient, *, learner_id: uuid.UUID, kc: KC
) -> tuple[Step, Item]:
    """The question to answer now, starting a run if none is open. Commits."""
    if session_runner.is_performed(kc):
        raise NotTestable
    now = datetime.now(UTC)
    kc_id = kc.id
    latest = await testing_out.latest_for_kc(session, learner_id, kc_id)
    previous = latest if latest is not None and testing_out.is_open(latest, now) else None
    if previous is not None and previous.outcome is None:
        waiting = await assessment_svc.get_item_for(
            session, previous.item_id, learner_id=learner_id
        )
        if waiting is not None:
            return previous, waiting

    standing = (await mastery.kc_standings(session, learner_id, [kc_id]))[kc_id]
    item = await session_runner.item_for_kc(
        session,
        llm,
        learner_id=learner_id,
        kc=kc,
        preferred_type=ItemType.SHORT,
        target_difficulty=min(difficulty.DIFFICULTY_CEILING, standing.combined.ability + STRETCH),
    )
    if item is None or ItemType(item.item_type) in SELF_GRADABLE:
        raise NothingToAsk  # a self-rating is not evidence of ability (S56)
    step = Step(
        run_id=previous.run_id if previous else uuid.uuid4(),
        kc_id=kc_id,
        item_id=item.id,
        passes=previous.passes if previous else 0,
        outcome=None,
        at=datetime.now(UTC),
    )
    if not session.info.get("admin_actor_id"):  # an admin's look leaves no learner history
        testing_out.record(session, learner_id, step)
    await session.commit()
    await session.refresh(item, ["kc_links"])
    return step, item
