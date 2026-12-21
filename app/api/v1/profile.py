"""The learner profile: view the current snapshot, refresh it, reset a dimension."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import CurrentLearner, LLMClientDep, SessionDep
from app.learning import claims as stated
from app.schemas.profile import (
    ChoiceStatement,
    ClaimRead,
    ProfileSnapshotRead,
    RankingStatement,
    ScaleStatement,
    StatedClaimsRead,
    Statement,
    to_read,
)
from app.services import claims as claims_svc
from app.services import profile as svc

router = APIRouter(tags=["profile"])


def _snapshot(dims, learner) -> ProfileSnapshotRead:
    # Paused memory marks the dimensions read from messages, which then wait (O07).
    paused = not learner.remember_conversations
    return ProfileSnapshotRead(dimensions=[to_read(d, memory_paused=paused) for d in dims])


@router.get("/profile", response_model=ProfileSnapshotRead)
async def get_profile(session: SessionDep, learner: CurrentLearner):
    return _snapshot(await svc.get_snapshot(session, learner.id), learner)


@router.post("/profile/refresh", response_model=ProfileSnapshotRead)
async def refresh_profile(
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
    force: Annotated[bool, Query()] = False,
):
    """Recompute the profile, skipping the work when no new evidence has arrived.

    ``force=true`` recomputes anyway — the cursor tracks the learner's evidence and cannot
    know the estimators reading it have changed.
    """
    return _snapshot(await svc.refresh_profile(session, learner.id, llm, force=force), learner)


@router.post("/profile/{key}/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_dimension(key: str, session: SessionDep, learner: CurrentLearner):
    try:
        await svc.reset_dimension(session, learner.id, key)
    except KeyError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown profile dimension: {key}") from err


@router.post(
    "/profile/claims", response_model=StatedClaimsRead, status_code=status.HTTP_201_CREATED
)
async def state_claims(
    statement: Statement, session: SessionDep, learner: CurrentLearner, llm: LLMClientDep
):
    """Record what the learner says about how they learn (W4), however they said it.

    Each claim seeds a profile belief at low weight; outcomes overrule it. A tolerance ("no
    videos") is a setting instead (``PUT /preferences/{key}``), and always wins.
    """
    try:
        match statement:
            case ChoiceStatement():
                claims = stated.from_choice(statement.dimension, statement.options)
            case ScaleStatement():
                claims = stated.from_scale(statement.dimension, statement.value, statement.target)
            case RankingStatement():
                claims = stated.from_ranking(statement.order)
            case _:
                claims = await claims_svc.from_text(session, learner.id, statement.text, llm)
    except stated.InvalidClaim as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
    except claims_svc.ClaimsPaused as err:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "memory is paused, so Guru is not reading what you type; choose instead",
        ) from err
    claims_svc.record(session, learner.id, claims)
    await session.commit()
    return StatedClaimsRead(
        claims=[
            ClaimRead(dimension=c.dimension, target=c.target, mean=c.mean, via=c.via)
            for c in claims
        ]
    )
