"""Does the object store still hold what the database says it does? (S60)

The database dump does not contain the uploaded bytes. Blobs live in the object store and are
shared by content hash (S77), so a restore that brings back the database and not the bucket
produces something worse than an obvious failure: every `Source` row is present, the library
looks intact, and the bytes behind each one are gone — and because they were content-addressed
and de-duplicated, they cannot be re-derived from anything else in the backup.

That makes "is the restore valid?" a question with a concrete answer, and this is it: walk
every referenced key and ask the store whether it is there. It is the check to run *after* a
restore and before letting learners back in, and on a schedule to catch a bucket lifecycle rule
quietly expiring objects the database still points at.

The reverse direction — objects nothing references — is deliberately not here. Those are a
cleanup question, not a correctness one, and deleting them safely is the orphan reconciliation
S61 owns.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel
from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.attempt_photo import AttemptPhoto
from app.models.source import Source
from app.storage.base import BlobStore


class MissingBlob(BaseModel):
    """A source, or an attempt photo (W8), whose bytes are not in the store."""

    source_id: uuid.UUID
    learner_id: uuid.UUID | None
    origin: str
    blob_key: str


class UnreadableBlob(BaseModel):
    """A key the store would not answer for. Not missing — *unknown*."""

    source_id: uuid.UUID
    learner_id: uuid.UUID | None
    origin: str
    blob_key: str
    error: str


class IntegrityReport(BaseModel):
    """What the walk found — and what it could not find out."""

    checked: int
    missing: list[MissingBlob]
    unreadable: list[UnreadableBlob] = []

    @property
    def intact(self) -> bool:
        """Every referenced blob was asked about *and* answered for.

        An unanswered key counts against this. The command exists to license letting learners
        back in after a restore, and a walk that could not read part of the bucket has not
        established that — "we did not find a problem" is not "there is no problem".
        """
        return not self.missing and not self.unreadable


async def check(
    session: AsyncSession, store: BlobStore, *, limit: int | None = None
) -> IntegrityReport:
    """Verify every blob the database references is present in ``store``.

    Sources with no ``blob_key`` are skipped rather than reported: a URL source that was
    fetched and parsed has no stored object by design, and reporting those as missing would
    bury the real failures under rows that are working correctly.

    A store that *errors* on a key is a third answer, and it gets its own list. Calling it
    present passes a restore nobody verified; calling it missing raises a data-loss alarm over
    a network blip; and letting it propagate — which is what this used to do — abandons the
    walk at the first bad key, so the one command whose whole job is to produce a verdict
    produces none, and produces none again on the next run.
    """
    statement = union_all(
        select(
            Source.id,
            Source.learner_id,
            Source.origin.label("origin"),
            Source.blob_key,
            Source.created_at,
        ).where(Source.blob_key.is_not(None)),
        select(
            AttemptPhoto.id,
            AttemptPhoto.learner_id,
            literal("attempt photo"),
            AttemptPhoto.blob_key,
            AttemptPhoto.created_at,
        ).where(AttemptPhoto.blob_key.is_not(None)),
    ).order_by("created_at")
    if limit is not None:
        statement = statement.limit(limit)

    missing: list[MissingBlob] = []
    unreadable: list[UnreadableBlob] = []
    checked = 0
    for source in (await session.execute(statement)).all():
        key = source.blob_key
        if not key:
            continue
        checked += 1
        try:
            present = await store.exists(key)
        except Exception as exc:
            unreadable.append(
                UnreadableBlob(
                    source_id=source.id,
                    learner_id=source.learner_id,
                    origin=source.origin,
                    blob_key=key,
                    error=f"{type(exc).__name__}: {exc}"[:500],
                )
            )
            continue
        if not present:
            missing.append(
                MissingBlob(
                    source_id=source.id,
                    learner_id=source.learner_id,
                    origin=source.origin,
                    blob_key=key,
                )
            )
    return IntegrityReport(checked=checked, missing=missing, unreadable=unreadable)
