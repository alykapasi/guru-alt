"""v1 API routers."""

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    analytics,
    assessment,
    attempt_photos,
    auth,
    chat,
    concept_links,
    content,
    knowledge,
    lesson_plan,
    memory,
    notes,
    onboarding,
    ops,
    placement,
    preferences,
    profile,
    publications,
    retention,
    sources,
)

api_router = APIRouter()
api_router.include_router(ops.router)
api_router.include_router(admin.router)
api_router.include_router(auth.router)
api_router.include_router(knowledge.router)
api_router.include_router(chat.router)
api_router.include_router(assessment.router)
api_router.include_router(attempt_photos.router)
api_router.include_router(sources.router)
api_router.include_router(content.router)
api_router.include_router(placement.router)
api_router.include_router(profile.router)
api_router.include_router(lesson_plan.router)
api_router.include_router(memory.router)
api_router.include_router(notes.router)
api_router.include_router(analytics.router)
api_router.include_router(onboarding.router)
api_router.include_router(publications.router)
api_router.include_router(retention.router)
api_router.include_router(preferences.router)
api_router.include_router(concept_links.router)
