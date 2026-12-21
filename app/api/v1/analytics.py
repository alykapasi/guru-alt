"""The stats dashboard's read-only endpoints: mastery rollups + the activity summary."""

import uuid

from fastapi import APIRouter

from app.api.deps import CurrentLearner, SessionDep
from app.schemas.analytics import ActivityRead, SubjectMasteryRead
from app.schemas.understanding import KCWhyRead, SubjectWebRead
from app.services import analytics as svc
from app.services import knowledge as knowledge_svc
from app.services import understanding as understanding_svc

router = APIRouter(tags=["analytics"])


@router.get("/subjects/{subject_id}/mastery", response_model=SubjectMasteryRead)
async def get_subject_mastery(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    await knowledge_svc.require_visible_subject(session, subject_id, learner.id)
    return await svc.subject_mastery(session, learner.id, subject_id)


@router.get("/subjects/{subject_id}/understanding", response_model=SubjectWebRead)
async def get_subject_web(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """The subject's ideas, how they depend on each other, and where each one stands (W10)."""
    await knowledge_svc.require_visible_subject(session, subject_id, learner.id)
    return await understanding_svc.subject_web(session, learner.id, subject_id)


@router.get("/kcs/{kc_id}/understanding", response_model=KCWhyRead)
async def get_kc_why(kc_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """Why one idea stands where it does, from stored evidence only (W10)."""
    _, kc = await knowledge_svc.require_visible_kc(session, kc_id, learner.id)
    return await understanding_svc.kc_why(session, learner.id, kc)


@router.get("/activity", response_model=ActivityRead)
async def get_activity(session: SessionDep, learner: CurrentLearner):
    return await svc.get_activity(session, learner.id)
