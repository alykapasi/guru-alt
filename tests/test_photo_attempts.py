"""A hands-on component, end to end (W8): what a photo proves, and what words never do."""

import io
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_blob_store, get_llm_client
from app.learning import mastery
from app.learning.grading import InvalidResponse
from app.learning.mastery_policy import SAFETY_UNSEEN_REASON
from app.learning.modality import QUALITY, Modality
from app.learning.rollup import KCStatus
from app.llm.providers.fake import FakeTurn
from app.llm.registry import LLMClient, fake_llm_client
from app.main import app
from app.models.assessment import EvidenceKind, Item, ItemKC, ItemType
from app.models.attempt_photo import AttemptPhoto
from app.models.chat import Conversation, ConversationPhase, LLMCall, Message
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.models.publication import CurriculumProposal
from app.schemas.assessment import AnswerSubmit, ItemCreate, ItemKCRef
from app.services import (
    assessment,
    attempt_photos,
    knowledge,
    lesson_plan,
    publication,
    session_runner,
    starting_point,
    testing_out,
)
from app.storage import InMemoryBlobStore
from tests.test_workflow import _parse_sse

API = "/api/v1"
CRITERIA = ["The white is fully set", "The yolk is still runny"]
LESSON = "Here is how. Now poach one."
FEEDBACK = "The white is right. Take it out sooner."
NOW = datetime.now(UTC)


def _marks(*verdicts: str) -> str:
    return json.dumps(
        {"criteria": [{"n": n, "note": "seen", "verdict": v} for n, v in enumerate(verdicts, 1)]}
    )


GOOD, HALF, HIDDEN = _marks("met", "met"), _marks("met", "not_met"), _marks("met", "unclear")


def _llm(*replies: str) -> LLMClient:
    return fake_llm_client(script=[FakeTurn(text=r) for r in replies])


class Egg:
    """A learner, a subject with one thing to know and one to do, and somewhere for photos."""

    def __init__(self, session: AsyncSession, learner: Learner, subject: Subject) -> None:
        self.session, self.learner, self.subject = session, learner, subject
        self.store = InMemoryBlobStore()
        self.shade = 0
        self.know: KC
        self.do: KC

    async def task(self) -> Item:
        return await session_runner.performance_item_for_kc(
            self.session, learner_id=self.learner.id, kc=self.do
        )

    async def photo(self, item: Item) -> uuid.UUID:
        self.shade += 1
        out = io.BytesIO()
        Image.new("RGB", (300, 300), (self.shade * 9 % 256, 80, 80)).save(out, "JPEG")
        kept = await attempt_photos.add(
            self.session,
            self.store,
            learner_id=self.learner.id,
            item=item,
            data=out.getvalue(),
        )
        return kept.id

    async def answer(self, item: Item, reply: str = GOOD, **response: object):
        submission = AnswerSubmit(response=response or {"photo_ids": [str(await self.photo(item))]})
        return await assessment.answer_item(
            self.session,
            self.learner.id,
            item,
            submission,
            llm=_llm(reply),
            blobs=self.store,
        )

    async def events(self) -> list[LearningEvent]:
        return list(
            await self.session.scalars(
                select(LearningEvent).where(
                    LearningEvent.learner_id == self.learner.id,
                    LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
                )
            )
        )

    async def state(self) -> LearnerKCState | None:
        return await self.session.scalar(
            select(LearnerKCState)
            .where(LearnerKCState.learner_id == self.learner.id, LearnerKCState.kc_id == self.do.id)
            .execution_options(populate_existing=True)
        )

    async def practise(self, times: int, *, modality: Modality, kind=EvidenceKind.DEMONSTRATED):
        """``times`` perfect unaided attempts, a day apart."""
        for i in range(times):
            await mastery.record_observation(
                self.session,
                mastery.Observation(
                    learner_id=self.learner.id,
                    kc_weights={self.do.id: 1.0},
                    score=1.0,
                    correct=True,
                    item_id=uuid.uuid4(),
                    item_type="performance",
                    modality=modality,
                    evidence_kind=kind,
                ),
                now=NOW - timedelta(days=times - i),
            )

    async def status(self) -> tuple[KCStatus, str | None]:
        ids = [self.do.id]
        standing = (await mastery.kc_standings(self.session, self.learner.id, ids))[self.do.id]
        found = (await mastery.kc_evidence(self.session, self.learner.id, ids)).get(self.do.id)
        return standing.status(found), standing.reason(found, now=NOW)


