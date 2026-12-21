"""Seeding a new subject from the learner's own description of their background.

One fixed question (no LLM call to write it) and one LLM call mapping the free-text answer to
rough per-KC starting levels. Seeding only ever writes a KC that has no state yet (see
``mastery.seed_prior``), so re-running it never clobbers evidence. It is a stated prior and
nothing more: it raises where the starting probe looks first (``app.services.starting_point``),
and the probe's answers are what decide where to start.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import mastery
from app.learning.placement_inference import KCCandidate, infer_levels
from app.learning.tracer import Estimate
from app.llm import LLMClient
from app.llm.attribution import metered
from app.models.knowledge import Subject
from app.services import knowledge as knowledge_svc

BACKGROUND_QUESTION = (
    "Before we dive in, tell me a bit about your background with {subject}: what have you "
    "already studied, worked with, or feel comfortable with?"
)

MAX_CANDIDATES = 40
"""Cap on how many KCs go into the inference prompt — keeps it bounded for large subjects."""

_ESTIMATE_BY_LEVEL: dict[str, Estimate] = {
    "some": Estimate(ability=0.75, uncertainty=0.75),
    "strong": Estimate(ability=1.75, uncertainty=0.6),
}
"""Reasonable-but-arbitrary v1 placements on the logit scale; revisit once calibration data
exists. High uncertainty (vs. a real observation's) reflects that this is a soft signal."""


@dataclass
class PlacementResult:
    seeded: dict[uuid.UUID, Estimate] = field(default_factory=dict)


@metered("placement", learner="learner_id")
async def run_placement(
    session: AsyncSession,
    llm: LLMClient,
    *,
    learner_id: uuid.UUID,
    subject: Subject,
    background: str,
) -> PlacementResult:
    if not knowledge_svc.is_visible_to(subject, learner_id):
        raise PermissionError("subject not found")
    kcs = await knowledge_svc.list_kcs_for_subject(session, subject.id)
    if not kcs:
        return PlacementResult()

    candidates = [KCCandidate(id=kc.id, name=kc.name, description=kc.description) for kc in kcs]
    levels, _infer_usage = await infer_levels(llm, background, candidates[:MAX_CANDIDATES])

    inferred: dict[uuid.UUID, Estimate] = {
        level.kc_id: _ESTIMATE_BY_LEVEL[level.level] for level in levels
    }

    seeded: dict[uuid.UUID, Estimate] = {}
    for kc_id, estimate in inferred.items():
        if await mastery.seed_prior(session, learner_id, kc_id, estimate) is not None:
            seeded[kc_id] = estimate

    await session.commit()
    return PlacementResult(seeded=seeded)
