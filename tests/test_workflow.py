"""Guided-practice workflow service-level tests: persistence orchestration around the
workflow graph. Mirrors test_refinement.py's structure. HTTP-level dispatch tests are added
alongside the router wiring (see the mode="workflow" dispatch commit)."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_llm_client
from app.learning import feedback
from app.learning.diagnosis import Diagnosis, FailureKind
from app.learning.grading import GradeResult
from app.llm.providers import FakeProvider
from app.llm.providers.fake import FakeTurn
from app.llm.registry import LLMClient, ModelSpec, fake_llm_client
from app.llm.types import ChatChunk, ModelRole
from app.main import app
from app.models.assessment import Item, ItemType
from app.models.chat import Conversation, ConversationPhase, LLMCall, Message
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.models.source import Chunk, Source, SourceKind, SourceStatus
from app.schemas.assessment import AnswerSubmit, ItemCreate, ItemKCRef
from app.services import assessment as assessment_svc
from app.services import lesson_plan as lesson_plan_svc
from app.services import workflow as workflow_svc
from app.services.grounding import instruction
from app.services.turn_common import TurnEvent
from app.services.workflow import is_awaiting_reply, run_workflow_turn
from tests.embedding import FAKE_SPACE

API = "/api/v1"
PRESENT = "Here's a worked example. Now try: explain photosynthesis."
RESPOND_1 = "Not quite — here's a hint, try again."
RESPOND_2 = "Great job, you've got it!"
WRONG_GRADE = '{"score": 0.2, "rationale": "missing detail"}'
RIGHT_GRADE = '{"score": 0.9, "rationale": "much better"}'


async def _learner_and_subject_with_active_step(
    session: AsyncSession, *, learner: Learner | None = None
) -> tuple[Learner, Subject]:
    """Pass ``learner=api_learner`` when an API call in the same test must own the plan."""
    if learner is None:
        learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
        session.add(learner)
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="Bio")
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kc = KC(topic_id=topic.id, slug="photosynthesis", name="Photosynthesis")
    session.add(kc)
    await session.flush()
    # Seed a bank SHORT item directly (no LLM call) so scripted FakeProvider turns in tests
    # below map 1:1 to present/grade/respond calls, not an extra item-generation call.
    await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.SHORT,
            stem="Explain photosynthesis in your own words.",
            kcs=[ItemKCRef(kc_id=kc.id)],
        ),
        owner_learner_id=learner.id,
    )
    await lesson_plan_svc.generate_lesson_plan(
        session, fake_llm_client(), learner_id=learner.id, subject_id=subject.id, goal=None
    )
    await session.commit()
    await session.refresh(learner)
    await session.refresh(subject)
    return learner, subject


async def _conversation_with_active_step(session: AsyncSession) -> Conversation:
    learner, subject = await _learner_and_subject_with_active_step(session)
    conversation = Conversation(learner_id=learner.id, subject_id=subject.id, goal="learn biology")
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def _conversation_without_a_plan(session: AsyncSession) -> Conversation:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    session.add(learner)
    await session.flush()
    conversation = Conversation(learner_id=learner.id)
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def _mark_active_step_check_first(session: AsyncSession, conv: Conversation) -> None:
    """Flip the stored plan's active step to check_first=True, the way S24's revision would
    once ``provisional_kc_ids`` covers it — done directly here so these tests don't need a
    provisional-mastery setup just to reach the flag."""
    assert conv.subject_id is not None
    plan = await lesson_plan_svc.get_lesson_plan(
        session, learner_id=conv.learner_id, subject_id=conv.subject_id
    )
    assert plan is not None
    steps = [dict(step) for step in plan.steps]
    for step in steps:
        if step["status"] == "active":
            step["check_first"] = True
    plan.steps = steps
    await session.commit()


async def _mark_active_step_retention_check(session: AsyncSession, conv: Conversation) -> None:
    """Flag the active step as a retention check (S14), as revision does for a due check."""
    assert conv.subject_id is not None
    plan = await lesson_plan_svc.get_lesson_plan(
        session, learner_id=conv.learner_id, subject_id=conv.subject_id
    )
    assert plan is not None
    steps = [dict(step) for step in plan.steps]
    for step in steps:
        if step["status"] == "active":
            step["retention_check"] = True
    plan.steps = steps
    await session.commit()


async def _mark_active_step_transfer_check(session: AsyncSession, conv: Conversation) -> None:
    """Flag the active step as a transfer check (S14), and give its KC an unseen question in the
    first setting a check would use, so the scripted turns are not spent on generation."""
    assert conv.subject_id is not None
    plan = await lesson_plan_svc.get_lesson_plan(
        session, learner_id=conv.learner_id, subject_id=conv.subject_id
    )
    assert plan is not None
    steps = [dict(step) for step in plan.steps]
    kc_id = None
    for step in steps:
        if step["status"] == "active":
            step["transfer_check"] = True
            kc_id = uuid.UUID(step["kc_id"])
    plan.steps = steps
    assert kc_id is not None
    await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.SHORT,
            stem="A gardener asks why her plants need light.",
            kcs=[ItemKCRef(kc_id=kc_id)],
            setting="everyday",
        ),
        owner_learner_id=conv.learner_id,
    )
    await session.commit()


async def _drain(
    session: AsyncSession,
    llm: LLMClient,
    conv: Conversation,
    *,
    user_content: str,
    resume: bool = False,
    max_rounds: int = 3,
    attempt_id: uuid.UUID | None = None,
) -> list[TurnEvent]:
    return [
        ev
        async for ev in run_workflow_turn(
            session,
            llm,
            learner_id=conv.learner_id,
            conversation=conv,
            user_content=user_content,
            max_tokens=256,
            max_rounds=max_rounds,
            resume=resume,
            attempt_id=attempt_id,
        )
    ]


async def test_start_persists_presentation_and_awaits_reply(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    events = await _drain(db_session, fake_llm_client(PRESENT), conv, user_content="let's practice")

    assert "".join(e.text for e in events if e.type == "token") == PRESENT
    awaiting = next(e for e in events if e.type == "awaiting_reply")
    assert awaiting.text == PRESENT
    assert awaiting.detail == "practice"
    assert awaiting.item is not None
    assert awaiting.item.item_type.value == "short"
    assert not any(e.type == "done" for e in events)

    # By role: `created_at` is the transaction's clock, the same for every row a test writes.
    messages = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[1].content == PRESENT

    calls = (await db_session.scalars(select(LLMCall).where(LLMCall.role != "embed"))).all()
    assert len(calls) == 1
    assert calls[0].role == "smart"


async def test_present_cites_retrieved_materials(db_session: AsyncSession) -> None:
    """The `present` step (worked example) grounds + cites; `respond` (Phase 7) doesn't —
    see test_resume_round_never_cites_even_if_respond_text_has_marker_syntax below."""
    conv = await _conversation_with_active_step(db_session)
    source = Source(
        learner_id=conv.learner_id,
        kind=SourceKind.FILE,
        origin="notes.txt",
        status=SourceStatus.DONE,
        subject_id=conv.subject_id,
        meta={},
    )
    db_session.add(source)
    await db_session.flush()
    chunk = Chunk(
        embedding_space=FAKE_SPACE,
        source_id=source.id,
        ordinal=0,
        text="Photosynthesis converts light energy into chemical energy in chloroplasts.",
        embedding=(await fake_llm_client().embed(ModelRole.EMBED, ["seed"])).vectors[0],
        provenance={},
    )
    db_session.add(chunk)
    await db_session.commit()

    cited_present = "Here's a worked example [1]. Now try: explain photosynthesis."
    events = await _drain(
        db_session, fake_llm_client(cited_present), conv, user_content="let's practice"
    )
    awaiting = next(e for e in events if e.type == "awaiting_reply")
    assert awaiting.citations == [
        {"marker": 1, "chunk_id": str(chunk.id), "source_id": str(source.id)}
    ]

    messages = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    assert messages[1].citations == awaiting.citations


async def test_resume_wrong_loops_and_persists_second_round(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=WRONG_GRADE), FakeTurn(text=RESPOND_1)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")

    events = await _drain(db_session, llm, conv, user_content="wrong answer", resume=True)
    awaiting = next(e for e in events if e.type == "awaiting_reply")
    assert awaiting.text == RESPOND_1
    assert awaiting.detail == "practice"

    messages = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    assert [m.role for m in messages] == ["user", "user", "assistant", "assistant"]

    # present (round 1) + grade's self-logged rubric call + respond (round 2's feedback).
    calls = (await db_session.scalars(select(LLMCall).where(LLMCall.role != "embed"))).all()
    assert len(calls) == 3


async def test_resume_correct_reaches_done_with_mastered_detail(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")

    events = await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)
    done = next(e for e in events if e.type == "done")
    assert done.detail == "mastered"
    assert not any(e.type == "awaiting_reply" for e in events)

    messages = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    assert [m.role for m in messages] == ["user", "user", "assistant", "assistant"]


async def test_grading_uses_the_turns_attempt_id(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[AnswerSubmit] = []
    real = assessment_svc.answer_item

    async def capture(session, learner_id, item, submission, **kwargs):
        seen.append(submission)
        return await real(session, learner_id, item, submission, **kwargs)

    monkeypatch.setattr(assessment_svc, "answer_item", capture)
    attempt_id = uuid.uuid4()
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")

    await _drain(
        db_session,
        llm,
        conv,
        user_content="sunlight -> sugars",
        resume=True,
        attempt_id=attempt_id,
    )
    assert [s.attempt_id for s in seen] == [attempt_id]


async def test_a_guided_practice_grade_is_recorded_as_taught_first(
    db_session: AsyncSession,
) -> None:
    # Guided practice always shows a worked example first, so its first-round, hint-free answer
    # is marked taught-first on the event — the mark that keeps it from disproving a detour (S11).
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")
    await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)

    events = (
        await db_session.scalars(
            select(LearningEvent).where(
                LearningEvent.learner_id == conv.learner_id,
                LearningEvent.event_type == "observation",
            )
        )
    ).all()
    assert len(events) == 1
    assert events[0].payload["hints_used"] == 0
    assert events[0].payload["taught_first"] is True


async def test_a_check_first_step_poses_the_problem_without_a_worked_example(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conv = await _conversation_with_active_step(db_session)
    await _mark_active_step_check_first(db_session, conv)

    # Simplest observable: the system prompt the start composes. Patch learner_context.compose
    # to record its first argument, then start practice.
    captured: list[str] = []
    monkeypatch.setattr(
        workflow_svc.learner_context,
        "compose",
        lambda base, *a, **k: captured.append(base) or base,
    )

    await _drain(db_session, fake_llm_client(PRESENT), conv, user_content="let's practice")

    assert captured == [workflow_svc.CHECK_FIRST_SYSTEM_PROMPT]


async def test_an_answer_on_a_check_first_step_is_not_marked_taught(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conv = await _conversation_with_active_step(db_session)
    await _mark_active_step_check_first(db_session, conv)

    seen: list[bool] = []
    real = assessment_svc.answer_item

    async def capture(session, learner_id, item, submission, **kwargs):
        seen.append(kwargs.get("taught_first", False))
        return await real(session, learner_id, item, submission, **kwargs)

    monkeypatch.setattr(assessment_svc, "answer_item", capture)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")
    await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)

    assert seen == [False]


async def test_a_retention_check_is_posed_cold_and_not_marked_taught(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S14: the answer a retention check exists to get is one given without a worked example."""
    conv = await _conversation_with_active_step(db_session)
    await _mark_active_step_retention_check(db_session, conv)
    captured: list[str] = []
    real_compose = workflow_svc.learner_context.compose
    monkeypatch.setattr(
        workflow_svc.learner_context,
        "compose",
        lambda base, *a, **k: captured.append(base) or real_compose(base, *a, **k),
    )
    seen: list[bool] = []
    real = assessment_svc.answer_item

    async def capture(session, learner_id, item, submission, **kwargs):
        seen.append(kwargs.get("taught_first", False))
        return await real(session, learner_id, item, submission, **kwargs)

    monkeypatch.setattr(assessment_svc, "answer_item", capture)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")
    await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)

    assert captured[0] == workflow_svc.CHECK_FIRST_SYSTEM_PROMPT
    assert seen == [False]


