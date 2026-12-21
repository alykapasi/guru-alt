"""Photos sent as answers (W8): taken in, marked once, seen by nobody else, removable.

A photo is decoded and written again before it is kept, which drops where and with what it was
taken along with everything else hidden in the file, and bounds its size. Each has its own key
in the object store, never shared, so removing one is just deleting its key.
"""

import asyncio
import contextlib
import hashlib
import io
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import structlog
from PIL import Image, ImageOps
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning.grading import InvalidResponse
from app.models.assessment import Item, ItemType
from app.models.attempt_photo import AttemptPhoto
from app.models.erasure import ErasureKind
from app.services import retention
from app.storage.base import BlobStore

log = structlog.get_logger(__name__)

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PIXELS = {"JPEG": 170_000_000, "PNG": 50_000_000, "WEBP": 50_000_000}
"""A file claiming more is refused before it is decoded. A JPEG can be read at reduced size, so
a phone's largest photos fit; the others have to be unpacked whole."""
MAX_SIDE = 1568
"""Longest side kept: what a vision model reads without shrinking the picture itself."""
MIN_SIDE = 200


class PhotoRejected(InvalidResponse):
    """The file cannot be used, for a reason the learner can act on."""


class PhotoAlreadyMarked(PhotoRejected):
    """The same picture was already marked, or was removed after it was."""


def prepare(data: bytes) -> bytes:
    """``data`` as a clean JPEG: upright, at most ``MAX_SIDE``, and nothing but the picture."""
    try:
        with Image.open(io.BytesIO(data), formats=tuple(MAX_PIXELS)) as opened:
            if opened.width * opened.height > MAX_PIXELS[opened.format or "PNG"]:
                raise PhotoRejected("That photo is too large. Try a smaller one.")
            if min(opened.size) < MIN_SIDE:
                raise PhotoRejected("That photo is too small to judge.")
            opened.thumbnail((MAX_SIDE, MAX_SIDE))
            upright = ImageOps.exif_transpose(opened).convert("RGBA")
    except PhotoRejected:
        raise
    except Exception as exc:  # Pillow raises many kinds for a broken or hostile file
        raise PhotoRejected("That file isn't a photo Guru can read. Use JPEG or PNG.") from exc
    # Drawn onto a new image, which has no metadata to carry over.
    clean = Image.new("RGB", upright.size, "white")
    clean.paste(upright, mask=upright.getchannel("A"))
    out = io.BytesIO()
    clean.save(out, "JPEG", quality=85)
    return out.getvalue()


async def add(
    session: AsyncSession, blobstore: BlobStore, *, learner_id: uuid.UUID, item: Item, data: bytes
) -> AttemptPhoto:
    """Keep a photo for the attempt at ``item``. The same unmarked photo sent again is the one
    already kept; one that was marked is refused."""
    if ItemType(item.item_type) is not ItemType.PERFORMANCE:
        raise PhotoRejected("This question isn't answered with a photo.")
    item_id = item.id
    clean = await asyncio.to_thread(prepare, data)
    sha = hashlib.sha256(clean).hexdigest()
    kept = await _same(session, learner_id, sha)
    if kept is not None and kept.blob_key is not None:
        kept.item_id = item_id
        await session.commit()
        return kept

    photo_id = kept.id if kept is not None else uuid.uuid4()
    key = f"attempt-photos/{photo_id}/{uuid.uuid4().hex}"
    await blobstore.put(key, clean, content_type="image/jpeg")
    try:
        if kept is None:
            kept = AttemptPhoto(id=photo_id, learner_id=learner_id, sha256=sha)
            session.add(kept)
        kept.item_id, kept.blob_key, kept.removed_at = item_id, key, None
        await session.commit()
    except BaseException as exc:
        await session.rollback()
        with contextlib.suppress(Exception):
            await blobstore.delete(key)
        if isinstance(exc, IntegrityError):  # the same photo, sent twice at once
            kept = await _same(session, learner_id, sha)
            if kept is not None and kept.blob_key is not None:
                return kept
        raise
    return kept


