"""The ways into a chat (W9): each skips the goal gate, and only two put a question on the table."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_llm_client
from app.main import app
from app.models.assessment import Item
from app.models.chat import Conversation, ConversationPhase
from app.models.learner import Learner
from app.models.learning import LearningEvent
from app.models.profile import ProfileDimension
from app.services import chat as chat_svc
from tests.test_conversation_evidence import GRADE_REPLY, _frames, _role_client
from tests.test_workflow import _learner_and_subject_with_active_step


async def _chat(session: AsyncSession, learner: Learner, *, subject: bool = True) -> Conversation:
    _, made = await _learner_and_subject_with_active_step(session, learner=learner)
    conversation = Conversation(learner_id=learner.id, subject_id=made.id if subject else None)
    session.add(conversation)
    await session.commit()
    return conversation


async def _say(
    client: AsyncClient, conversation: Conversation, text: str, *, smart: str, **body: str
) -> list[dict]:
    """The turn's frames."""
    llm, _ = _role_client(fast='{"intent": "attempt"}', smart=smart)
    app.dependency_overrides[get_llm_client] = lambda: llm
    try:
        r = await client.post(
            f"/api/v1/conversations/{conversation.id}/messages", json={"content": text, **body}
        )
    finally:
        app.dependency_overrides.pop(get_llm_client, None)
    assert r.status_code == 200, r.text
    return _frames(r.text)


@pytest.mark.parametrize(
    ("door", "asks"),
    [("problem", False), ("explain", False), ("quiz", True), ("teach_back", True)],
)
async def test_a_door_opens_straight_into_tutoring_and_asks_only_when_it_should(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, door: str, asks: bool
) -> None:
    conversation = await _chat(db_session, api_learner)
    frames = await _say(api_client, conversation, "Hello.", smart="All right.", door=door)
    done = next(f for f in frames if f["type"] == "done")  # not the gate's "committed"
    assert (done["item"] is not None) is asks
    await db_session.refresh(conversation)
    assert (conversation.phase == ConversationPhase.AWAITING_ANSWER) is asks


async def test_teaching_an_idea_back_is_marked_like_any_written_answer(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    conversation = await _chat(db_session, api_learner)
    await _say(api_client, conversation, "Let me teach it.", smart="Go on.", door="teach_back")
    await db_session.refresh(conversation)
    item = await db_session.get(Item, conversation.active_item_id)
    assert item is not None and item.stem.startswith("Teach this back in your own words")
    assert item.owner_learner_id == api_learner.id

    frames = await _say(api_client, conversation, "It means this.", smart=GRADE_REPLY)
    done = next(f for f in frames if f["type"] == "done")
    assert done["check_result"]["item_id"] == str(item.id)
    assert done["check_result"]["components"][0]["first_evidence"] is True
    kinds = (
        await db_session.scalars(
            select(LearningEvent.event_type).where(LearningEvent.learner_id == api_learner.id)
        )
    ).all()
    assert "observation" in kinds


async def test_the_marked_doors_ask_nothing_gradable_without_a_subject(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    conversation = await _chat(db_session, api_learner, subject=False)
    frames = await _say(api_client, conversation, "Quiz me.", smart="Sure.", door="quiz")
    assert next(f for f in frames if f["type"] == "done")["item"] is None


@pytest.mark.parametrize(("value", "asks"), [(0.8, True), (0.2, False)])
async def test_a_learner_who_likes_to_lead_is_not_handed_the_plans_question(
    api_client: AsyncClient,
    db_session: AsyncSession,
    api_learner: Learner,
    value: float,
    asks: bool,
) -> None:
    conversation = await _chat(db_session, api_learner)
    conversation.goal = "Learn it"
    db_session.add(
        ProfileDimension(
            learner_id=api_learner.id,
            key="steering",
            kind="trait",
            source="behavioral",
            value=value,
            uncertainty=0.1,
        )
    )
    await db_session.commit()
    frames = await _say(api_client, conversation, "Tell me about it.", smart="It is this.")
    assert (next(f for f in frames if f["type"] == "done")["item"] is not None) is asks


def test_every_door_tells_the_tutor_what_was_asked_for() -> None:
    assert set(chat_svc.DOOR_NOTES) == {"problem", "explain", "quiz", "teach_back"}