async def test_a_transfer_check_is_posed_cold_in_a_new_setting(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S14: a transfer check asks cold, with a question set somewhere it was not practised."""
    conv = await _conversation_with_active_step(db_session)
    await _mark_active_step_transfer_check(db_session, conv)
    captured: list[str] = []
    real_compose = workflow_svc.learner_context.compose
    monkeypatch.setattr(
        workflow_svc.learner_context,
        "compose",
        lambda base, *a, **k: captured.append(base) or real_compose(base, *a, **k),
    )
    seen: list[tuple[bool, str | None]] = []
    real = assessment_svc.answer_item

    async def capture(session, learner_id, item, submission, **kwargs):
        seen.append((kwargs.get("taught_first", False), item.setting))
        return await real(session, learner_id, item, submission, **kwargs)

    monkeypatch.setattr(assessment_svc, "answer_item", capture)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")
    await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)

    assert captured[0] == workflow_svc.CHECK_FIRST_SYSTEM_PROMPT
    assert seen == [(False, "everyday")]


async def test_resume_round_never_cites_even_if_respond_text_has_marker_syntax(
    db_session: AsyncSession,
) -> None:
    """`respond` (feedback on an attempt) is out of scope for citations even on a fresh start's
    first resume — gated on `resume`, not merely on whether `[N]` happens to appear in the
    text, since a learner's own answer or the model's phrasing could coincidentally contain it."""
    conv = await _conversation_with_active_step(db_session)
    respond_with_marker_syntax = "See problem [1] above — not quite, try again."
    llm = fake_llm_client(
        script=[
            FakeTurn(text=PRESENT),
            FakeTurn(text=WRONG_GRADE),
            FakeTurn(text=respond_with_marker_syntax),
        ]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")

    events = await _drain(db_session, llm, conv, user_content="a wrong answer", resume=True)
    awaiting = next(e for e in events if e.type == "awaiting_reply")
    assert awaiting.citations == []


async def test_max_rounds_reaches_done_with_capped_detail(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=WRONG_GRADE), FakeTurn(text=RESPOND_1)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice", max_rounds=1)

    events = await _drain(
        db_session, llm, conv, user_content="still wrong", resume=True, max_rounds=1
    )
    done = next(e for e in events if e.type == "done")
    assert done.detail == "capped"


async def test_no_active_plan_step_yields_clean_error(db_session: AsyncSession) -> None:
    conv = await _conversation_without_a_plan(db_session)
    llm = fake_llm_client(PRESENT)

    events = await _drain(db_session, llm, conv, user_content="let's practice")
    assert [e.type for e in events] == ["error"]

    assert (await db_session.scalars(select(LLMCall).where(LLMCall.role != "embed"))).all() == []
    # No graph checkpoint was ever created — later dispatch still sees this as fresh.
    assert await is_awaiting_reply(llm, db_session, conv.id, learner_id=conv.learner_id) is False


class _BoomProvider(FakeProvider):
    """A provider whose stream raises immediately (simulates mid-generation failure)."""

    async def stream(self, *, model, messages, system=None, max_tokens=1024, tools=None):
        raise RuntimeError("boom")
        yield ChatChunk()  # unreachable; makes this an async generator


async def test_stream_failure_persists_user_only(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    client = LLMClient(
        {"fake": _BoomProvider()}, {r: ModelSpec("fake", "fake-1") for r in ModelRole}
    )
    events = await _drain(db_session, client, conv, user_content="let's practice")

    assert events[-1].type == "error"
    messages = (
        await db_session.scalars(select(Message).where(Message.conversation_id == conv.id))
    ).all()
    assert [m.role for m in messages] == ["user"]
    # The failed call is recorded too (S48): it may have been billed. Retrieval's embedding
    # succeeded before it.
    failed = await db_session.scalars(select(LLMCall.status).where(LLMCall.role != "embed"))
    assert list(failed) == ["failed"]


# --- HTTP-level: the router's dispatch to the workflow, and its priority over plain chat ---


@pytest.fixture
def fake_llm() -> Iterator[None]:
    # One shared client/FakeProvider instance across both HTTP requests below — a fresh
    # instance per dependency resolution (as in test_refinement.py's fixture, harmless there
    # since it's unscripted) would reset the scripted _call_index each request.
    script = [
        FakeTurn(text=PRESENT),
        FakeTurn(text='{"intent": "attempt"}'),
        FakeTurn(text=RIGHT_GRADE),
        FakeTurn(text=RESPOND_2),
    ]
    client = fake_llm_client(script=script)
    app.dependency_overrides[get_llm_client] = lambda: client
    yield
    app.dependency_overrides.pop(get_llm_client, None)


def _parse_sse(text: str) -> list[dict]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


async def test_dispatch_mode_workflow_then_resume_without_re_specifying_mode(
    api_client: AsyncClient, db_session: AsyncSession, fake_llm: None, api_learner: Learner
) -> None:
    # The stub auth seam always resolves to the dev learner — seed the plan/item for that
    # exact learner, then create the conversation through the real endpoint (not a raw DB
    # insert with an unrelated learner_id, which the router would 404 on).
    _learner, subject = await _learner_and_subject_with_active_step(db_session, learner=api_learner)
    r = await api_client.post(f"{API}/conversations", json={"subject_id": str(subject.id)})
    conversation_id = r.json()["id"]

    r = await api_client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "let's practice", "mode": "workflow"},
    )
    events = _parse_sse(r.text)
    awaiting = next(e for e in events if e["type"] == "awaiting_reply")
    assert awaiting["text"] == PRESENT
    assert awaiting["item"] is not None
    assert not any(e["type"] == "done" for e in events)

    # A follow-up turn with the default mode ("chat") still resumes the paused workflow —
    # is_awaiting_reply takes priority over the client's mode, exactly like the refinement gate.
    r = await api_client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "sunlight -> sugars"},
    )
    events = _parse_sse(r.text)
    done = next(e for e in events if e["type"] == "done")
    assert done["detail"] == "mastered"


async def test_a_paused_session_records_the_item_it_is_waiting_on(
    api_client: AsyncClient, db_session: AsyncSession, fake_llm: None, api_learner: Learner
) -> None:
    """Without this the item exists only inside one SSE event, so a refresh loses the
    question the learner was on (S52)."""
    _learner, subject = await _learner_and_subject_with_active_step(db_session, learner=api_learner)
    r = await api_client.post(f"{API}/conversations", json={"subject_id": str(subject.id)})
    conversation_id = r.json()["id"]

    r = await api_client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "let's practice", "mode": "workflow"},
    )
    awaiting = next(e for e in _parse_sse(r.text) if e["type"] == "awaiting_reply")

    # What a reload sees, with no live stream to read from.
    listed = (await api_client.get(f"{API}/conversations")).json()["conversations"]
    row = next(c for c in listed if c["id"] == conversation_id)
    assert row["phase"] == ConversationPhase.AWAITING_ANSWER
    assert row["active_item_id"] == awaiting["item"]["id"]

    r = await api_client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "sunlight -> sugars"},
    )
    assert next(e for e in _parse_sse(r.text) if e["type"] == "done")["detail"] == "mastered"

    # A finished run is no longer waiting on anything, and says so.
    listed = (await api_client.get(f"{API}/conversations")).json()["conversations"]
    row = next(c for c in listed if c["id"] == conversation_id)
    assert row["phase"] == ConversationPhase.CHATTING
    assert row["active_item_id"] is None


# --- what guided practice does with the diagnosis (S09, S10, S15) -------------------------------


async def test_the_graded_note_carries_the_repair_the_failure_kind_calls_for() -> None:
    """Guided practice is where most attempts happen, and it was told only a number — so the
    surface the learner spends most of their time on made the least of the evidence."""
    kc_id = uuid.uuid4()
    note = feedback.teaching_note(
        GradeResult(
            score=0.3,
            correct=False,
            detail={},
            diagnoses={kc_id: Diagnosis(kind=FailureKind.CONCEPTUAL, confidence=0.8)},
        ),
        {kc_id: "Velocity"},
        opening="The learner has just attempted that practice question.",
        closing="",
    )
    assert "Re-teach the idea itself" in note
    assert "do not offer more practice yet" in note


async def test_both_flows_describe_one_mistake_the_same_way() -> None:
    """Plain chat and guided practice reaching different conclusions about one learner's one
    mistake is the same defect S16 fixed for learner context, in a different place."""
    kc_id = uuid.uuid4()
    result = GradeResult(
        score=0.4,
        correct=False,
        detail={},
        component_scores={kc_id: 0.4},
        diagnoses={kc_id: Diagnosis(kind=FailureKind.PROCEDURAL, confidence=0.7)},
    )
    names = {kc_id: "Velocity"}
    chat_note = feedback.teaching_note(result, names, opening="X", closing="")
    practice_note = feedback.teaching_note(result, names, opening="Y", closing="")

    body = feedback.diagnosis_notes(result, names)
    assert body  # the shared part is non-empty
    for sentence in body:
        assert sentence in chat_note
        assert sentence in practice_note
    split = feedback.component_split(result, names)
    assert split is not None and split in chat_note


async def test_a_grade_with_nothing_diagnosed_adds_no_repair() -> None:
    """An MCQ knows an answer was wrong and nothing about why."""
    note = feedback.teaching_note(
        GradeResult(score=0.0, correct=False, detail={}),
        {},
        opening="The learner has just attempted that practice question.",
        closing="",
    )
    assert "0.00" in note and "not correct" in note
    for kind in FailureKind:
        assert kind.value not in note


async def test_guided_practice_leaves_the_report_in_the_transcript(
    db_session: AsyncSession,
) -> None:
    """The report has to survive the stream on this flow too (S15). Guided practice is where
    most attempts happen, so a report that only exists while the socket is open is missing
    from the place a learner spends most of their time."""
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=RIGHT_GRADE), FakeTurn(text=RESPOND_2)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")
    await _drain(db_session, llm, conv, user_content="sunlight -> sugars", resume=True)

    messages = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    reported = [m for m in messages if m.check_result is not None]
    assert len(reported) == 1, "exactly the reply that graded the answer carries it"
    assert reported[0].role == "assistant"
    assert reported[0].check_result is not None
    assert reported[0].check_result["correct"] is True
    assert reported[0].check_result["components"]


async def test_the_opening_round_grades_nothing_and_reports_nothing(
    db_session: AsyncSession,
) -> None:
    """The first turn presents a question and has marked no answer, so there is nothing
    truthful to attach to it."""
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(script=[FakeTurn(text=PRESENT)])
    await _drain(db_session, llm, conv, user_content="let's practice")

    messages = (
        await db_session.scalars(select(Message).where(Message.conversation_id == conv.id))
    ).all()
    assert messages, "the opening round should have produced a transcript"
    assert all(m.check_result is None for m in messages)


async def test_a_paused_question_the_learner_has_since_outgrown_is_not_resumed(
    db_session: AsyncSession,
) -> None:
    """The failure S17's durability created. A volatile checkpoint could not outlive much, so
    a paused question was never very stale; a durable one outlives the mastery the learner
    picked up somewhere else, and resuming then grades an answer to a question the system
    itself no longer thinks they should be asked."""
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(script=[FakeTurn(text=PRESENT)])
    await _drain(db_session, llm, conv, user_content="let's practice")
    assert await is_awaiting_reply(llm, db_session, conv.id, learner_id=conv.learner_id)

    kc = await db_session.scalar(select(KC).where(KC.slug == "photosynthesis"))
    assert kc is not None
    db_session.add(
        LearnerKCState(
            learner_id=conv.learner_id,
            kc_id=kc.id,
            ability=1.5,
            uncertainty=0.4,
            # Mastery is a conservative bound *plus* ability evidence: a confident row that
            # nobody ever measured is a placement seed, not a demonstration.
            last_seen_at=datetime.now(UTC),
        )
    )
    await db_session.flush()

    assert not await is_awaiting_reply(llm, db_session, conv.id, learner_id=conv.learner_id)
    # Discarded rather than re-evaluated on every later turn — and the turn that follows goes
    # to ordinary chat, the same degradation the gate uses for state that is genuinely gone.
    assert not await is_awaiting_reply(llm, db_session, conv.id, learner_id=conv.learner_id)


async def test_a_paused_question_that_is_still_current_resumes_normally(
    db_session: AsyncSession,
) -> None:
    """The other side of the boundary: revalidation must not become a way to lose a paused
    exercise somebody is in the middle of."""
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=WRONG_GRADE), FakeTurn(text=RESPOND_1)]
    )
    await _drain(db_session, llm, conv, user_content="let's practice")

    assert await is_awaiting_reply(llm, db_session, conv.id, learner_id=conv.learner_id)
    events = await _drain(db_session, llm, conv, user_content="a guess", resume=True)
    assert any(e.type == "awaiting_reply" for e in events)


# --- a round that presents nothing (S54) --------------------------------------------------------


async def _flashcard_for(session: AsyncSession, conv: Conversation) -> Item:
    """A flashcard on the conversation's KC, for the workflow to hold instead of a SHORT item."""
    kc = (
        await session.scalars(select(KC).join(Topic).where(Topic.subject_id == conv.subject_id))
    ).one()
    item = await assessment_svc.create_item(
        session,
        ItemCreate(
            item_type=ItemType.FLASHCARD,
            stem="What does photosynthesis produce?",
            answer_key={"back": "Sugars and oxygen."},
            kcs=[ItemKCRef(kc_id=kc.id)],
        ),
        owner_learner_id=conv.learner_id,
    )
    await session.commit()
    return item


async def test_a_re_asked_flashcard_adds_nothing_to_the_transcript(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A round that grades nothing also presents nothing, so it records nothing.

    A flashcard answered in prose is handed straight back to be rated. Both ``last_message``
    and ``check_result`` ride the checkpoint, so an unconditional insert here would copy the
    previous assistant reply into a brand-new row and re-attach the previous round's report to
    it — once per re-ask, unbounded, for a model call that never happened.
    """
    conv = await _conversation_with_active_step(db_session)
    card = await _flashcard_for(db_session, conv)

    async def _card(*_args: object, **_kwargs: object) -> Item:
        return card

    monkeypatch.setattr("app.services.workflow.check_item_for_kc", _card)
    llm = fake_llm_client(script=[FakeTurn(text=PRESENT)])
    await _drain(db_session, llm, conv, user_content="let's practice")

    before = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    assert [m.role for m in before] == ["user", "assistant"]

    events = await _drain(db_session, llm, conv, user_content="I think sugars?", resume=True)

    # The card is put back in front of the learner, and nothing about that is a new reply.
    assert any(e.type == "awaiting_reply" for e in events)
    after = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.role.desc())
        )
    ).all()
    # Compared as sets: `created_at` is the transaction's clock, identical for every row a test
    # writes, so the order of tied rows is whatever the heap returns.
    assert sorted(m.role for m in after) == ["assistant", "user", "user"]
    assert {m.id for m in before} <= {m.id for m in after}
    # present only: the re-ask called no model, so it is billed for none.
    calls = (await db_session.scalars(select(LLMCall).where(LLMCall.role != "embed"))).all()
    assert len(calls) == 1


async def test_a_sources_only_practice_step_with_nothing_retrieved_is_told_not_to_fill_in(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Practice explains through the same grounding policy chat does (S28)."""
    conv = await _conversation_with_active_step(db_session)
    subject = await db_session.get(Subject, conv.subject_id)
    assert subject is not None
    subject.sources_only = True
    await db_session.commit()
    captured: list[str | None] = []
    original = workflow_svc.learner_context.compose

    def spy(base, context, **kwargs):
        captured.append(kwargs.get("grounding"))
        return original(base, context, **kwargs)

    monkeypatch.setattr(workflow_svc.learner_context, "compose", spy)

    await _drain(db_session, fake_llm_client(PRESENT), conv, user_content="let's practice")

    assert captured == [instruction(sources_only=True, has_passages=False)]


LESSON = (
    "### Idea: Light into sugar\nPlants turn light into sugar.\n\n"
    "### Example: A leaf at noon\n1. Light reaches the leaf.\n2. Sugar is made.\n\n"
    "### Your turn\nExplain photosynthesis in your own words."
)


async def test_the_opening_lesson_is_stored_and_sent_as_blocks_but_feedback_is_prose(
    db_session: AsyncSession,
) -> None:
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[FakeTurn(text=LESSON), FakeTurn(text=WRONG_GRADE), FakeTurn(text=RESPOND_1)]
    )

    events = await _drain(db_session, llm, conv, user_content="let's practice")
    awaiting = next(e for e in events if e.type == "awaiting_reply")
    assert [b.kind for b in awaiting.blocks] == ["idea", "example", "check"]
    lesson = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id, Message.role == "assistant")
        )
    ).one()
    # The reply is kept whole; the blocks are a reading of it.
    assert lesson.content == LESSON
    assert lesson.blocks is not None
    assert lesson.blocks[1]["steps"] == ["Light reaches the leaf.", "Sugar is made."]

    events = await _drain(db_session, llm, conv, user_content="plants need light", resume=True)
    assert next(e for e in events if e.type == "awaiting_reply").blocks == []
    # Not ordered by time: the test's single transaction gives both rows the same timestamp.
    feedback_message = (
        await db_session.scalars(
            select(Message).where(
                Message.conversation_id == conv.id,
                Message.role == "assistant",
                Message.id != lesson.id,
            )
        )
    ).one()
    assert feedback_message.content == RESPOND_1
    assert feedback_message.blocks is None


