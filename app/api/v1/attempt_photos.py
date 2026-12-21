"""Photos sent as answers to hands-on tasks (W8): send one, look at them, remove one.

Marking happens where every answer is marked; these only hold the pictures. All of them are the
learner's alone.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AccountHolder, BlobStoreDep, CurrentLearner, SessionDep
from app.models.attempt_photo import AttemptPhoto
from app.schemas.assessment import AttemptPhotoRead
from app.services import assessment as assessment_svc
from app.services import attempt_photos as svc
from app.services import retention

router = APIRouter(tags=["attempt-photos"])


def _read(photo: AttemptPhoto) -> AttemptPhotoRead:
    return AttemptPhotoRead(
        id=photo.id,
        item_id=photo.item_id,
        marked=photo.attempt_id is not None,
        created_at=photo.created_at,
        file_path=retention.photo_path(photo.id),
    )


def _not_a_visitor(session: AsyncSession) -> None:
    """These are the learner's to add and remove, not an administrator's looking in."""
    if session.info.get("admin_actor_id"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the learner can change their photos")


@router.post(
    "/items/{item_id}/photos",
    response_model=AttemptPhotoRead,
    status_code=status.HTTP_201_CREATED,
)
async def add_photo(
    item_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
    blobstore: BlobStoreDep,
    file: Annotated[UploadFile, File()],
):
    """Add a photo to the attempt at this task. It is re-encoded, which removes its location and
    camera details. A photo that was already marked is refused: 409."""
    _not_a_visitor(session)
    item = await assessment_svc.get_item_for(session, item_id, learner_id=learner.id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    data = await file.read(svc.MAX_UPLOAD_BYTES + 1)
    if len(data) > svc.MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "That photo is over 20 MB.")
    try:
        photo = await svc.add(session, blobstore, learner_id=learner.id, item=item, data=data)
    except svc.PhotoAlreadyMarked as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except svc.PhotoRejected as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await session.refresh(photo)
    return _read(photo)


@router.get("/attempt-photos", response_model=list[AttemptPhotoRead])
async def list_photos(session: SessionDep, learner: CurrentLearner):
    """Every photo this learner has sent and not removed, newest first."""
    return [_read(p) for p in await svc.listing(session, learner.id)]


@router.get("/attempt-photos/{photo_id}/file")
async def photo_file(
    photo_id: uuid.UUID, session: SessionDep, learner: AccountHolder, blobstore: BlobStoreDep
) -> Response:
    """The picture as it is kept. Reachable while an account is waiting to be deleted, like
    every other file in the export."""
    photo = await svc.get_for(session, photo_id, learner.id)
    if photo is None or photo.blob_key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "photo not found")
    try:
        data = await blobstore.get(photo.blob_key)
    except Exception as exc:  # the bytes are gone from the store
        raise HTTPException(status.HTTP_404_NOT_FOUND, "photo not found") from exc
    return Response(
        data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"}
    )


@router.delete("/attempt-photos/{photo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_photo(
    photo_id: uuid.UUID, session: SessionDep, learner: CurrentLearner, blobstore: BlobStoreDep
) -> None:
    """Delete the picture. What it was marked as stays, like any other answer."""
    _not_a_visitor(session)
    photo = await svc.get_for(session, photo_id, learner.id)
    if photo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "photo not found")
    await svc.remove(session, blobstore, photo)