async def _egg(
    session: AsyncSession,
    *,
    learner: Learner | None = None,
    shown_by: Modality = Modality.PHOTO,
    stakes: str = "curiosity",
) -> Egg:
    if learner is None:
        learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
        session.add(learner)
        await session.flush()
    subject = Subject(
        slug=f"s-{uuid.uuid4().hex[:8]}", name="Eggs", owner_learner_id=learner.id, stakes=stakes
    )
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="Poaching")
    session.add(topic)
    await session.flush()
    egg = Egg(session, learner, subject)
    egg.know = KC(topic_id=topic.id, slug="know", name="How heat sets an egg")
    egg.do = KC(
        topic_id=topic.id, slug="do", name="Poach one egg", evidence=shown_by, criteria=CRITERIA
    )
    session.add_all([egg.know, egg.do])
    await session.flush()
    session.add(KCEdge(prereq_kc_id=egg.know.id, kc_id=egg.do.id))
    await session.commit()
    return egg


async def _planned(egg: Egg, *, only_doing: bool = False) -> None:
    if only_doing:
        await egg.session.delete(egg.know)
        await egg.session.flush()
    await lesson_plan.generate_lesson_plan(
        egg.session, _llm(), learner_id=egg.learner.id, subject_id=egg.subject.id, goal=None
    )
    await egg.session.commit()


async def _step(egg: Egg) -> dict:
    plan = await lesson_plan.get_lesson_plan(egg.session, egg.learner.id, egg.subject.id)
    assert plan is not None
    return next(s for s in plan.steps if s["kc_id"] == str(egg.do.id))


# --- a photo is measured evidence ------------------------------------------------------------