async def _same(session: AsyncSession, learner_id: uuid.UUID, sha: str) -> AttemptPhoto | None:
    found = await session.scalar(
        select(AttemptPhoto)
        .where(AttemptPhoto.learner_id == learner_id, AttemptPhoto.sha256 == sha)
        .execution_options(populate_existing=True)
    )
    if found is not None and found.attempt_id is not None:
        raise PhotoAlreadyMarked(
            "You've already had that photo marked. Take a new one of your next try."
        )
    return found


async def listing(session: AsyncSession, learner_id: uuid.UUID) -> list[AttemptPhoto]:
    """The photos still kept, newest first."""
    return list(
        await session.scalars(
            select(AttemptPhoto)
            .where(AttemptPhoto.learner_id == learner_id, AttemptPhoto.blob_key.is_not(None))
            .order_by(AttemptPhoto.created_at.desc(), AttemptPhoto.id)
        )
    )


async def get_for(
    session: AsyncSession, photo_id: uuid.UUID, learner_id: uuid.UUID
) -> AttemptPhoto | None:
    photo = await session.get(AttemptPhoto, photo_id, populate_existing=True)
    if photo is None or photo.learner_id != learner_id or photo.blob_key is None:
        return None
    return photo


async def unmarked(
    session: AsyncSession, learner_id: uuid.UUID, photo_ids: Sequence[uuid.UUID]
) -> list[AttemptPhoto]:
    """These photos, in the order asked for, or ``PhotoRejected`` if any cannot be marked."""
    found = {
        p.id: p
        for p in await session.scalars(
            select(AttemptPhoto)
            .where(AttemptPhoto.id.in_(photo_ids), AttemptPhoto.learner_id == learner_id)
            .execution_options(populate_existing=True)
        )
    }
    photos = [found[i] for i in dict.fromkeys(photo_ids) if i in found]
    if len(photos) != len(set(photo_ids)) or any(p.blob_key is None for p in photos):
        raise PhotoRejected("One of those photos is no longer there. Add it again.")
    if any(p.attempt_id is not None for p in photos):
        raise PhotoAlreadyMarked("One of those photos was already marked.")
    return photos


async def claim(
    session: AsyncSession,
    learner_id: uuid.UUID,
    photo_ids: Sequence[uuid.UUID],
    attempt_id: uuid.UUID,
) -> None:
    """Tie the photos to the attempt being recorded, in its transaction. Two attempts marked at
    once cannot both have one: the second finds it taken. A double-sent attempt shares its id,
    and the event log's own index decides that tie."""
    taken = (
        await session.scalars(
            update(AttemptPhoto)
            .where(
                AttemptPhoto.id.in_(photo_ids),
                AttemptPhoto.learner_id == learner_id,
                or_(AttemptPhoto.attempt_id.is_(None), AttemptPhoto.attempt_id == attempt_id),
            )
            .values(attempt_id=attempt_id)
            .returning(AttemptPhoto.id)
        )
    ).all()
    if len(taken) != len(set(photo_ids)):
        raise PhotoAlreadyMarked("One of those photos was already marked.")


async def remove(session: AsyncSession, blobstore: BlobStore, photo: AttemptPhoto) -> None:
    """Delete the picture. What it was marked as stays, like any other answer's grade, and so
    does its fingerprint, which is how the same photo is recognised if it comes back."""
    key = photo.blob_key
    photo.blob_key, photo.removed_at = None, datetime.now(UTC)
    await session.commit()
    if key is None:
        return
    try:
        await blobstore.delete(key)
    except Exception:
        log.warning("attempt_photos.blob_not_deleted", exc_info=True)
        await retention.queue_erasure(session, ErasureKind.BLOB, key, "refused at photo removal")
