"""Photos sent as answers (W8): cleaned on arrival, private, marked once, and removable."""

import io
import uuid
from collections.abc import Iterator

import pytest
from httpx import AsyncClient, Response
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_blob_store
from app.main import app
from app.models.assessment import Item, ItemType
from app.models.attempt_photo import AttemptPhoto
from app.models.erasure import PendingErasure
from app.models.learner import Learner
from app.services import attempt_photos as svc
from app.services import blob_integrity, retention
from app.storage import InMemoryBlobStore
from tests.conftest import sign_in

API = "/api/v1"


def picture(
    colour: str = "white", *, size: tuple[int, int] = (400, 300), kind: str = "JPEG", **save
) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, kind, **save)
    return out.getvalue()


@pytest.fixture
def store() -> Iterator[InMemoryBlobStore]:
    blobs = InMemoryBlobStore()
    app.dependency_overrides[get_blob_store] = lambda: blobs
    yield blobs
    app.dependency_overrides.pop(get_blob_store, None)


async def _task(session: AsyncSession, owner: Learner, item_type=ItemType.PERFORMANCE) -> Item:
    item = Item(item_type=item_type, stem="Poach an egg", owner_learner_id=owner.id)
    session.add(item)
    await session.commit()
    return item


async def _send(client: AsyncClient, item: Item, data: bytes) -> Response:
    return await client.post(
        f"{API}/items/{item.id}/photos", files={"file": ("egg.jpg", data, "image/jpeg")}
    )


# --- cleaning ----------------------------------------------------------------------------------


def test_where_and_with_what_it_was_taken_is_removed() -> None:
    exif = Image.Exif()
    exif[0x010F] = "SecretCamera"
    exif.get_ifd(0x8825)[2] = (51.0, 30.0, 0.0)
    sent = picture(exif=exif, comment=b"SecretComment")
    assert b"SecretCamera" in sent and b"SecretComment" in sent

    kept = svc.prepare(sent)

    assert b"Secret" not in kept
    with Image.open(io.BytesIO(kept)) as image:
        assert image.format == "JPEG"
        assert not image.getexif()
        assert "comment" not in image.info


def test_a_sideways_photo_is_turned_upright_before_its_note_is_dropped() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # shown rotated a quarter turn
    with Image.open(io.BytesIO(svc.prepare(picture(size=(400, 300), exif=exif)))) as image:
        assert image.size == (300, 400)


def test_a_large_photo_is_shrunk_and_a_transparent_one_gets_a_background() -> None:
    with Image.open(io.BytesIO(svc.prepare(picture(size=(4000, 3000))))) as image:
        assert max(image.size) == svc.MAX_SIDE
    out = io.BytesIO()
    Image.new("RGBA", (300, 300), (0, 0, 0, 0)).save(out, "PNG")
    with Image.open(io.BytesIO(svc.prepare(out.getvalue()))) as image:
        assert image.getpixel((5, 5)) == (255, 255, 255)


@pytest.mark.parametrize(
    "data",
    [b"", b"not a photo", picture()[:200], picture(size=(50, 400)), picture(kind="GIF")],
    ids=["empty", "text", "cut short", "tiny", "gif"],
)
def test_what_cannot_be_judged_is_refused(data: bytes) -> None:
    with pytest.raises(svc.PhotoRejected):
        svc.prepare(data)


def test_a_file_claiming_an_enormous_picture_is_refused_unopened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(svc.MAX_PIXELS, "PNG", 1000)
    with pytest.raises(svc.PhotoRejected, match="too large"):
        svc.prepare(picture(kind="PNG"))


# --- the endpoints -------------------------------------------------------------------------------


async def test_a_photo_is_kept_listed_seen_and_removed(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store
) -> None:
    item = await _task(db_session, api_learner)
    sent = (await _send(api_client, item, picture())).json()
    assert sent["marked"] is False
    assert sent["item_id"] == str(item.id)

    listed = (await api_client.get(f"{API}/attempt-photos")).json()
    assert [p["id"] for p in listed] == [sent["id"]]
    seen = await api_client.get(sent["file_path"])
    assert seen.headers["content-type"] == "image/jpeg"
    assert "private" in seen.headers["cache-control"]
    assert seen.content[:2] == b"\xff\xd8"

    assert (await api_client.delete(f"{API}/attempt-photos/{sent['id']}")).status_code == 204
    assert (await api_client.get(f"{API}/attempt-photos")).json() == []
    assert (await api_client.get(sent["file_path"])).status_code == 404
    assert store._store == {}