async def test_a_lesson_without_the_headings_is_stored_as_prose(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    events = await _drain(db_session, fake_llm_client(PRESENT), conv, user_content="go")
    assert next(e for e in events if e.type == "awaiting_reply").blocks == []
    message = (
        await db_session.scalars(
            select(Message).where(Message.conversation_id == conv.id, Message.role == "assistant")
        )
    ).one()
    assert message.blocks is None


async def test_after_a_right_answer_the_next_question_comes_without_a_worked_example(
    db_session: AsyncSession,
) -> None:
    """Shown how once, then asked alone (W7): otherwise no guided answer is ever unaided."""
    conv = await _conversation_with_active_step(db_session)
    llm = fake_llm_client(
        script=[
            FakeTurn(text=t)
            for t in (
                PRESENT,
                RIGHT_GRADE,
                RESPOND_2,
                '{"stem": "Why do plants need light?"}',  # the bank's one question is used up
                PRESENT,
                RIGHT_GRADE,
                RESPOND_2,
            )
        ]
    )
    await _drain(db_session, llm, conv, user_content="let's begin")
    await _drain(db_session, llm, conv, user_content="an answer", resume=True)
    await _drain(db_session, llm, conv, user_content="another")
    await _drain(db_session, llm, conv, user_content="an answer", resume=True)
    taught = [
        bool(e.payload.get("taught_first"))
        for e in await db_session.scalars(
            select(LearningEvent)
            .where(
                LearningEvent.learner_id == conv.learner_id,
                LearningEvent.event_type == "observation",
            )
            .order_by(LearningEvent.payload["observed_at"].astext)
        )
    ]
    assert taught == [True, False]


# --- W9: the result says where the idea stands, and offers to check what may be missing ---------


async def _answer_once(session: AsyncSession, conv: Conversation, grade: str) -> dict:
    llm = fake_llm_client(
        script=[FakeTurn(text=PRESENT), FakeTurn(text=grade), FakeTurn(text=RESPOND_1)]
    )
    await _drain(session, llm, conv, user_content="let's practice")
    events = await _drain(session, llm, conv, user_content="an answer", resume=True)
    result = next(e.check_result for e in events if e.type in ("awaiting_reply", "done"))
    assert result is not None
    return result.model_dump(mode="json")


async def test_a_first_answer_reports_the_new_state_its_reason_and_that_it_is_the_first(
    db_session: AsyncSession,
) -> None:
    conv = await _conversation_with_active_step(db_session)
    component = (await _answer_once(db_session, conv, RIGHT_GRADE))["components"][0]
    assert component["prior_status"] == "untested"
    assert component["status"] == "in_progress"
    assert component["status_reason"]
    assert component["first_evidence"] is True


async def test_a_failed_guided_answer_offers_to_check_a_prerequisite(
    db_session: AsyncSession,
) -> None:
    conv = await _conversation_with_active_step(db_session)
    assert conv.subject_id is not None
    plan = await lesson_plan_svc.get_lesson_plan(
        db_session, learner_id=conv.learner_id, subject_id=conv.subject_id
    )
    assert plan is not None
    kc_id = uuid.UUID(next(s for s in plan.steps if s["status"] == "active")["kc_id"])
    blocked = await db_session.get(KC, kc_id)
    assert blocked is not None
    earlier = KC(topic_id=blocked.topic_id, slug="earlier", name="Earlier idea")
    db_session.add(earlier)
    await db_session.flush()
    db_session.add(KCEdge(prereq_kc_id=earlier.id, kc_id=blocked.id))
    await db_session.commit()

    probe = (await _answer_once(db_session, conv, WRONG_GRADE))["probe"]
    assert probe["kc_id"] == str(earlier.id)
    assert probe["kc_name"] == "Earlier idea"


async def test_a_right_answer_offers_no_check(db_session: AsyncSession) -> None:
    conv = await _conversation_with_active_step(db_session)
    assert (await _answer_once(db_session, conv, RIGHT_GRADE))["probe"] is None
