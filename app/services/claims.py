"""Recording what a learner says about how they learn (W4).

Every way of saying it — a choice, a scale, a ranking, their own words — arrives here as
``claims.Claim`` values and is stored as one ``stated_claim`` event each. The profile reads them
as starting guesses (``profile_estimators._stated_claims``); nothing else does.

Free text is mapped to claims by the ``FAST`` model and only the claims are kept: the text is
never stored and never reaches another prompt. It is refused while memory is paused, since the
profile does not read what the learner types then (O07).
"""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import claims as stated
from app.learning.evidence import Tier
from app.learning.mastery import EVENT_SCHEMA_VERSION
from app.llm import ChatMessage, ChatRole, LLMClient, ModelRole
from app.llm.attribution import metered
from app.models.learner import Learner
from app.models.learning import LearningEvent

_TEXT_SYSTEM_PROMPT = (
    "A learner described how they like to learn. Map what they said to claims, and only "
    "what they actually said. Two kinds exist. (1) Which question formats help them "
    'remember: target one of "mcq" (multiple choice), "cloze" (fill a gap in a passage), '
    '"fill_blank" (fill in a blank), "short" (short written answer), "long" (long written '
    'answer); mean 0.0-1.0, how much it helps (0.5 = no view). (2) "steering": how much they '
    "want the tutor to take the lead rather than follow theirs; no target; mean 0.0-1.0 (1 = "
    'tutor leads). Respond with ONLY a JSON object {"claims": [{"dimension": '
    '"format_beliefs"|"steering", "target": <format or null>, "mean": <0.0-1.0>}]} and '
    "nothing else. If they said nothing that maps, return an empty list."
)


class ClaimsPaused(Exception):
    """Free text while memory is paused: the profile may not read what they type (O07)."""


def record(session: AsyncSession, learner_id: uuid.UUID, claims: Sequence[stated.Claim]) -> None:
    """Add one event per claim to the session. The caller commits.

    Stamped with the wall clock, not the transaction's: the latest claim per target is the one
    that counts, and two said in one transaction would otherwise tie.
    """
    at = datetime.now(UTC).replace(tzinfo=None)
    for claim in claims:
        session.add(
            LearningEvent(
                learner_id=learner_id,
                created_at=at,
                event_type=stated.STATED_CLAIM_EVENT,
                payload={
                    "dimension": claim.dimension,
                    "target": claim.target,
                    "mean": claim.mean,
                    "via": claim.via,
                    "schema_version": EVENT_SCHEMA_VERSION,
                    "evidence": {"tier": Tier.SELF_REPORTED.value},
                },
            )
        )


def _parse(content: str) -> list[stated.Claim]:
    try:
        start, end = content.find("{"), content.rfind("}")
        raw = json.loads(content[start : end + 1])["claims"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    claims: list[stated.Claim] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        dimension, target = entry.get("dimension"), entry.get("target")
        if dimension not in (stated.FORMAT, stated.STEERING):
            continue
        if not (target is None or isinstance(target, str)):
            continue
        try:
            mean = max(0.0, min(1.0, float(entry["mean"])))
            claims.append(stated.Claim(dimension, target, mean, "text"))
        except (KeyError, TypeError, ValueError):
            continue  # a claim no belief covers is dropped, not guessed at
    return claims


@metered("stated_claims", learner="learner_id")
async def from_text(
    session: AsyncSession, learner_id: uuid.UUID, text: str, llm: LLMClient
) -> list[stated.Claim]:
    """The claims in what the learner wrote. Raises ``ClaimsPaused`` while memory is paused."""
    remembering = await session.scalar(
        select(Learner.remember_conversations).where(Learner.id == learner_id)
    )
    if not remembering:
        raise ClaimsPaused
    completion = await llm.complete(
        ModelRole.FAST,
        [ChatMessage(role=ChatRole.USER, content=text[: stated.CLAIM_TEXT_MAX_CHARS])],
        system=_TEXT_SYSTEM_PROMPT,
        max_tokens=256,
        json_output=True,
    )
    return _parse(completion.content)