async def test_the_same_photo_twice_is_one_photo(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store
) -> None:
    item = await _task(db_session, api_learner)
    first = await _send(api_client, item, picture())
    second = await _send(api_client, item, picture())
    assert first.json()["id"] == second.json()["id"]
    assert len(store._store) == 1


async def test_a_marked_photo_cannot_be_sent_again_even_after_it_is_removed(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store
) -> None:
    item = await _task(db_session, api_learner)
    photo_id = uuid.UUID((await _send(api_client, item, picture())).json()["id"])
    await svc.claim(db_session, api_learner.id, [photo_id], uuid.uuid4())
    await db_session.commit()

    assert (await _send(api_client, item, picture())).status_code == 409
    await api_client.delete(f"{API}/attempt-photos/{photo_id}")
    assert (await _send(api_client, item, picture())).status_code == 409
    # Another learner's identical picture is theirs, and says nothing about anybody else's.
    other = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    db_session.add(other)
    await db_session.flush()
    theirs = await _task(db_session, other)
    await sign_in(api_client, db_session, other)
    assert (await _send(api_client, theirs, picture())).status_code == 201


async def test_an_unmarked_photo_removed_by_mistake_can_come_back(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store
) -> None:
    item = await _task(db_session, api_learner)
    sent = (await _send(api_client, item, picture())).json()
    await api_client.delete(f"{API}/attempt-photos/{sent['id']}")
    assert (await _send(api_client, item, picture())).status_code == 201
    assert (await api_client.get(sent["file_path"])).status_code == 200


async def test_what_is_not_a_photo_for_a_task_is_refused_in_words(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store, monkeypatch
) -> None:
    task = await _task(db_session, api_learner)
    question = await _task(db_session, api_learner, ItemType.SHORT)
    assert (await _send(api_client, question, picture())).status_code == 422
    refused = await _send(api_client, task, b"not a photo")
    assert refused.status_code == 422
    assert "JPEG or PNG" in refused.json()["detail"]
    monkeypatch.setattr(svc, "MAX_UPLOAD_BYTES", 100)
    assert (await _send(api_client, task, picture())).status_code == 413
    assert store._store == {}


async def test_another_learners_photo_does_not_exist(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, store
) -> None:
    sent = (await _send(api_client, await _task(db_session, api_learner), picture())).json()
    other = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    db_session.add(other)
    await db_session.commit()
    await sign_in(api_client, db_session, other)
    assert (await api_client.get(sent["file_path"])).status_code == 404
    assert (await api_client.delete(f"{API}/attempt-photos/{sent['id']}")).status_code == 404
    assert (await api_client.get(f"{API}/attempt-photos")).json() == []
    assert len(store._store) == 1


# --- leaving ---------------------------------------------------------------------------------------


async def _kept(session: AsyncSession, store: InMemoryBlobStore, data: bytes) -> AttemptPhoto:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    session.add(learner)
    await session.flush()
    item = await _task(session, learner)
    return await svc.add(session, store, learner_id=learner.id, item=item, data=data)


async def test_the_export_names_every_photo_and_erasure_takes_the_pictures(
    db_session: AsyncSession,
) -> None:
    store = InMemoryBlobStore()
    photo = await _kept(db_session, store, picture())
    learner_id = photo.learner_id

    exported = (await retention.export_learner(db_session, learner_id))["attempt_photos"]
    assert [p["file_path"] for p in exported] == [f"{API}/attempt-photos/{photo.id}/file"]

    await retention.erase_learner(db_session, store, None, learner_id)
    assert store._store == {}
    assert (await db_session.scalars(select(AttemptPhoto))).all() == []


class _Refusing(InMemoryBlobStore):
    async def delete(self, key: str) -> None:
        raise OSError("store is down")


async def test_a_picture_the_store_will_not_delete_is_retried_later(
    db_session: AsyncSession,
) -> None:
    store = _Refusing()
    photo = await _kept(db_session, store, picture())
    key = photo.blob_key
    await svc.remove(db_session, store, photo)
    assert await svc.listing(db_session, photo.learner_id) == []
    queued = (await db_session.scalars(select(PendingErasure))).all()
    assert [q.target for q in queued] == [key]


async def test_the_storage_check_notices_a_lost_photo(db_session: AsyncSession) -> None:
    store = InMemoryBlobStore()
    photo = await _kept(db_session, store, picture())
    assert not (await blob_integrity.check(db_session, store)).missing
    store._store.clear()
    (lost,) = (await blob_integrity.check(db_session, store)).missing
    assert lost.blob_key == photo.blob_key