async def test_a_marked_photo_is_measured_evidence_that_moves_the_belief(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    result, _ = await egg.answer(await egg.task())

    assert result.correct and result.recorded
    (event,) = await egg.events()
    assert event.event_type == "observation"
    assert event.payload["evidence"]["tier"] == "measured"
    assert event.payload["evidence"]["modality"] == "photo"
    assert event.payload["evidence"]["factors"]["grader"] == QUALITY[Modality.PHOTO] == 0.5
    assert event.payload["grading"]["grader"] == "photo"
    state = await egg.state()
    assert state is not None
    assert state.ability > 0
    call = (await db_session.scalars(select(LLMCall).where(LLMCall.role == "vision"))).one()
    assert call.status == "ok"


async def test_a_photo_moves_the_belief_less_than_a_written_answer_would(
    db_session: AsyncSession,
) -> None:
    seen, written = await _egg(db_session), await _egg(db_session, shown_by=Modality.WRITTEN)
    await seen.practise(1, modality=Modality.PHOTO)
    await written.practise(1, modality=Modality.WRITTEN)
    a, b = await seen.state(), await written.state()
    assert a is not None and b is not None
    assert 0 < a.ability < b.ability


async def test_a_photo_that_shows_too_little_records_nothing_and_can_be_added_to(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    item = await egg.task()
    first = await egg.photo(item)
    result, _ = await egg.answer(item, HIDDEN, photo_ids=[str(first)])
    assert not result.recorded
    assert await egg.events() == []
    assert await egg.state() is None

    second = await egg.photo(item)
    result, _ = await egg.answer(item, GOOD, photo_ids=[str(first), str(second)])
    assert result.recorded
    assert len(await egg.events()) == 1


async def test_enough_photos_over_enough_days_is_mastery(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    await egg.practise(12, modality=Modality.PHOTO)
    assert (await egg.status())[0] is KCStatus.IN_PROGRESS
    await egg.practise(30, modality=Modality.PHOTO)
    assert (await egg.status())[0] is KCStatus.MASTERED


# --- a photo counts once ------------------------------------------------------------------------


async def test_a_photo_marked_once_cannot_be_marked_again(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    item = await egg.task()
    photo = str(await egg.photo(item))
    await egg.answer(item, GOOD, photo_ids=[photo])
    with pytest.raises(InvalidResponse, match="already marked"):
        await egg.answer(await egg.task(), GOOD, photo_ids=[photo])
    assert len(await egg.events()) == 1


async def test_a_resent_attempt_gets_its_first_result_back(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    item = await egg.task()
    submission = AnswerSubmit(
        response={"photo_ids": [str(await egg.photo(item))]}, attempt_id=uuid.uuid4()
    )
    for _ in range(2):
        result, _states = await assessment.answer_item(
            db_session, egg.learner.id, item, submission, llm=_llm(HALF), blobs=egg.store
        )
        assert result.detail is not None
        assert [c["verdict"] for c in result.detail["criteria"]] == ["met", "not_met"]
    assert len(await egg.events()) == 1


async def test_a_photo_someone_else_took_cannot_be_used(db_session: AsyncSession) -> None:
    egg, stranger = await _egg(db_session), await _egg(db_session)
    stranger.store = egg.store
    theirs = str(await stranger.photo(await stranger.task()))
    with pytest.raises(InvalidResponse, match="no longer there"):
        await egg.answer(await egg.task(), GOOD, photo_ids=[theirs])


@pytest.mark.parametrize("sent", [[], "x", ["not-an-id"], [str(uuid.uuid4()) for _ in range(4)]])
async def test_a_malformed_photo_answer_is_refused(db_session: AsyncSession, sent: object) -> None:
    egg = await _egg(db_session)
    with pytest.raises(InvalidResponse):
        await egg.answer(await egg.task(), GOOD, photo_ids=sent)


async def test_an_administrators_visit_cannot_use_up_a_photo(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    item = await egg.task()
    photo = await egg.photo(item)
    db_session.info["admin_actor_id"] = str(uuid.uuid4())
    try:
        with pytest.raises(InvalidResponse):
            await egg.answer(item, GOOD, photo_ids=[str(photo)])
    finally:
        db_session.info.pop("admin_actor_id")
    kept = await db_session.get(AttemptPhoto, photo)
    assert kept is not None and kept.attempt_id is None


# --- the learner's word is not evidence ------------------------------------------------------


async def test_saying_it_went_well_is_kept_and_changes_no_mastery(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    await egg.answer(await egg.task())
    before = await egg.state()
    assert before is not None
    was = (before.ability, before.uncertainty, before.achieved_at)

    result, _ = await egg.answer(await egg.task(), rating=4)

    assert result.evidence_kind is EvidenceKind.SELF_REPORTED
    kinds = sorted(e.event_type for e in await egg.events())
    assert kinds == ["observation", "self_report"]
    after = await egg.state()
    assert after is not None
    assert (after.ability, after.uncertainty, after.achieved_at) == was


async def test_no_number_of_self_reports_is_mastery(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    await egg.practise(40, modality=Modality.PHOTO, kind=EvidenceKind.SELF_REPORTED)
    assert (await egg.status())[0] is not KCStatus.MASTERED
    state = await egg.state()
    assert state is not None and state.achieved_at is None and state.ability == 0


async def test_describing_it_well_is_not_doing_it(db_session: AsyncSession) -> None:
    """However a written answer about a skill was graded, it is the learner's own account."""
    egg = await _egg(db_session)
    item = await assessment.create_item(
        db_session,
        ItemCreate(
            item_type=ItemType.MCQ,
            stem="Which water poaches an egg?",
            answer_key={"choices": ["Barely moving", "Boiling"], "correct": 0},
            kcs=[ItemKCRef(kc_id=egg.do.id)],
        ),
        owner_learner_id=egg.learner.id,
    )
    result, _ = await egg.answer(item, choice=0)
    assert result.correct
    (event,) = await egg.events()
    assert event.event_type == "self_report"
    state = await egg.state()
    assert state is not None and state.ability == 0


# --- a risky skill -------------------------------------------------------------------------------


async def test_a_risky_skill_is_never_signed_off_below_the_graders_bar(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither photos nor the learner's word, in any number, until photo marking is good
    enough; the same evidence is enough once it is, so it is this rule that held it back."""
    egg = await _egg(db_session, stakes="safety")
    await egg.practise(60, modality=Modality.PHOTO, kind=EvidenceKind.SELF_REPORTED)
    await egg.practise(60, modality=Modality.PHOTO)
    status, reason = await egg.status()
    assert status is KCStatus.IN_PROGRESS
    assert reason == SAFETY_UNSEEN_REASON
    state = await egg.state()
    assert state is not None and state.achieved_at is None

    monkeypatch.setitem(QUALITY, Modality.PHOTO, 0.9)
    assert (await egg.status())[0] is KCStatus.MASTERED


async def test_a_skill_guru_cannot_see_says_so(db_session: AsyncSession) -> None:
    egg = await _egg(db_session, shown_by=Modality.VIDEO)
    await egg.answer(await egg.task(), rating=4)
    status, reason = await egg.status()
    assert status is not KCStatus.MASTERED
    assert reason is not None and "can't check this yet" in reason


# --- what gets asked --------------------------------------------------------------------------------


async def test_a_hands_on_component_is_only_ever_asked_for_by_doing_it(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    who: dict[str, Any] = {"learner_id": egg.learner.id, "kc": egg.do}
    # No script: a model call to write a question would fail.
    asked = await session_runner.item_for_kc(db_session, _llm(), **who, preferred_type=ItemType.MCQ)
    assert asked is not None
    assert asked.item_type == ItemType.PERFORMANCE
    assert asked.answer_key == {"shown_by": "photo", "criteria": CRITERIA}
    # The one waiting is asked again rather than another being made.
    again = await session_runner.check_item_for_kc(db_session, _llm(), **who, again=True)
    assert again is not None and again.id == asked.id
    # Not even when a written question about it is lying around unanswered.
    await assessment.create_item(
        db_session,
        ItemCreate(item_type=ItemType.SHORT, stem="How?", kcs=[ItemKCRef(kc_id=egg.do.id)]),
        owner_learner_id=egg.learner.id,
    )
    assert await session_runner.probe_item_for_kc(db_session, _llm(), **who) is None
    with pytest.raises(testing_out.NotTestable):
        await testing_out.next_question(db_session, _llm(), **who)


async def test_a_later_check_asks_for_a_fresh_attempt_somewhere_new(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    first = await egg.task()
    await egg.answer(first)
    later = await session_runner.check_item_for_kc(
        db_session, _llm(), learner_id=egg.learner.id, kc=egg.do, again=True
    )
    assert later is not None and later.id != first.id
    assert "somewhere new" in later.stem


async def test_the_starting_questions_leave_the_skill_alone(db_session: AsyncSession) -> None:
    egg = await _egg(db_session)
    await _planned(egg)
    conv = Conversation(learner_id=egg.learner.id, subject_id=egg.subject.id, kind="session")
    db_session.add(conv)
    db_session.add(
        Item(
            item_type=ItemType.SHORT,
            stem="Why does the white set first?",
            owner_learner_id=egg.learner.id,
            kc_links=[ItemKC(kc_id=egg.know.id)],
        )
    )
    await db_session.commit()

    async def go(action: starting_point.Action, llm: LLMClient, **kw) -> starting_point.Asked:
        return await starting_point.take_turn(
            db_session, llm, learner_id=egg.learner.id, conversation=conv, action=action, **kw
        )

    asked = await go("open", _llm())
    assert asked.item is not None
    assert asked.item.kc_links[0].kc_id == egg.know.id
    done = await go("answer", _llm('{"score": 0.9, "rationale": "good"}'), text="It sets cooler.")
    assert done.item is None
    step = await _step(egg)
    assert step["status"] == "active"
    assert not step.get("offer_test_out")


async def test_a_skill_guru_cannot_see_is_passed_over_once_it_went_well(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session, shown_by=Modality.AUDIO)
    await _planned(egg, only_doing=True)

    async def after(rating: int) -> dict:
        await egg.answer(await egg.task(), rating=rating)
        await lesson_plan.revise_plan(
            db_session, learner_id=egg.learner.id, subject_id=egg.subject.id
        )
        return await _step(egg)

    assert (await after(2)).get("passed_over") is None
    assert (await after(3))["passed_over"] == "reported"
    # Their word both ways: saying it went badly brings it back.
    assert (await after(1)).get("passed_over") is None


async def test_a_photo_skill_is_not_passed_over_on_the_learners_word(
    db_session: AsyncSession,
) -> None:
    egg = await _egg(db_session)
    await _planned(egg, only_doing=True)
    await egg.answer(await egg.task(), rating=4)
    await lesson_plan.revise_plan(db_session, learner_id=egg.learner.id, subject_id=egg.subject.id)
    assert (await _step(egg)).get("passed_over") is None


# --- keeping what a component says ----------------------------------------------------------------


async def test_how_a_component_is_shown_survives_commit_and_publication(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    def kc(name: str, **shown: object) -> dict:
        return {"name": name, "description": "", "key": name, "requires": [], **shown}

    proposal = CurriculumProposal(learner_id=api_learner.id, grounded_in_sources=False)
    db_session.add(proposal)
    await db_session.commit()
    committed = await api_client.post(
        f"{API}/subjects/commit",
        json={
            "proposal_id": str(proposal.id),
            "subject_name": f"Eggs {uuid.uuid4().hex[:6]}",
            "subject_description": "",
            "topics": [
                {
                    "name": "Poaching",
                    "description": "",
                    "kcs": [kc("Why"), kc("Poach", evidence="photo", criteria=CRITERIA)],
                }
            ],
        },
    )
    assert committed.status_code < 300, committed.text
    subject = await db_session.get(Subject, uuid.UUID(committed.json()["id"]))
    assert subject is not None
    kcs = {k.name: k for k in await knowledge.list_kcs_for_subject(db_session, subject.id)}
    assert (kcs["Why"].evidence, kcs["Why"].criteria) == ("written", None)
    assert (kcs["Poach"].evidence, kcs["Poach"].criteria) == ("photo", CRITERIA)

    shot = await publication.snapshot_of(db_session, subject, api_learner)
    assert '"evidence": "photo"' in json.dumps(shot)
    assert json.dumps(CRITERIA) in json.dumps(shot)


# --- in a lesson, over the API ---------------------------------------------------------------------


@pytest.fixture
def overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.pop(get_llm_client, None)
    app.dependency_overrides.pop(get_blob_store, None)


class Lesson:
    def __init__(self, client: AsyncClient, egg: Egg, cid: str) -> None:
        self.client, self.egg, self.cid = client, egg, cid

    async def say(self, content: str, **body: object) -> list[dict]:
        r = await self.client.post(
            f"{API}/conversations/{self.cid}/messages",
            json={"content": content, "mode": "workflow", **body},
        )
        assert r.status_code == 200, r.text
        return _parse_sse(r.text)


async def _lesson(
    client: AsyncClient, session: AsyncSession, learner: Learner, *replies: str, **kw
) -> tuple[Lesson, Item]:
    """In a lesson on the skill, with its task on screen."""
    egg = await _egg(session, learner=learner, **kw)
    await _planned(egg, only_doing=True)
    llm = _llm(LESSON, *replies)
    app.dependency_overrides[get_llm_client] = lambda: llm
    app.dependency_overrides[get_blob_store] = lambda: egg.store
    subject = str(egg.subject.id)
    cid = (await client.post(f"{API}/conversations", json={"subject_id": subject})).json()["id"]
    lesson = Lesson(client, egg, cid)
    events = await lesson.say("go")
    asked = next(e for e in events if e["type"] == "awaiting_reply")["item"]
    assert asked["item_type"] == "performance"
    assert asked["presentation"] == {"shown_by": "photo", "criteria": CRITERIA} | (
        {"shown_by": kw["shown_by"].value} if "shown_by" in kw else {}
    )
    item = await session.get(Item, uuid.UUID(asked["id"]))
    assert item is not None
    return lesson, item


async def test_a_photo_in_a_lesson_comes_back_marked_criterion_by_criterion(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, overrides
) -> None:
    lesson, item = await _lesson(api_client, db_session, api_learner, HALF, FEEDBACK, GOOD, "Yes!")
    # No turn is scripted for the intent gate: a photo can only be an answer.
    events = await lesson.say("Here it is", photo_ids=[str(await lesson.egg.photo(item))])

    check = next(e for e in events if e["type"] == "awaiting_reply")["check_result"]
    assert [(c["criterion"], c["verdict"]) for c in check["criteria"]] == [
        (CRITERIA[0], "met"),
        (CRITERIA[1], "not_met"),
    ]
    assert check["recorded"] and not check["self_reported"] and not check["correct"]

    events = await lesson.say("Again", photo_ids=[str(await lesson.egg.photo(item))])
    assert next(e for e in events if e["type"] == "done")["detail"] == "mastered"
    assert [e.event_type for e in await lesson.egg.events()] == ["observation"] * 2


async def test_an_unclear_photo_in_a_lesson_costs_no_try(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, overrides
) -> None:
    lesson, item = await _lesson(
        api_client, db_session, api_learner, *[r for _ in range(4) for r in (HIDDEN, "Closer.")]
    )
    photo = str(await lesson.egg.photo(item))
    for _ in range(4):  # one more than the rounds a question gets
        events = await lesson.say("Here", photo_ids=[photo])
        check = next(e for e in events if e["type"] == "awaiting_reply")["check_result"]
        assert check["recorded"] is False
    assert await lesson.egg.events() == []


async def test_saying_how_it_went_ends_the_step_without_claiming_anything(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, overrides
) -> None:
    lesson, _item = await _lesson(
        api_client, db_session, api_learner, "Good for you.", shown_by=Modality.AUDIO
    )
    events = await lesson.say("It went well", rating=3)
    done = next(e for e in events if e["type"] == "done")
    assert done["detail"] == "reported"
    results = [
        m.check_result
        for m in await db_session.scalars(
            select(Message)
            .where(Message.conversation_id == uuid.UUID(lesson.cid))
            .execution_options(populate_existing=True)
        )
        if m.check_result
    ]
    assert [r["self_reported"] for r in results] == [True]
    assert [e.event_type for e in await lesson.egg.events()] == ["self_report"]


async def test_words_about_the_task_are_talk_not_an_answer(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, overrides
) -> None:
    """Even read as an attempt, a sentence cannot answer a task; the task waits."""
    lesson, item = await _lesson(
        api_client, db_session, api_learner, '{"intent": "attempt"}', "Send a photo when ready."
    )
    await lesson.say("I poached it and the white set")
    assert await lesson.egg.events() == []
    conv = await db_session.get(Conversation, uuid.UUID(lesson.cid), populate_existing=True)
    assert conv is not None
    assert conv.phase == ConversationPhase.PRACTICE_PAUSED
    assert conv.active_item_id == item.id
